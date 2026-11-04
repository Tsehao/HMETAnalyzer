"""Unified AOI and visual-recognition workspace.

The page owns presentation and user intent only. Video decoding, SAM
segmentation, persistence, and provenance stay behind application ports and
controllers.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import replace
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import Any, Sequence

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPalette,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.analysis_source_display import (
    analysis_source_display_name,
    analysis_source_tooltip,
)
from hmet_analyzer.app.pages.analysis.aoi_save_dialog import AoiSaveDialog
from hmet_analyzer.app.pages.analysis.aoi_semantic_editor import SemanticAoiEditor
from hmet_analyzer.app.pages.analysis.analysis_workspace_geometry import (
    golden_workspace_geometry,
)
from hmet_analyzer.app.pages.analysis.page6_overlay_index import (
    ActiveEventLookup,
    build_action_frame_gaze_lookup,
)
from hmet_analyzer.app.pages.analysis.playback_shadow_controller import (
    PlaybackShadowController,
)
from hmet_analyzer.app.pages.analysis.event_detection_page import (
    _Page5SpeedComboBox,
    _Page5TimelineCanvas,
    _Page5TimelineContent,
    _Page5TimelineLabels,
    _Page5TimelineScrollArea,
)
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    ANALYSIS_LIGHT_BORDER,
    ANALYSIS_LIGHT_CARD,
    ANALYSIS_LIGHT_MUTED,
    ANALYSIS_LIGHT_TEXT,
    AnalysisLightGridContent,
    install_analysis_light_combo_popup_style,
    install_analysis_light_card_shadow,
    install_review_selector_popup_surface,
    prepare_translucent_popup_window,
    is_analysis_light_widget,
    register_analysis_light_grid_host,
    register_analysis_light_page,
)
from hmet_analyzer.app.themes.page5_tokens import (
    PAGE5_CENTER_MIN_WIDTH,
    PAGE5_HEADER_GAP,
    PAGE5_HEIGHT_CONTROL_BAR,
    PAGE5_HEIGHT_HEADER,
    PAGE5_HEIGHT_TOOLBAR,
    PAGE5_INSPECTOR_WIDTH,
    PAGE5_MARGIN_PAGE,
    PAGE5_RECORDINGS_WIDTH,
    PAGE5_SPACING,
    PAGE5_TIMELINE_CANVAS_HEIGHT,
    PAGE5_TIMELINE_EVENT_BAR_HEIGHT,
    PAGE5_TIMELINE_GAP,
    PAGE5_TIMELINE_HEIGHT_MIN,
    PAGE5_TIMELINE_LANE_HEIGHT,
    PAGE5_VIDEO_CARD_OVERHEAD,
)
from hmet_analyzer.app.widgets.aoi_frame_canvas import AoiFrameCanvas
from hmet_analyzer.app.widgets.aoi_library_widget import AoiLibraryWidget
from hmet_analyzer.app.widgets.aoi_segmented_pill_toggle import AoiSegmentedPillToggle
from hmet_analyzer.app.widgets.chevron_combo_box import ChevronComboBox
from hmet_analyzer.app.widgets.recording_list import (
    RecordingAnalysisSourceSelector,
    RecordingListPanel,
)
from hmet_analyzer.app.widgets.recording_batch_run_button import (
    RecordingBatchRunButton,
)
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler
from hmet_analyzer.app.widgets.time_format import format_time_us
from hmet_analyzer.app.widgets.toggle_switch import ToggleSwitch
from hmet_analyzer.app.widgets.timeline_tool_button import TimelineToolButton
from hmet_analyzer.app.widgets.transport_row import BASIC_RATE_ITEMS, QUARTER_STEP_RATE_ITEMS
from hmet_analyzer.app.widgets.unified_video_player_panel import UnifiedVideoPlayerPanel
from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.dto.aoi import (
    AoiCandidateView,
    AoiEditorState,
    AoiFramePresentationView,
    AoiWeightedMappingV3RunView,
    AoiCompositeMappingSettingsView,
    AoiCompositeRunView,
    AoiSemanticSaveRequest,
    WeightedMappingV3SettingsView,
)
from hmet_analyzer.application.dto.sync_preview import (
    DecodedVideoFrame,
    PlaybackState,
    SceneVideoDescriptorView,
)
from hmet_analyzer.core.video.frame_timeline import VideoFrameTimeline
from hmet_analyzer.infrastructure.logging.logger import log_event

def _log_overlay_event(event: str, level: str = "INFO", **details: Any) -> None:
    """Diagnostic event for the analysis source overlay; never raises."""
    try:
        log_event(event, level=level, **details)
    except Exception:
        pass


def _overlay_len(value: Any) -> int | None:
    """Length of an already-materialized sequence, or None when unknown."""
    try:
        return len(value)
    except Exception:
        return None


_SYNC_FIXATION_RESERVED_ID = "__sync_fixation_reserved__"
# Sentinel item id for a failed event-run catalog read.  Never a runnable
# source: it exists so "read failed" stays distinguishable from "no runs".
_EVENT_CATALOG_FAILED_ID = "__event_catalog_failed__"
_EVENT_SOURCE_KIND_ROLE = Qt.ItemDataRole.UserRole.value + 1
_RUN_CHOICE_COLOR_ROLE = Qt.ItemDataRole.UserRole.value + 2


def _run_choice_icon(color: QColor) -> QIcon:
    """Create the small status dot shown in a run selector."""
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QRectF(3, 3, 10, 10))
    painter.end()
    return QIcon(pixmap)


def _aoi_line_icon(kind: str, color: QColor, size: int = 24) -> QIcon:
    """Create the small line icons used by the reference-style AOI cards."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(
        QPen(
            color,
            max(1.6, size / 10),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "edit":
        # A compact outline pencil with a short baseline, matching the
        # reference action's light-weight line treatment.
        painter.drawLine(QPointF(5, size - 6), QPointF(size - 7, 6))
        painter.drawLine(QPointF(8, size - 4), QPointF(size - 4, 9))
        painter.drawLine(QPointF(5, size - 6), QPointF(8, size - 4))
        painter.drawLine(QPointF(size - 7, 6), QPointF(size - 4, 9))
        painter.drawLine(QPointF(4, size - 4), QPointF(11, size - 5))
    elif kind == "apply":
        painter.drawEllipse(QRectF(3, 3, size - 6, size - 6))
        painter.drawLine(QPointF(7, size / 2), QPointF(size / 2 - 1, size - 7))
        painter.drawLine(QPointF(size / 2 - 1, size - 7), QPointF(size - 6, 7))
    elif kind == "delete":
        painter.drawRoundedRect(QRectF(6, 7, size - 12, size - 5), 2, 2)
        painter.drawLine(QPointF(4, 7), QPointF(size - 4, 7))
        painter.drawLine(QPointF(9, 4), QPointF(size - 9, 4))
        painter.drawLine(QPointF(10, 4), QPointF(9, 7))
        painter.drawLine(QPointF(size - 10, 4), QPointF(size - 9, 7))
        painter.drawLine(QPointF(10, 11), QPointF(10, size - 8))
        painter.drawLine(QPointF(size / 2, 11), QPointF(size / 2, size - 8))
        painter.drawLine(QPointF(size - 10, 11), QPointF(size - 10, size - 8))

    painter.end()
    return QIcon(pixmap)


def _install_aoi_surface_shadow(widget: QWidget) -> None:
    """Apply the shared soft shadow to a primary AOI workspace surface."""
    install_analysis_light_card_shadow(widget)


def _apply_page10_shadow(widget: QWidget) -> None:
    """Compatibility wrapper for the shared light card shadow."""
    install_analysis_light_card_shadow(widget)


def _apply_page5_shadow(widget: QWidget) -> None:
    """Compatibility wrapper for the shared light card shadow."""
    install_analysis_light_card_shadow(widget)


class _Page6NestedScrollArea(QScrollArea):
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


class _AoiRunComboDelegate(QStyledItemDelegate):
    """Render run selector rows matching the data-source / Golden Page popup language."""

    ROW_HEIGHT = 28

    def __init__(self, combo: "AoiRunComboBox", parent: QWidget | None = None) -> None:
        super().__init__(parent or combo)
        self._combo = combo

    def sizeHint(self, option: Any, index: Any) -> QSize:  # noqa: N802
        base = super().sizeHint(option, index)
        width = max(int(option.rect.width()), int(base.width()), 120)
        return QSize(width, self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option: Any, index: Any) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        row = option.rect.adjusted(4, 2, -4, -2)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        current = index.row() == self._combo.currentIndex()
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        light_theme = is_analysis_light_widget(self._combo)
        if enabled and (current or hovered):
            fill = QColor(
                ("#EAF1FD" if current else "#F7F5EF")
                if light_theme
                else ("#EFF6FF" if current else "#F8FAFC")
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(row, 6, 6)

        color_str = str(index.data(_RUN_CHOICE_COLOR_ROLE) or "")
        has_color = bool(color_str and color_str != "#AAB4C2")
        text_x = 10
        if has_color:
            dot_color = QColor(color_str)
            if not dot_color.isValid():
                dot_color = QColor("#AAB4C2")
            if not enabled:
                dot_color.setAlpha(120)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_color)
            dot_rect = QRectF(row.left() + 10, row.center().y() - 4, 8, 8)
            painter.drawEllipse(dot_rect)
            text_x = 24

        text_color = QColor(
            ANALYSIS_LIGHT_ACCENT
            if current and enabled and light_theme
            else ANALYSIS_LIGHT_TEXT
            if enabled and light_theme
            else ANALYSIS_LIGHT_MUTED
            if not enabled and light_theme
            else "#2563EB"
            if current and enabled
            else "#3D3B35"
            if enabled
            else "#94A3B8"
        )
        painter.setPen(text_color)
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        text_rect = row.adjusted(text_x, 0, -32, 0)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        metrics = QFontMetrics(font)
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, text_rect.width()))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            text,
        )

        if current and enabled:
            painter.setPen(QColor(ANALYSIS_LIGHT_ACCENT))
            painter.drawText(
                row.adjusted(0, 0, -10, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "✓",
            )
        painter.restore()


class _DropdownAnimationMixin:
    """Provides smooth dropdown unfolding and chevron rotation animation."""

    def _init_dropdown_animation(self) -> None:
        self._chevron_angle = 0.0
        self._popup_anim: QParallelAnimationGroup | None = None
        self._close_anim: QPropertyAnimation | None = None

    def get_chevron_angle(self) -> float:
        return getattr(self, "_chevron_angle", 0.0)

    def set_chevron_angle(self, angle: float) -> None:
        self._chevron_angle = angle
        self.update()

    chevronAngle = Property(float, get_chevron_angle, set_chevron_angle)

    def _calculate_popup_target_height(self) -> int:
        delegate = self.itemDelegate()
        row_h = getattr(delegate, "ROW_HEIGHT", 28)
        count = max(1, min(self.count(), self.maxVisibleItems()))
        spacing = 2 if self.property("reviewSelector") else 4
        pad = 10 if self.property("reviewSelector") else 22
        return int(count * row_h + (count - 1) * spacing + pad)

    def _animate_popup_open(self, popup: Any, target_rect: QRect) -> None:
        target_h = self._calculate_popup_target_height()
        target_rect.setHeight(target_h)

        view = self.view()
        if view is not None:
            view.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                if self.count() <= self.maxVisibleItems()
                else Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
            view.setFixedHeight(target_h if self.property("reviewSelector") else max(10, target_h - 10))
        popup.setFixedHeight(target_h)

        start_rect = QRect(target_rect.x(), target_rect.y(), target_rect.width(), 2)
        popup.setGeometry(start_rect)

        anim_geom = QPropertyAnimation(popup, b"geometry", self)
        anim_geom.setDuration(170)
        anim_geom.setStartValue(start_rect)
        anim_geom.setEndValue(target_rect)
        anim_geom.setEasingCurve(QEasingCurve.Type.OutCubic)

        anim_chev = QPropertyAnimation(self, b"chevronAngle", self)
        anim_chev.setDuration(170)
        anim_chev.setStartValue(self.get_chevron_angle())
        anim_chev.setEndValue(180.0)
        anim_chev.setEasingCurve(QEasingCurve.Type.OutCubic)

        group = QParallelAnimationGroup(self)
        group.addAnimation(anim_geom)
        group.addAnimation(anim_chev)
        self._popup_anim = group
        group.start()

    def _animate_popup_close(self) -> None:
        if hasattr(self, "_popup_anim") and self._popup_anim is not None:
            self._popup_anim.stop()
        if self.get_chevron_angle() <= 0.0:
            return
        anim_chev = QPropertyAnimation(self, b"chevronAngle", self)
        anim_chev.setDuration(150)
        anim_chev.setStartValue(self.get_chevron_angle())
        anim_chev.setEndValue(0.0)
        anim_chev.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._close_anim = anim_chev
        anim_chev.start()

    def _draw_animated_chevron(self, painter: QPainter) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(ANALYSIS_LIGHT_MUTED), 1.5))
        right_offset = 18.0 if self.property("reviewSelector") else 12.0
        center_x = self.width() - right_offset
        center_y = self.height() / 2.0
        painter.translate(center_x, center_y)
        angle = self.get_chevron_angle()
        if angle != 0.0:
            painter.rotate(angle)
        painter.drawLine(-4, -2, 0, 2)
        painter.drawLine(0, 2, 4, -2)
        painter.restore()


class AoiRunComboBox(ChevronComboBox, _DropdownAnimationMixin):
    """Compact AOI-run selector matching the video-header source dropdown style."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_dropdown_animation()
        self.setFixedHeight(28)
        self.setMinimumWidth(0)
        self.setMinimumContentsLength(0)
        self.setIconSize(QSize(16, 16))
        self.setMaxVisibleItems(8)
        self.setMouseTracking(True)

        popup_view = self.view()
        popup_view.setObjectName("aoiRunComboPopupView")
        popup_view.setFrameShape(QFrame.Shape.NoFrame)
        popup_view.setSpacing(2)
        popup_view.setProperty("analysisLightTheme", True)
        self.setItemDelegate(_AoiRunComboDelegate(self))

    def _ensure_run_popup_surface(self) -> None:
        """Give the detached popup list an opaque light surface.

        The popup window is translucent (rounded corners) and the delegate
        only fills the current/hovered rows, so every other pixel relied on
        the list background showing through.  On Windows an unpainted pixel
        of a translucent top-level popup renders black, which made the Review
        "Mapping 版本" dropdown look black.  Same treatment as the Page6
        source popup (``_Page6SourceComboBox._ensure_source_popup_surface``).
        """
        view = self.view()
        white = QColor(ANALYSIS_LIGHT_CARD)
        palette = view.palette()
        palette.setColor(QPalette.ColorRole.Window, white)
        palette.setColor(QPalette.ColorRole.Base, white)
        view.setPalette(palette)
        viewport = view.viewport()
        viewport.setPalette(palette)
        viewport.setAutoFillBackground(True)
        for widget in (view, viewport):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()

    def add_colored_item(self, text: str, user_data: Any, color: str) -> int:
        qcolor = QColor(color)
        if not qcolor.isValid():
            qcolor = QColor("#AAB4C2")
        self.addItem(_run_choice_icon(qcolor), text, user_data)
        index = self.count() - 1
        self.setItemData(index, qcolor.name(), _RUN_CHOICE_COLOR_ROLE)
        return index

    def showPopup(self) -> None:  # noqa: N802
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName("aoiRunComboPopup")
            popup.setProperty("analysisLightTheme", True)
            if self.property("reviewSelector"):
                popup.setProperty("reviewSelector", True)
            prepare_translucent_popup_window(popup)
        view = self.view()
        if view is not None:
            view.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                if self.count() <= self.maxVisibleItems()
                else Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
        super().showPopup()
        popup = self.view().window()
        if popup is None:
            return
        self._ensure_run_popup_surface()
        if self.property("reviewSelector"):
            popup.setProperty("reviewSelector", True)
            popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            install_review_selector_popup_surface(popup, self.view())
        else:
            install_analysis_light_combo_popup_style(popup, self.view())

        anchor = self.mapToGlobal(QPoint(0, self.height() + 4))
        screen = self.screen()
        target_w = popup.width()
        target_h = self._calculate_popup_target_height()
        x = anchor.x()
        y = anchor.y()
        if screen is not None:
            available = screen.availableGeometry()
            x = max(available.left(), min(anchor.x(), available.right() - target_w + 1))
            if y + target_h > available.bottom() + 1:
                y = max(
                    available.top(),
                    self.mapToGlobal(QPoint(0, -target_h - 4)).y(),
                )
        target_rect = QRect(x, y, target_w, target_h)
        self._animate_popup_open(popup, target_rect)

    def hidePopup(self) -> None:  # noqa: N802 - Qt override
        super().hidePopup()
        self._animate_popup_close()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        self._draw_animated_chevron(painter)


class _Page6SourceItemDelegate(QStyledItemDelegate):
    """Paint Page6 data-source rows matching the Page5 Golden Page popup style."""

    ROW_HEIGHT = 28

    def sizeHint(self, option: Any, index: Any) -> QSize:  # noqa: N802 - Qt override
        base = super().sizeHint(option, index)
        width = max(int(option.rect.width()), int(base.width()), 120)
        return QSize(width, self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option: Any, index: Any) -> None:  # noqa: N802 - Qt override
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        row = option.rect.adjusted(4, 2, -4, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        light_theme = is_analysis_light_widget(self.parent())
        if selected:
            fill = QColor("#EAF1FD" if light_theme else "#EFF6FF")
        elif hovered:
            fill = QColor("#F7F5EF" if light_theme else "#F8FAFC")
        else:
            fill = QColor("#FFFEFA" if light_theme else "#FFFFFF")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(row, 6, 6)

        text_color = QColor(
            ANALYSIS_LIGHT_ACCENT
            if selected and light_theme
            else ANALYSIS_LIGHT_TEXT
            if light_theme
            else "#2563EB"
            if selected
            else "#3D3B35"
        )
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
        if combo is not None and combo.currentIndex() == index.row():
            painter.setPen(QColor(ANALYSIS_LIGHT_ACCENT))
            painter.drawText(
                row.adjusted(0, 0, -10, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "✓",
            )
        painter.restore()


class _Page6SourceComboBox(ChevronComboBox, _DropdownAnimationMixin):
    """Page6 source selector matching the Page5 Golden Page popup and chevron."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_dropdown_animation()
        self.setFixedHeight(28)
        self.setMinimumWidth(0)
        self.setMinimumContentsLength(0)
        popup_view = self.view()
        popup_view.setObjectName("aoiPage6SourcePopupView")
        popup_view.setFrameShape(QFrame.Shape.NoFrame)
        popup_view.setSpacing(2)
        popup_view.setProperty("analysisLightTheme", True)
        self.setItemDelegate(_Page6SourceItemDelegate(self))
        self._ensure_source_popup_surface()

    def _ensure_source_popup_surface(self) -> None:
        view = self.view()
        white = QColor(ANALYSIS_LIGHT_CARD)
        palette = view.palette()
        palette.setColor(QPalette.ColorRole.Window, white)
        palette.setColor(QPalette.ColorRole.Base, white)
        view.setPalette(palette)
        viewport = view.viewport()
        viewport.setPalette(palette)
        viewport.setAutoFillBackground(True)
        # The popup view becomes a top-level child window when opened. Reapply
        # the named-view rules after Qt reparents it so the viewport receives
        # its Page6 palette and padding from the production stylesheet.
        for widget in (view, viewport):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName("aoiPage6SourcePopup")
            popup.setProperty("analysisLightTheme", True)
            if popup.property("analysisLightPopupGeometryManaged"):
                self.view().setMinimumHeight(0)
                self.view().setMaximumHeight(16777215)
                popup.setMinimumHeight(0)
                popup.setMaximumHeight(16777215)
            prepare_translucent_popup_window(popup)
        view = self.view()
        if view is not None:
            view.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                if self.count() <= self.maxVisibleItems()
                else Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
        super().showPopup()
        popup = self.view().window()
        if popup is None:
            return
        self._ensure_source_popup_surface()
        install_analysis_light_combo_popup_style(
            popup,
            self.view(),
            preserve_golden_geometry=True,
        )

        anchor = self.mapToGlobal(QPoint(0, self.height() + 4))
        screen = self.screen()
        target_w = popup.width()
        x = anchor.x()
        y = anchor.y()
        if screen is not None:
            available = screen.availableGeometry()
            x = max(available.left(), min(anchor.x(), available.right() - target_w + 1))
            if y + popup.height() > available.bottom() + 1:
                y = max(
                    available.top(),
                    self.mapToGlobal(QPoint(0, -popup.height() - 4)).y(),
                )
        popup.move(x, y)

        # Keep Page6's chevron motion, but let Qt size the popup naturally as
        # the Page5 source selector does.  Fixing the list view and popup to a
        # synthetic height leaves unused space around short menus.
        if self._popup_anim is not None:
            self._popup_anim.stop()
        chevron = QPropertyAnimation(self, b"chevronAngle", self)
        chevron.setDuration(170)
        chevron.setStartValue(self.get_chevron_angle())
        chevron.setEndValue(180.0)
        chevron.setEasingCurve(QEasingCurve.Type.OutCubic)
        group = QParallelAnimationGroup(self)
        group.addAnimation(chevron)
        self._popup_anim = group
        group.start()

    def hidePopup(self) -> None:  # noqa: N802 - Qt override
        super().hidePopup()
        self._animate_popup_close()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        self._draw_animated_chevron(painter)


class _AoiStepperMixin:
    """Shared three-segment rendering and input behavior for AOI parameters."""

    def _init_aoi_stepper(self) -> None:
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setReadOnly(True)
        self.lineEdit().hide()
        self.setMinimumSize(78, 32)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stepper_hover_section = ""

    def _stepper_section(self, x: float) -> str:
        if x < self.width() / 3.0:
            return "minus"
        if x >= self.width() * 2.0 / 3.0:
            return "plus"
        return "value"

    def _paint_aoi_stepper(self) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_theme = is_analysis_light_widget(self)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        enabled = self.isEnabled()
        background = QColor(
            (ANALYSIS_LIGHT_CARD if enabled else "#F7F5EF")
            if light_theme
            else ("#FFFFFF" if enabled else "#F8FAFC")
        )

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(outer, 9, 9)

        if enabled and self._stepper_hover_section in {"minus", "plus"}:
            section_width = self.width() / 3.0
            section = QRectF(
                0 if self._stepper_hover_section == "minus" else section_width * 2,
                0,
                section_width,
                self.height(),
            )
            painter.save()
            clip = QPainterPath()
            clip.addRoundedRect(outer, 9, 9)
            painter.setClipPath(clip)
            painter.fillRect(
                section,
                QColor("#EAF1FD" if light_theme else "#F7F5FF"),
            )
            painter.restore()

        border_color = (
            QColor(ANALYSIS_LIGHT_ACCENT if light_theme else "#8B5CF6")
            if enabled and self.hasFocus()
            else QColor(
                (ANALYSIS_LIGHT_BORDER if enabled else "#DED8CB")
                if light_theme
                else ("#DCDDE3" if enabled else "#E8ECF2")
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border_color, 1.0))
        painter.drawRoundedRect(outer, 9, 9)

        separator_color = QColor(
            ("#DED8CB" if enabled else "#E7E3DB")
            if light_theme
            else ("#E3E5E9" if enabled else "#EDF0F3")
        )
        painter.setPen(QPen(separator_color, 1.0))
        for x in (self.width() / 3.0, self.width() * 2.0 / 3.0):
            painter.drawLine(QPointF(x, 1.0), QPointF(x, self.height() - 1.0))

        symbol_color = QColor(
            ("#5F5D56" if enabled else "#9B988F")
            if light_theme
            else ("#59616D" if enabled else "#B8BEC7")
        )
        active_symbol_color = QColor(
            ANALYSIS_LIGHT_ACCENT if light_theme else "#5D4EE4"
        )
        for section, color in (
            ("minus", active_symbol_color if self._stepper_hover_section == "minus" else symbol_color),
            ("plus", active_symbol_color if self._stepper_hover_section == "plus" else symbol_color),
        ):
            center_x = self.width() / 6.0 if section == "minus" else self.width() * 5.0 / 6.0
            center_y = self.height() / 2.0
            painter.setPen(QPen(color, 1.25, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(center_x - 4.5, center_y), QPointF(center_x + 4.5, center_y))
            if section == "plus":
                painter.drawLine(QPointF(center_x, center_y - 4.5), QPointF(center_x, center_y + 4.5))

        value_color = QColor(
            (ANALYSIS_LIGHT_TEXT if enabled else "#9B988F")
            if light_theme
            else ("#454B55" if enabled else "#AAB2BD")
        )
        painter.setPen(value_color)
        value_font = self.font()
        # Decimal values such as ``0.82`` need to fit inside the narrow
        # middle segment. Keep the three equal hit areas, but use the more
        # compact typography/symbol scale from the reference control.
        value_font.setPixelSize(11)
        value_font.setWeight(QFont.Weight.Normal)
        painter.setFont(value_font)
        section_width = self.width() / 3.0
        value_rect = QRectF(
            section_width + 1.5,
            1,
            section_width - 3.0,
            self.height() - 2,
        )
        painter.drawText(
            value_rect,
            Qt.AlignmentFlag.AlignCenter,
            str(self.cleanText()),
        )
        painter.end()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        self._paint_aoi_stepper()

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        section = self._stepper_section(event.position().x())
        if section != self._stepper_hover_section:
            self._stepper_hover_section = section
            self.update()
        event.accept()

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._stepper_hover_section = ""
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            section = self._stepper_section(event.position().x())
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            if section == "minus":
                self.stepDown()
            elif section == "plus":
                self.stepUp()
            event.accept()
            self.update()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() in {
            Qt.Key.Key_Left,
            Qt.Key.Key_Down,
            Qt.Key.Key_Minus,
        }:
            self.stepDown()
            event.accept()
            self.update()
            return
        if event.key() in {
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Plus,
        }:
            self.stepUp()
            event.accept()
            self.update()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event: Any) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta:
            self.stepUp() if delta > 0 else self.stepDown()
            event.accept()
            self.update()
            return
        super().wheelEvent(event)

    def focusInEvent(self, event: Any) -> None:  # noqa: N802
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event: Any) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.update()


class AoiStepperSpinBox(_AoiStepperMixin, QSpinBox):
    """Integer AOI run parameter with a screenshot-matched stepper surface."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_aoi_stepper()


class AoiStepperDoubleSpinBox(_AoiStepperMixin, QDoubleSpinBox):
    """Decimal AOI run parameter with a screenshot-matched stepper surface."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_aoi_stepper()

    def stepBy(self, steps: int) -> None:  # noqa: N802
        """Keep decimal stepper values stable at the displayed precision."""
        super().stepBy(steps)
        self.setValue(round(float(self.value()), self.decimals()))


class _Page6FrameCanvas(AoiFrameCanvas):
    """AOI definition viewport with a truthful scene placeholder."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPage6VideoCanvas")
        self.setMinimumHeight(240)
        self._show_events = False
        self._show_gaze_trail = False
        self._gaze_trail: tuple[tuple[float, float], ...] = ()

    def set_gaze_trail(
        self,
        points: Sequence[Any],
    ) -> None:
        normalized: list[tuple[float, float, bool]] = []
        for point in (points or ()):
            try:
                if hasattr(point, "gaze_x"):
                    x = getattr(point, "gaze_x")
                    y = getattr(point, "gaze_y")
                    v = getattr(point, "gaze_valid", getattr(point, "valid", True))
                elif isinstance(point, (tuple, list)) and len(point) >= 2:
                    x, y = point[0], point[1]
                    v = point[2] if len(point) > 2 else True
                else:
                    continue
                if x is not None and y is not None:
                    x_value, y_value = float(x), float(y)
                    if isfinite(x_value) and isfinite(y_value):
                        normalized.append((x_value, y_value, bool(v)))
            except (IndexError, TypeError, ValueError):
                continue
        next_trail = tuple(normalized)
        if next_trail != self._gaze_trail:
            self._gaze_trail = next_trail
            self.update()

    def set_frame(self, frame: DecodedVideoFrame) -> None:
        """Replace the raster and drop Review-only extension state atomically."""
        previous_frame = self.current_frame
        super().set_frame(frame)
        if previous_frame is None or (
            previous_frame.frame_index != frame.frame_index
            or previous_frame.generation != frame.generation
        ):
            # AoiFrameCanvas clears its own frame-local state through the
            # non-virtual helper.  Clear Page6's additional trail/annotation
            # state here as well; the Review page can immediately reapply a
            # cached payload for this exact frame in the same Qt turn.
            self._gaze_trail = ()

    def set_show_gaze_trail(self, visible: bool) -> None:
        next_visible = bool(visible)
        if next_visible != self._show_gaze_trail:
            self._show_gaze_trail = next_visible
            self.update()

    def clear_overlay(self) -> None:
        super().clear_overlay()
        self._gaze_trail = ()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.current_frame is not None:
            super().paintEvent(event)
            if self.image_rect is None or self.current_frame is None:
                return
            painter = QPainter(self)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                if self._show_gaze_trail and self.gaze_overlay_visible and self._gaze_trail:
                    trail_color = QColor("#A78BFA")
                    trail_color.setAlpha(145)
                    painter.setPen(QPen(trail_color, 2.0))
                    previous = None
                    for pt in self._gaze_trail:
                        try:
                            point = self._to_widget(
                                float(pt[0]),
                                float(pt[1]),
                                use_source_geometry=True,
                            )
                        except (IndexError, TypeError, ValueError):
                            continue
                        if previous is not None:
                            painter.drawLine(previous, point)
                        previous = point
            finally:
                painter.end()
            return

        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillRect(self.rect(), QColor("#1A1A1A"))
            painter.setPen(QColor("#8390A6"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "视频预览待接入")
        finally:
            painter.end()

class _Page6RecordingRow(QFrame):
    """Compact recording row for the Page6 left browser."""

    SOURCE_HEIGHT = 88
    analysis_source_changed = Signal(str)

    def __init__(
        self,
        display_label: str,
        meta: str,
        ready: bool,
        mapping_available: bool = False,
        parent: QWidget | None = None,
        analysis_sources: Sequence[Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPage6RecordingRow")
        self.mapping_available = bool(mapping_available)
        self.setProperty("mappingAvailable", self.mapping_available)
        sources = tuple(analysis_sources or ())
        self.setFixedHeight(self.SOURCE_HEIGHT if sources else 50)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 8, 7)
        layout.setSpacing(1)
        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(1)
        title = QLabel(display_label)
        title.setObjectName("aoiPage6RecordingId")
        title.setProperty("mappingAvailable", self.mapping_available)
        title.setProperty("reviewAvailable", True)
        subtitle = QLabel(meta)
        subtitle.setObjectName("aoiPage6RecordingMeta")
        subtitle.setProperty("mappingAvailable", self.mapping_available)
        subtitle.setProperty("reviewAvailable", True)
        subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        subtitle.setToolTip(meta)
        copy.addWidget(title)
        copy.addWidget(subtitle)
        layout.addLayout(copy, 1)
        if sources:
            selector = RecordingAnalysisSourceSelector(self)
            selector.set_sources(sources)
            selector.source_changed.connect(self.analysis_source_changed)
            layout.addWidget(selector, 0)
            self.analysis_source_selector = selector
        else:
            self.analysis_source_selector = None
        # Video availability used to be shown as a black dot on the right.
        # The second-line copy now carries the useful recording/mapping state,
        # so the row stays text-only and has no competing status glyph.
        del ready

    def set_active(self, active: bool) -> None:
        self.setProperty("activeRow", bool(active))
        for child in self.findChildren(QLabel):
            child.setProperty("activeRow", bool(active))
            child.style().unpolish(child)
            child.style().polish(child)
            child.update()
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()


class _Page6TimelineCanvas(_Page5TimelineCanvas):
    """Golden timeline canvas with AOI-specific third-lane markers.

    Page6 keeps its own AOI lane semantics, but all shared geometry is
    inherited from Page5: the 104 px board, 22 px rows, event-bar geometry,
    ruler coordinate system, and solid playhead marker are therefore one
    implementation rather than two visually drifting painters.
    """

    LANES = ("注视", "扫视", "AOI")
    _EVENT_COLORS = {
        "fixation": QColor("#A855F7"),
        "saccade": QColor("#0D9488"),
    }
    _EVENT_LANES = {"fixation": 0, "saccade": 1}
    _EVENT_ALIASES = {
        "fixation": "fixation",
        "fixations": "fixation",
        "fixation_event": "fixation",
        "注视": "fixation",
        "saccade": "saccade",
        "saccades": "saccade",
        "saccade_event": "saccade",
        "扫视": "saccade",
    }

    seek_requested = Signal(int)
    playhead_timestamp_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPage6TimelineCanvas")
        self.setFixedHeight(104)
        self.setMinimumHeight(104)
        self.setMaximumHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._aois: tuple[Any, ...] = ()
        self._total_frames = 0
        self._duration_us = 85_000_000
        self._frame_timeline: VideoFrameTimeline | None = None
        self._playhead = 0
        self._current_recording_id: str | None = None

    @property
    def aoi_markers(self) -> tuple[tuple[int, str, QColor], ...]:
        """Return one frame marker per saved AOI reference."""
        return self._aoi_markers()

    @property
    def active_event_label(self) -> str | None:
        return {"fixation": "注视", "blink": "眨眼", "saccade": "扫视"}.get(
            self._active_event_type()
        )

    def set_aois(self, aois: Sequence[Any]) -> None:
        self._aois = tuple(aois)
        self._invalidate_timeline_static_layer()
        self.update()

    def set_current_recording(self, recording_id: str | None) -> None:
        target = str(recording_id) if recording_id else None
        if target != self._current_recording_id:
            self._projection_epoch += 1
            self._event_projection_token = None
            self._pinned_event_bounds = None
        self._current_recording_id = target
        self._invalidate_timeline_static_layer()
        self.update()

    def set_events(
        self,
        events: Sequence[Any],
        *,
        start_us: int = 0,
        end_us: int | None = None,
    ) -> None:
        """Use Page5 event normalization while retaining the AOI lane."""
        super().set_events(events, start_us=start_us, end_us=end_us)
        self._duration_us = max(1, self._end_us - self._start_us)
        self._sync_playhead_timestamp()
        self.update()

    def clear_events(self) -> None:
        # Clearing a source must not make the visible playback cursor vanish.
        # Page5 and Page6 both keep the cursor tied to the video position.
        super().clear_events()

    def set_source(self, source: SceneVideoDescriptorView) -> None:
        self._projection_epoch += 1
        self._event_projection_token = None
        self._pinned_event_bounds = None
        self._total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
        self._frame_timeline = None
        self._duration_us = max(
            1,
            int(getattr(source, "duration_us", 0) or 85_000_000),
        )
        self._start_us = 0
        self._end_us = self._duration_us
        self._playhead = min(self._playhead, max(0, self._total_frames - 1))
        self._current_recording_id = str(getattr(source, "recording_id", "") or "") or None
        self._invalidate_timeline_static_layer()
        self._update_canvas_width()
        self._sync_playhead_timestamp()
        self.update()

    def set_frame_timeline(self, timeline: VideoFrameTimeline | None) -> None:
        self._projection_epoch += 1
        self._event_projection_token = None
        self._pinned_event_bounds = None
        self._frame_timeline = timeline
        if timeline is not None and timeline.duration_us > 0:
            self._duration_us = timeline.duration_us
            self._start_us = 0
            self._end_us = timeline.duration_us
            self._invalidate_timeline_static_layer()
            self._update_canvas_width()
            self._sync_playhead_timestamp()
        self.update()

    def set_playhead(self, frame_idx: int) -> None:
        previous = getattr(self, "_playhead_us", None)
        previous_event_type = self._event_type_at(previous)
        self._playhead = max(
            0,
            min(int(frame_idx), max(0, self._total_frames - 1)),
        )
        self._sync_playhead_timestamp()
        current = self._playhead_us
        if current != previous:
            self._update_playhead_region(previous, previous_event_type)
            self._update_playhead_region(current, self._event_type_at(current))
            self.playhead_position_changed.emit(previous, current)

    def x_for_frame(self, frame_idx: int) -> int:
        """Return a frame's x coordinate in the complete scrollable board."""
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        fraction = self._playhead_fraction(frame_idx)
        return round(left + (right - left) * fraction)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        fraction = max(
            0.0,
            min(1.0, (event.position().x() - left) / max(1.0, right - left)),
        )
        timestamp_us = self._start_us + round(
            fraction * max(1, self._end_us - self._start_us)
        )
        frame = (
            self._frame_timeline.frame_at_time(timestamp_us)
            if self._frame_timeline is not None
            else round(fraction * max(0, self._total_frames - 1))
        ) or 0
        self.set_playhead(frame)
        self.seek_requested.emit(frame)
        event.accept()

    def _paint_additional_lane_items(
        self,
        painter: QPainter,
        left: float,
        right: float,
        top: float,
        row_height: float,
        plot_width: float,
        _span: int,
        _tile_rect: QRectF | None = None,
    ) -> None:
        """Paint AOI references in the designated AOI lane using Golden bar geometry."""
        if self._total_frames <= 0:
            return
        aoi_lane = len(self.LANES) - 1
        marker_y = top + aoi_lane * row_height + 4
        frame_width = plot_width / max(1, self._total_frames - 1)
        marker_width = max(10.0, min(22.0, frame_width * 4.0))
        for frame_idx, _name, color in self._aoi_markers():
            x = self._frame_x(frame_idx, left, plot_width)
            marker_x = max(left, min(right - marker_width, x - marker_width / 2.0))
            # AOI color is semantic content; size, radius, and border treatment
            # intentionally match the Page5 event modules exactly.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(marker_x, marker_y, marker_width, 10),
                3,
                3,
            )

    def _sync_playhead_timestamp(self) -> None:
        previous = getattr(self, "_playhead_us", None)
        if self._total_frames <= 0:
            self._playhead_us = None
        elif self._frame_timeline is not None:
            self._playhead_us = self._frame_timeline.time_for_frame(self._playhead)
        else:
            span = max(1, self._end_us - self._start_us)
            timestamp = self._start_us + round(
                span * self._playhead / max(1, self._total_frames - 1)
            )
            self._playhead_us = max(self._start_us, min(timestamp, self._end_us))
        if self._playhead_us != previous:
            self.playhead_timestamp_changed.emit(self._playhead_us)

    def _playhead_fraction(self, frame_idx: int) -> float:
        if self._frame_timeline is not None and self._duration_us > 0:
            return max(
                0.0,
                min(
                    1.0,
                    (self._frame_timeline.time_for_frame(frame_idx) or 0)
                    / self._duration_us,
                ),
            )
        return max(
            0.0,
            min(
                1.0,
                int(frame_idx) / max(1, self._total_frames - 1),
            ),
        )

    def _frame_x(self, frame_idx: int, left: float, width: float) -> float:
        return left + self._playhead_fraction(frame_idx) * width

    def _aoi_markers(self) -> tuple[tuple[int, str, QColor], ...]:
        markers: list[tuple[int, str, QColor]] = []
        for index, aoi in enumerate(self._aois):
            frame_idx = self._aoi_frame_idx(aoi)
            if frame_idx is None:
                continue
            color = QColor(str(getattr(aoi, "color_hex", "#8B5CF6")))
            if not color.isValid():
                color = QColor("#8B5CF6")
            name = str(getattr(aoi, "name", f"AOI_{index + 1}"))
            markers.append((max(0, frame_idx), name, color))
        return tuple(markers)

    def _aoi_frame_idx(self, aoi: Any) -> int | None:
        variants = tuple(getattr(aoi, "variants", ()) or ())
        if self._current_recording_id:
            for variant in variants:
                for override in tuple(getattr(variant, "overrides", ()) or ()):
                    if (
                        bool(getattr(override, "active", True))
                        and str(getattr(override, "recording_id", ""))
                        == self._current_recording_id
                    ):
                        return self._as_int(getattr(override, "frame_idx", None))

        references = tuple(getattr(aoi, "references", ()) or ())
        preferred = references
        if self._current_recording_id:
            preferred = tuple(
                reference
                for reference in references
                if str(
                    (getattr(reference, "metadata", {}) or {}).get("recording_id", "")
                )
                == self._current_recording_id
            ) or references
        for reference in preferred:
            frame_idx = self._reference_frame_idx(reference)
            if frame_idx is not None:
                return frame_idx
        return None

    @classmethod
    def _reference_frame_idx(cls, reference: Any) -> int | None:
        metadata = dict(getattr(reference, "metadata", {}) or {})
        for key in ("frame_idx", "frame_index", "anchor_frame_idx", "source_frame_idx"):
            value = cls._as_int(metadata.get(key))
            if value is not None:
                return value
        return None

    @staticmethod
    def _as_int(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return int(float(value))
        except (TypeError, ValueError, OverflowError):
            return None

    @classmethod
    def _normalize_event(cls, event: Any) -> tuple[str, int, int] | None:
        def value(name: str, default: Any = None) -> Any:
            if isinstance(event, dict):
                return event.get(name, default)
            return getattr(event, name, default)

        raw_type = value("event_type", "")
        raw_type = getattr(raw_type, "value", raw_type)
        event_type = cls._EVENT_ALIASES.get(str(raw_type).strip().casefold())
        if event_type is None:
            return None
        start_raw = value("start_us")
        end_raw = value("end_us")
        try:
            if start_raw is None:
                start_raw = float(value("start_time_ms", 0.0) or 0.0) * 1000.0
            if end_raw is None:
                end_time_ms = value("end_time_ms")
                if end_time_ms is not None:
                    end_raw = float(end_time_ms or 0.0) * 1000.0
            start_value = float(start_raw)
            end_value = float(end_raw) if end_raw is not None else start_value
            duration_ms = float(value("duration_ms", 0.0) or 0.0)
        except (TypeError, ValueError, OverflowError):
            return None
        if not isfinite(start_value) or not isfinite(end_value):
            return None
        if bool(value("projected_interval", False)) and end_value <= start_value:
            start = round(start_value)
            return event_type, start, start
        if end_value <= start_value:
            end_value = start_value + max(1.0, duration_ms * 1000.0)
        start = round(start_value)
        return event_type, start, max(start + 1, round(end_value))

    @staticmethod
    def _format_time(time_us: int, short: bool = False) -> str:
        """Keep the legacy Page6 formatting helper for callers outside paint."""
        if short:
            # Compact run-list variant (tenths with a colon separator); kept
            # byte-identical to the legacy Page6 display contract.
            total_ms = max(0, int(time_us)) // 1000
            minutes, milliseconds = divmod(total_ms, 60_000)
            seconds, milliseconds = divmod(milliseconds, 1000)
            return f"{minutes:02d}:{seconds:02d}:{milliseconds // 100:01d}"
        return format_time_us(time_us)


class _Page6TimelineLabels(_Page5TimelineLabels):
    """Frozen AOI labels rendered by the same Page5 label painter."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, labels=_Page6TimelineCanvas.LANES)


class _Page6AoiLibraryCard(QFrame):
    """Clickable AOI card that keeps the existing action buttons intact."""

    clicked = Signal(str)

    def __init__(self, aoi_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.aoi_id = str(aoi_id)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.aoi_id)
            event.accept()
            return
        super().mousePressEvent(event)


class _Page6AoiLibrarySurface(QWidget):
    """Penpot-shaped AOI library that preserves the page-level AOI signals."""

    aoi_selected = Signal(str)
    edit_group_requested = Signal(str, str)
    edit_scope_requested = Signal(str, str)
    create_override_requested = Signal(str)
    delete_override_requested = Signal(str)
    create_group_requested = Signal(str)
    delete_aoi_requested = Signal(str)
    new_frame_aoi_requested = Signal()
    # Add Photo AOI opens the dedicated photo dialog; the legacy reference
    # upload action stays reserved for the hidden reference workspace only.
    new_photo_aoi_requested = Signal()
    new_semantic_aoi_requested = Signal()
    edit_semantic_aoi_requested = Signal(object)
    # Retained for the hidden legacy library; the visible Add Frame AOI
    # action intentionally uses the dedicated frame-edit signal above.
    new_aoi_requested = Signal()
    semantic_save_requested = Signal(object)
    matching_requested = Signal()
    event_source_changed = Signal(str, str, str)  # recording_id, source_kind, event_run_id

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPage6Library")
        self._last_card_density: bool | None = None
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._apply_card_density,
        )
        # The page shell assigns the Golden inspector width; the child surface
        # can contract further when its internal scrollbar is visible.
        self.setMinimumWidth(0)
        self.setMaximumWidth(PAGE5_INSPECTOR_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._aois: tuple[Any, ...] = ()
        self._current_recording_id: str | None = None
        self._recording_label_by_id: dict[str, str] = {}
        self._resolution: Any | None = None
        self._asset_root: Any | None = None
        self._event_run_options: tuple[Any, ...] = ()
        # Catalog read health for the active recording; internal combo
        # rebuilds (external-source sync etc.) inherit it so a failure
        # marker is not silently wiped by a same-recording refresh.
        self._event_catalog_failed: bool = False
        self._analysis_sources_by_recording: dict[str, tuple[Any, ...]] = {}
        self._selected_event_run_by_recording: dict[str, str | None] = {}
        self._external_mapping_event_by_recording: dict[str, str] = {}
        self._selected_aoi_id: str | None = None
        # Standalone page tests and lightweight integrations can keep the
        # legacy inline result card.  The application shell moves this
        # progress into its shared bottom WorkspaceActivityBar.
        self._inline_mapping_progress_visible = True
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        library_panel = QFrame()
        library_panel.setObjectName("aoiPage6LibraryPanel")
        _install_aoi_surface_shadow(library_panel)
        library_panel.setMinimumHeight(250)
        library_layout = QVBoxLayout(library_panel)
        library_layout.setContentsMargins(14, 12, 14, 12)
        library_layout.setSpacing(10)

        title_row = QHBoxLayout()
        title_row.addWidget(QLabel("AOI Library", objectName="aoiPage6SectionTitle"))
        title_row.addStretch(1)
        collapse = QToolButton()
        collapse.setObjectName("aoiPage6TinyTool")
        collapse.setText("⌃")
        collapse.setToolTip("收起 AOI Library")
        title_row.addWidget(collapse)
        library_layout.addLayout(title_row)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.add_frame_btn = QPushButton("Frame")
        self.add_frame_btn.setObjectName("aoiPage6AddButton")
        self.add_frame_btn.clicked.connect(self.new_frame_aoi_requested.emit)
        self.add_frame_btn.setEnabled(False)

        self.add_photo_btn = QPushButton("Photo")
        self.add_photo_btn.setObjectName("aoiPage6AddButton")
        self.add_photo_btn.clicked.connect(self.new_photo_aoi_requested.emit)

        self.add_semantic_btn = QPushButton("YOLO")
        self.add_semantic_btn.setObjectName("aoiPage6AddButton")
        self.add_semantic_btn.clicked.connect(self.new_semantic_aoi_requested.emit)

        for btn, short_text, full_text in (
            (self.add_frame_btn, "Frame", "添加 Frame AOI"),
            (self.add_photo_btn, "Photo", "添加 Photo AOI"),
            (self.add_semantic_btn, "YOLO", "添加 YOLO 语义 AOI"),
        ):
            btn.setText(short_text)
            btn.setToolTip(full_text)
            btn.setAccessibleName(full_text)
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setFixedHeight(32)
            actions.addWidget(btn, 1)

        library_layout.addLayout(actions)

        # AOI-specific inspector actions are attached here by AOIPage. Review
        # can reuse the overlay row for its additional review controls; the
        # base gaze toggles stay beside the source selector on the video bar.
        self.editor_tools_panel = QWidget(library_panel)
        self.editor_tools_panel.setObjectName("aoiPage6EditorTools")
        self.editor_tools_grid = QGridLayout(self.editor_tools_panel)
        self.editor_tools_grid.setContentsMargins(0, 0, 0, 0)
        self.editor_tools_grid.setHorizontalSpacing(8)
        self.editor_tools_grid.setVerticalSpacing(6)
        self.editor_overlay_row = QHBoxLayout()
        self.editor_overlay_row.setContentsMargins(0, 0, 0, 0)
        self.editor_overlay_row.setSpacing(6)
        self.editor_action_row = QHBoxLayout()
        self.editor_action_row.setContentsMargins(0, 0, 0, 0)
        self.editor_action_row.setSpacing(6)
        self.editor_tools_grid.addLayout(self.editor_overlay_row, 0, 0, 1, 2)
        self.editor_tools_grid.addLayout(self.editor_action_row, 1, 0, 1, 2)
        library_layout.addWidget(self.editor_tools_panel)

        scroll = _Page6NestedScrollArea()
        scroll.setObjectName("aoiPage6LibraryScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("aoiPage6LibraryContent")
        self.library_items_layout = QVBoxLayout(content)
        self.library_items_layout.setContentsMargins(0, 0, 0, 0)
        self.library_items_layout.setSpacing(5)
        scroll.setWidget(content)
        library_layout.addWidget(scroll, 1)
        layout.addWidget(library_panel, 1)

        self.run_workspace = QFrame()
        self.run_workspace.setObjectName("aoiPage6RunWorkspace")
        _apply_page5_shadow(self.run_workspace)
        run_layout = QVBoxLayout(self.run_workspace)
        run_layout.setContentsMargins(12, 10, 12, 10)
        run_layout.setSpacing(5)

        run_header = QHBoxLayout()
        run_header.setSpacing(6)
        run_header.addWidget(QLabel("运行 Mapping", objectName="aoiPage6SectionTitle"))
        run_header.addStretch(1)
        self.run_status_lbl = QLabel("选择录制")
        self.run_status_lbl.setObjectName("aoiPage6RunStatus")
        self.run_status_lbl.setAccessibleName("Mapping 运行条件")
        self.run_status_lbl.setProperty("stateKind", "attention")
        # The run gate is AOI Library coverage of the run-row selection now;
        # the old per-recording status label stays wired for state consumers
        # but is no longer displayed.
        self.run_status_lbl.hide()
        run_header.addWidget(self.run_status_lbl)
        run_layout.addLayout(run_header)

        self.run_subtitle = QLabel("YOLO V3 · GPU")
        self.run_subtitle.setObjectName("aoiPage6RunSubtitle")
        run_layout.addWidget(self.run_subtitle)

        # Kept as the source model for the video preview combo above the
        # workspace. Mapping input is prepared from AOI Library provenance.
        self.event_run_combo = AoiRunComboBox(self)
        self.event_run_combo.setObjectName("aoiPage6EventRunCombo")
        self.event_run_combo.setMaxVisibleItems(8)
        self.event_run_combo.setToolTip(
            "仅供视频预览的 Event 选项模型使用，不作为 Mapping 输入。"
        )
        self.event_run_combo.currentIndexChanged.connect(self._on_event_run_changed)
        self.event_run_combo.hide()
        self._mapping_preflight = None
        self._mapping_preflight_ready = False
        self._mapping_preflight_error_message = ""

        self.computation_title = QLabel("计算量")
        self.computation_title.setObjectName("aoiPage6RunParameterTitle")
        run_layout.addWidget(self.computation_title)
        computation_grid = QGridLayout()
        computation_grid.setContentsMargins(0, 0, 0, 0)
        computation_grid.setHorizontalSpacing(10)
        computation_grid.setVerticalSpacing(4)
        self.coverage_mode_combo = QComboBox()
        self.coverage_mode_combo.setObjectName("aoiPage6CoverageMode")
        self.coverage_mode_combo.addItem("25%", "slow")
        self.coverage_mode_combo.addItem("50%", "medium")
        self.coverage_mode_combo.addItem("100%", "fast")
        self.coverage_mode_combo.setAccessibleName("候选帧覆盖率")
        self.coverage_mode_combo.setToolTip(
            "在 fixation 相关帧中抽取候选帧的比例。100% 通常处理更多帧；这不是全视频帧数上限。"
        )
        self.shortlist_max_spin = AoiStepperSpinBox()
        self.shortlist_max_spin.setObjectName("aoiPage6ShortlistMax")
        self.shortlist_max_spin.setRange(1, 2_147_483_647)
        self.shortlist_max_spin.setValue(4)
        self.shortlist_max_spin.setAccessibleName("每帧候选上限")
        self.shortlist_max_spin.setToolTip(
            "每帧进入后续证据计算的空间候选 AOI 数上限，不是 YOLO 检测物体总数。"
        )

        def add_run_setting(
            target_grid: QGridLayout,
            title: str,
            control: QWidget,
            row: int,
            column: int,
            tooltip: str,
        ) -> None:
            field = QWidget(self.run_workspace)
            field.setObjectName("aoiPage6RunSettingField")
            field.setMinimumWidth(0)
            field_layout = QVBoxLayout(field)
            field_layout.setContentsMargins(0, 0, 0, 0)
            field_layout.setSpacing(2)
            label = self._run_field_label(title)
            label.setFixedHeight(16)
            label.setMinimumWidth(0)
            field_layout.addWidget(label)
            control.setMinimumWidth(0)
            control.setToolTip(tooltip)
            field_layout.addWidget(control)
            target_grid.addWidget(field, row, column)

        add_run_setting(
            computation_grid,
            "候选帧覆盖率", self.coverage_mode_combo, 0, 0,
            self.coverage_mode_combo.toolTip(),
        )
        add_run_setting(
            computation_grid,
            "每帧候选上限", self.shortlist_max_spin, 0, 1,
            self.shortlist_max_spin.toolTip(),
        )
        computation_grid.setColumnStretch(0, 1)
        computation_grid.setColumnStretch(1, 1)
        run_layout.addLayout(computation_grid)

        self.decision_title = QLabel("匹配判定")
        self.decision_title.setObjectName("aoiPage6RunParameterTitle")
        run_layout.addWidget(self.decision_title)
        decision_grid = QGridLayout()
        decision_grid.setContentsMargins(0, 0, 0, 0)
        decision_grid.setHorizontalSpacing(10)
        decision_grid.setVerticalSpacing(4)
        self.matched_score_spin = AoiStepperDoubleSpinBox()
        self.matched_score_spin.setObjectName("aoiPage6MatchedScoreMinimum")
        self.matched_score_spin.setRange(0.0, 1.0)
        self.matched_score_spin.setDecimals(2)
        self.matched_score_spin.setSingleStep(0.01)
        self.matched_score_spin.setValue(0.60)
        self.matched_score_spin.setAccessibleName("最低匹配分")
        self.matched_score_spin.setToolTip(
            "P7 最终 MATCHED 的平均分门槛；提高会让匹配更严格。"
        )
        self.matched_margin_spin = AoiStepperDoubleSpinBox()
        self.matched_margin_spin.setObjectName("aoiPage6MatchedMarginMinimum")
        self.matched_margin_spin.setRange(0.0, 1.0)
        self.matched_margin_spin.setDecimals(2)
        self.matched_margin_spin.setSingleStep(0.01)
        self.matched_margin_spin.setValue(0.06)
        self.matched_margin_spin.setAccessibleName("领先分差")
        self.matched_margin_spin.setToolTip(
            "P7 第一候选相对第二候选的最低分差；最终状态仍受最少支持帧数等内部规则约束。"
        )
        add_run_setting(
            decision_grid,
            "最低匹配分", self.matched_score_spin, 0, 0,
            self.matched_score_spin.toolTip(),
        )
        add_run_setting(
            decision_grid,
            "领先分差", self.matched_margin_spin, 0, 1,
            self.matched_margin_spin.toolTip(),
        )
        computation_grid.setColumnStretch(0, 1)
        computation_grid.setColumnStretch(1, 1)
        run_layout.addLayout(decision_grid)

        self.match_btn = RecordingBatchRunButton(
            "开始 YOLO V3 Mapping",
            fixed_height=50,
            border_radius=8,
            object_name="aoiPage6MatchButton",
            parent=self,
        )
        self.match_btn.setAccessibleName("开始 YOLO V3 Mapping")
        self.match_btn.setToolTip(
            "按 AOI Library 的 source、Event lineage 和 AOI reference 运行 YOLO V3；顶部 Event 选择只影响视频预览。"
        )
        self.match_btn.right_button.setToolTip(
            "按 AOI Library 的 source、Event lineage 和 AOI reference 运行 YOLO V3；顶部 Event 选择只影响视频预览。"
        )
        self.match_btn.setRunEnabled(False, "等待 Mapping 资源核验。")
        self.match_btn.clicked.connect(self._on_match_clicked)
        self.match_btn.selectionChanged.connect(lambda _ids: self._update_run_gating())
        self.run_btn = self.match_btn
        run_layout.addWidget(self.match_btn)
        # Keep the run surface at its natural content height.  The library
        # takes the reclaimed vertical space above it, while this card keeps
        # the primary action as the last control with no internal blank band.
        layout.addWidget(self.run_workspace, 0)
        self._rebuild_event_run_combo()

        self.match_progress_card = QFrame()
        self.match_progress_card.setObjectName("aoiPage6MatchProgressCard")
        progress_layout = QVBoxLayout(self.match_progress_card)
        progress_layout.setContentsMargins(10, 8, 10, 8)
        progress_layout.setSpacing(5)
        progress_header = QHBoxLayout()
        self.match_stage_lbl = QLabel("未开始")
        self.match_stage_lbl.setObjectName("aoiPage6MatchStage")
        progress_header.addWidget(self.match_stage_lbl, 1)
        self.match_percent_lbl = QLabel("0%")
        self.match_percent_lbl.setObjectName("aoiPage6MatchPercent")
        progress_header.addWidget(self.match_percent_lbl)
        progress_layout.addLayout(progress_header)
        self.match_progress_bar = QProgressBar()
        self.match_progress_bar.setObjectName("aoiPage6MatchProgressBar")
        self.match_progress_bar.setRange(0, 100)
        self.match_progress_bar.setValue(0)
        self.match_progress_bar.setTextVisible(False)
        progress_layout.addWidget(self.match_progress_bar)
        self.match_result_lbl = QLabel("")
        self.match_result_lbl.setObjectName("aoiPage6MatchResult")
        self.match_result_lbl.setWordWrap(True)
        progress_layout.addWidget(self.match_result_lbl)
        layout.addWidget(self.match_progress_card)
        self.match_progress_card.hide()

        # Compatibility handle retained for older page tests and controller
        # integrations; the Penpot surface intentionally does not show it.
        self.library_total = QLabel("Total AOIs: 0")
        self.library_total.setObjectName("aoiPage6LibraryTotal")
        self.library_total.hide()
        layout.addWidget(self.library_total)
        self.new_aoi_btn = self.add_frame_btn

    @staticmethod
    def _run_field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("aoiPage6RunFieldLabel")
        label.setMinimumWidth(48)
        label.setFixedHeight(28)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return label

    @staticmethod
    def _event_run_value(run: Any, name: str, default: Any = None) -> Any:
        if isinstance(run, dict):
            return run.get(name, default)
        return getattr(run, name, default)

    @classmethod
    def _event_run_recording_id(cls, run: Any) -> str:
        provenance = cls._event_run_value(run, "provenance")
        return str(
            cls._event_run_value(run, "recording_id", "")
            or cls._event_run_value(provenance, "recording_id", "")
            or ""
        )

    @classmethod
    def _event_run_source_kind(cls, run: Any) -> str:
        raw_kind = cls._event_run_value(
            run,
            "source_kind",
            cls._event_run_value(run, "event_source_kind", ""),
        )
        raw_kind = getattr(raw_kind, "value", raw_kind)
        kind = str(raw_kind or "").strip().casefold()
        algorithm = str(cls._event_run_value(run, "algorithm_id", "") or "").casefold()
        if kind in {"native", "device_native", "original", "vendor"} or algorithm in {
            "vendor",
            "vendor_events",
        }:
            return "NATIVE"
        if kind in {"sync", "sync_fixation", "fixation_sync"}:
            return "SYNC_FIXATION"
        return "RECOMPUTED"

    @classmethod
    def _event_run_id(cls, run: Any) -> str:
        return str(cls._event_run_value(run, "event_run_id", "") or "")

    @classmethod
    def _event_run_status(cls, run: Any) -> str:
        return str(cls._event_run_value(run, "status", "completed") or "completed").casefold()

    def _set_event_item_kind(self, index: int, source_kind: str) -> None:
        self.event_run_combo.setItemData(
            index,
            str(source_kind),
            _EVENT_SOURCE_KIND_ROLE,
        )

    def _add_disabled_event_item(self, label: str, event_run_id: str) -> None:
        index = self.event_run_combo.add_colored_item(label, event_run_id, "#AAB4C2")
        model = self.event_run_combo.model()
        if hasattr(model, "item") and callable(getattr(model, "item", None)):
            item = model.item(index)
            if item is not None and hasattr(item, "setEnabled"):
                item.setEnabled(False)

    @staticmethod
    def _event_source_color(source_kind: str) -> str:
        return {
            "NATIVE": "#718096",
            "RECOMPUTED": "#3B82F6",
            "SYNC_FIXATION": "#12B886",
            "SYNC_FIXATION_RESERVED": "#12B886",
            "UNAVAILABLE": "#AAB4C2",
        }.get(str(source_kind), "#3B82F6")

    def _rebuild_event_run_combo(
        self,
        preferred_event_run_id: str | None = None,
        catalog_failed: bool | None = None,
    ) -> None:
        if not hasattr(self, "event_run_combo"):
            return
        if catalog_failed is None:
            catalog_failed = self._event_catalog_failed
        recording_id = self._current_recording_id
        previous = preferred_event_run_id
        if previous is None and recording_id:
            previous = self._selected_event_run_by_recording.get(recording_id)

        self.event_run_combo.blockSignals(True)
        self.event_run_combo.clear()
        added_local_runs = False
        if not recording_id:
            self._add_disabled_event_item("暂无可用 Event · 请先选择 recording", "")
            self._set_event_item_kind(0, "UNAVAILABLE")
        else:
            self.event_run_combo.add_colored_item(
                "原厂 Event · Native",
                NATIVE_EVENT_RUN_ID,
                self._event_source_color("NATIVE"),
            )
            self._set_event_item_kind(0, "NATIVE")
            self.event_run_combo.setItemData(
                0,
                "使用当前 recording 中的设备/厂商原始事件。",
                Qt.ItemDataRole.ToolTipRole,
            )

            for run in self._event_run_options:
                run_id = self._event_run_id(run)
                if not run_id or run_id == NATIVE_EVENT_RUN_ID:
                    continue
                run_recording_id = self._event_run_recording_id(run)
                if run_recording_id and run_recording_id != recording_id:
                    continue
                if self._event_run_status(run) not in {"completed", "succeeded", "success"}:
                    continue
                source_kind = self._event_run_source_kind(run)
                if source_kind == "NATIVE":
                    continue
                added_local_runs = True
                algorithm = str(self._event_run_value(run, "algorithm_id", "event") or "event")
                created = str(self._event_run_value(run, "created_at_utc", "") or "")[:19]
                if source_kind == "SYNC_FIXATION":
                    label = analysis_source_display_name(
                        source_id=run_id,
                        source_kind="synced_external",
                        created_at_utc=created,
                        fallback="同步视频+同步事件",
                    )
                else:
                    label = f"重新分割 Event · {algorithm}"
                    if created:
                        label += f" · {created}"
                index = self.event_run_combo.add_colored_item(
                    label,
                    run_id,
                    self._event_source_color(source_kind),
                )
                self._set_event_item_kind(index, source_kind)
                total_events = self._event_run_value(run, "total_events")
                detail = f"event_run_id: {run_id}"
                if total_events is not None:
                    detail += f" · {total_events:,} events"
                self.event_run_combo.setItemData(index, detail, Qt.ItemDataRole.ToolTipRole)

            external_source_id = self._external_mapping_event_by_recording.get(recording_id)
            if external_source_id:
                external_source = self._source_for_id(recording_id, external_source_id)
                external_label = analysis_source_display_name(
                    external_source,
                    source_id=external_source_id,
                    source_kind="synced_external",
                    fallback="同步视频+同步事件",
                )
                index = self.event_run_combo.add_colored_item(
                    f"外部映射 Event · {external_label}",
                    external_source_id,
                    self._event_source_color("SYNC_FIXATION"),
                )
                self._set_event_item_kind(index, "SYNC_FIXATION")
                self.event_run_combo.setItemData(
                    index,
                    (
                        f"analysis_source_id: {external_source_id} · "
                        "使用外部视频上的 fixation 位置与持续时间。"
                    ),
                    Qt.ItemDataRole.ToolTipRole,
                )

            # A failed catalog read must stay distinguishable from a
            # genuinely empty catalog: without this marker the selector
            # would silently claim "native events only".
            if catalog_failed and not added_local_runs:
                failed_index = self.event_run_combo.count()
                self._add_disabled_event_item(
                    "计算 Event 目录读取失败 · 重进页面可重试",
                    _EVENT_CATALOG_FAILED_ID,
                )
                self._set_event_item_kind(failed_index, "UNAVAILABLE")

        # Keep the future SYN integration visible without presenting a
        # placeholder as a runnable event source.  A real sync option can
        # later arrive through ``set_event_run_options`` with source_kind
        # ``SYNC_FIXATION`` and will be rendered as an enabled item above.
        sync_index = self.event_run_combo.add_colored_item(
            "Sync fixation · 预留接口",
            _SYNC_FIXATION_RESERVED_ID,
            self._event_source_color("SYNC_FIXATION_RESERVED"),
        )
        self._set_event_item_kind(sync_index, "SYNC_FIXATION_RESERVED")
        self.event_run_combo.setItemData(
            sync_index,
            "等待 Sync 页面提供新的 fixation event run。",
            Qt.ItemDataRole.ToolTipRole,
        )
        sync_item = self.event_run_combo.model().item(sync_index)
        if sync_item is not None:
            sync_item.setEnabled(False)

        target = self.event_run_combo.findData(previous)
        if target < 0 and recording_id:
            target = self.event_run_combo.findData(NATIVE_EVENT_RUN_ID)
        if target >= 0:
            self.event_run_combo.setCurrentIndex(target)
        self.event_run_combo.blockSignals(False)

        selected = self.selected_event_run_id
        if recording_id:
            self._selected_event_run_by_recording[recording_id] = selected
        self._update_run_status()

    @property
    def selected_event_run_id(self) -> str | None:
        if not hasattr(self, "event_run_combo"):
            return None
        value = self.event_run_combo.currentData(Qt.ItemDataRole.UserRole)
        if not value or str(value) in {
            _SYNC_FIXATION_RESERVED_ID,
            _EVENT_CATALOG_FAILED_ID,
        }:
            return None
        return str(value)

    @property
    def selected_event_source_kind(self) -> str:
        if not hasattr(self, "event_run_combo"):
            return "UNSELECTED"
        value = self.event_run_combo.currentData(_EVENT_SOURCE_KIND_ROLE)
        return str(value or "UNSELECTED")

    def _update_run_status(self) -> None:
        if not hasattr(self, "run_status_lbl"):
            return
        if not self._current_recording_id:
            self._set_run_status(
                "选择录制",
                "attention",
                "请先选择一个 recording，再检查 V3 Mapping 输入。",
            )
            return
        if self._mapping_preflight_ready and self._mapping_preflight is not None:
            event_label = str(
                getattr(self._mapping_preflight, "event_label", "") or ""
            ).strip()
            analysis_source_id = str(
                getattr(self._mapping_preflight, "analysis_source_id", "") or ""
            ).strip()
            detail = (
                f"当前输入：{event_label or '默认事件来源'}"
                f"（{analysis_source_id}）；完整输入摘要见底部工作区。"
            )
            skip_notice = getattr(self, "_frame_aoi_skip_notice", "")
            if skip_notice:
                detail = f"{detail} {skip_notice}"
            self._set_run_status("就绪 · 可运行", "ready", detail)
        elif self._mapping_preflight_error_message:
            detail = "缺少当前 recording 的必要资源；具体缺失项见底部工作区。"
            view = self._mapping_preflight
            missing = tuple(getattr(view, "missing", ()) or ()) if view is not None else ()
            if missing:
                first = missing[0]
                first_role = ""
                if hasattr(first, "get"):
                    first_role = str(first.get("role", "") or "").strip()
                if first_role:
                    detail = (
                        f"缺少当前 recording 的必要资源（{first_role} 等）；"
                        "具体缺失项见底部工作区。"
                    )
            self._set_run_status("资源不完整", "attention", detail)
        else:
            self._set_run_status(
                "正在检查",
                "checking",
                "正在核验当前 recording 的视频、注视事件与 AOI reference 资源。",
            )

    def _set_run_status(self, text: str, state: str, detail: str = "") -> None:
        self.run_status_lbl.setText(text)
        self.run_status_lbl.setProperty("stateKind", state)
        self.run_status_lbl.setToolTip(detail)
        self.run_status_lbl.setAccessibleDescription(detail or text)
        style = self.run_status_lbl.style()
        style.unpolish(self.run_status_lbl)
        style.polish(self.run_status_lbl)
        self.run_status_lbl.update()

    def _on_event_run_changed(self, index: int) -> None:
        if index < 0:
            return
        source_id = self.selected_event_run_id
        if not source_id and self.selected_event_source_kind == "SYNC_FIXATION_RESERVED":
            return
        recording_id = self._current_recording_id
        if recording_id:
            self._selected_event_run_by_recording[recording_id] = source_id
        self._update_run_status()
        if recording_id:
            self.event_source_changed.emit(
                recording_id,
                self.selected_event_source_kind,
                source_id or "",
            )

    def _on_match_clicked(self) -> None:
        # The run scope is owned by the match control's selection; the left
        # list's active recording and its preflight never gate this action.
        if self.match_btn.isRunEnabled():
            self.matching_requested.emit()

    def set_mapping_preflight_started(self) -> None:
        self._mapping_preflight = None
        self._mapping_preflight_ready = False
        self._mapping_preflight_error_message = ""
        self._update_run_status()
        self._update_run_gating()

    def set_mapping_preflight_result(self, prepared: Any) -> None:
        self._mapping_preflight = prepared
        self._mapping_preflight_ready = bool(getattr(prepared, "ready", False))
        scope = getattr(prepared, "prepared_scope", None) or {}
        self._frame_aoi_skip_notice = frame_aoi_skip_notice(
            scope.get("excluded_bindings", ()) if hasattr(scope, "get") else ()
        )
        if not self._mapping_preflight_ready:
            self._mapping_preflight_error_message = str(
                getattr(prepared, "message", "") or "Mapping 资源不完整。"
            )
        else:
            self._mapping_preflight_error_message = ""
        # Preflight describes the left-list recording for editor context only;
        # it must never write that recording into the run control's selection.
        self._update_run_status()
        self._update_run_gating()

    def set_mapping_preflight_error(self, error: Any) -> None:
        self._mapping_preflight = None
        self._mapping_preflight_ready = False
        message = str(getattr(error, "message", error) or "输入检查未通过。")
        self._mapping_preflight_error_message = message
        self._update_run_status()
        self._update_run_gating()

    def set_event_run_options(
        self,
        runs: Sequence[Any],
        preferred_run_id: str | None = None,
        catalog_failed: bool = False,
    ) -> None:
        """Populate native/recomputed Event sources for the active recording."""
        self._event_run_options = tuple(runs)
        self._event_catalog_failed = bool(catalog_failed)
        self._rebuild_event_run_combo(
            preferred_run_id,
            catalog_failed=catalog_failed,
        )

    def set_analysis_sources_by_recording(self, sources_by_recording: Any) -> None:
        """Provide source metadata used only for operator-facing labels."""
        items = (
            sources_by_recording.items()
            if hasattr(sources_by_recording, "items")
            else ()
        )
        self._analysis_sources_by_recording = {
            str(recording_id): tuple(sources or ())
            for recording_id, sources in items
            if str(recording_id or "").strip()
        }
        self._render()
        self._rebuild_event_run_combo(
            self._selected_event_run_by_recording.get(self._current_recording_id)
            if self._current_recording_id
            else None
        )

    def _source_for_id(self, recording_id: str | None, source_id: str | None) -> Any | None:
        target_id = str(source_id or "").strip()
        if not target_id:
            return None
        for source in self._analysis_sources_by_recording.get(str(recording_id or ""), ()):
            if str(getattr(source, "source_id", "") or "") == target_id:
                return source
        return None

    def set_external_mapping_event_source(
        self,
        recording_id: str,
        source_id: str | None,
    ) -> None:
        """Expose the selected external source as the fixation mapping event.

        This is a mapping-stage event context, not a projected EVT run.  The
        external fixation table already carries position, frame range, and
        duration; the backend consumes it through ``analysis_source_id``.
        """
        recording = str(recording_id or "").strip()
        source = str(source_id or "").strip()
        if not recording:
            return
        if source:
            self._external_mapping_event_by_recording[recording] = source
        else:
            self._external_mapping_event_by_recording.pop(recording, None)
        if recording == self._current_recording_id:
            preferred = source or self._selected_event_run_by_recording.get(recording)
            self._rebuild_event_run_combo(preferred)

    def external_mapping_event_for_recording(self, recording_id: str | None) -> str:
        """Return the current data source's external mapping event pin, if any."""
        return str(
            self._external_mapping_event_by_recording.get(str(recording_id or ""), "") or ""
        ).strip()

    def set_selected_event_run_id(self, event_run_id: str | None) -> None:
        """Mirror Event Detection or a future Sync page's selected source."""
        recording_id = self._current_recording_id
        if not recording_id:
            return
        selected = str(event_run_id) if event_run_id else None
        self._selected_event_run_by_recording[recording_id] = selected
        index = self.event_run_combo.findData(selected)
        if index < 0 and selected:
            index = self.event_run_combo.add_colored_item(
                f"当前 Event · {selected}",
                selected,
                self._event_source_color("RECOMPUTED"),
            )
            self._set_event_item_kind(index, "RECOMPUTED")
            self.event_run_combo.setItemData(
                index,
                f"event_run_id: {selected}",
                Qt.ItemDataRole.ToolTipRole,
            )
        if index >= 0:
            self.event_run_combo.blockSignals(True)
            self.event_run_combo.setCurrentIndex(index)
            self.event_run_combo.blockSignals(False)
        self._update_run_status()

    def mapping_v3_settings(self) -> WeightedMappingV3SettingsView:
        """Snapshot the visible stable-V3 operator settings for one run."""
        return WeightedMappingV3SettingsView(
            config_overrides={
                "coverage_mode": str(self.coverage_mode_combo.currentData() or "slow"),
                "spatial_shortlist_max_per_frame": int(self.shortlist_max_spin.value()),
                "matched_score_minimum": float(self.matched_score_spin.value()),
                "matched_margin_minimum": float(self.matched_margin_spin.value()),
            },
        )

    def set_mapping_v3_defaults(
        self,
        *,
        coverage_mode: str,
        spatial_shortlist_max_per_frame: int,
        matched_score_minimum: float,
        matched_margin_minimum: float,
    ) -> None:
        """Prefill the visible run-settings form from the saved defaults."""
        index = self.coverage_mode_combo.findData(str(coverage_mode))
        if index >= 0:
            self.coverage_mode_combo.setCurrentIndex(index)
        self.shortlist_max_spin.setValue(int(spatial_shortlist_max_per_frame))
        self.matched_score_spin.setValue(float(matched_score_minimum))
        self.matched_margin_spin.setValue(float(matched_margin_minimum))
        self._v3_settings_touched = False

    def install_mapping_v3_touch_guard(self) -> None:
        """Flag the form as operator-edited on any manual change (settings B).

        Installed once by bootstrap *after* the initial prefill so programmatic
        defaults never count as user edits.
        """
        if getattr(self, "_v3_touch_guard_installed", False):
            return
        self._v3_touch_guard_installed = True
        self._v3_settings_touched = False
        self.coverage_mode_combo.currentIndexChanged.connect(
            lambda _i: setattr(self, "_v3_settings_touched", True)
        )
        self.shortlist_max_spin.valueChanged.connect(
            lambda _v: setattr(self, "_v3_settings_touched", True)
        )
        self.matched_score_spin.valueChanged.connect(
            lambda _v: setattr(self, "_v3_settings_touched", True)
        )
        self.matched_margin_spin.valueChanged.connect(
            lambda _v: setattr(self, "_v3_settings_touched", True)
        )

    def _set_run_settings_enabled(self, enabled: bool) -> None:
        for widget in (
            self.coverage_mode_combo,
            self.shortlist_max_spin,
            self.matched_score_spin,
            self.matched_margin_spin,
        ):
            widget.setEnabled(enabled)

    @staticmethod
    def _mapping_stage_label(stage: str) -> str:
        labels = {
            "INITIALIZING_MODELS": "初始化 YOLO V3 模型",
            "PREPARING_INPUTS": "检查 V3 输入",
            "MATERIALIZING_NATIVE_EVENTS": "读取已固定的 Event 输入",
            "SEGMENTING_FIXATIONS": "处理 fixation 候选帧",
            "ASSOCIATING_CANDIDATES": "整理 fixation 候选",
            "P0_PREPARING_INPUTS": "准备输入数据与 AOI 库",
            "P1_SELECTING_FRAMES": "P1: 挑选代表性候选帧",
            "P2_EXTRACTING_ROIS": "P2: 提取注视区域 ROI",
            "P3_SEGMENTING_MASKS": "P3: 生成候选掩码",
            "P4_REGION_HYPOTHESES": "P4: 构建候选区域并筛选 P4S",
            "P5C_DINO_RETRIEVAL": "P5C: DINOv2 特征检索",
            "P5V_LIGHTGLUE_VERIFICATION": "P5V: LightGlue 几何配准校验",
            "P6_EVIDENCE_FUSION": "P6: 帧级多源证据融合",
            "P7_DECISION": "P7: Fixation 最终裁决与决策",
            "EXPORTING_PHASE8_RESULTS": "P8: 导出 Phase 8 汇总表",
            "P8_FINALIZING": "P8: 保存结果与导出汇总",
            "CANCELLING": "正在取消",
            "COMPLETED": "运行完成",
        }
        raw = str(stage).strip()
        if ":" in raw:
            prefix, key = (part.strip() for part in raw.split(":", 1))
            translated = labels.get(key, key.replace("_", " ").title())
            return f"{translated} · {prefix}"
        return labels.get(raw, raw.replace("_", " ").title())

    def set_inline_mapping_progress_visible(self, visible: bool) -> None:
        """Toggle the legacy in-page progress card.

        The shared application shell sets this to ``False`` so run feedback
        has one consistent home at the bottom of the window.  The default is
        kept ``True`` for the page's standalone embedding contract.
        """
        self._inline_mapping_progress_visible = bool(visible)
        if self._inline_mapping_progress_visible:
            self.match_progress_card.show()
        else:
            self.match_progress_card.hide()

    def _refresh_inline_mapping_progress(self) -> None:
        if self._inline_mapping_progress_visible:
            self.match_progress_card.show()
        else:
            self.match_progress_card.hide()

    def set_matching_started(self) -> None:
        self._refresh_inline_mapping_progress()
        self.match_progress_bar.setValue(0)
        self.match_percent_lbl.setText("0%")
        self.match_stage_lbl.setText("排队中")
        self.match_result_lbl.clear()
        self._set_run_status("运行中", "running", "YOLO V3 正在执行当前冻结的 Mapping 输入。")
        self._set_run_settings_enabled(False)
        self.match_btn.setBusy(True)
        self.match_btn.setText("运行中…")

    def set_matching_progress(self, percent: int, stage: str) -> None:
        value = max(0, min(100, int(percent)))
        self._refresh_inline_mapping_progress()
        self.match_progress_bar.setValue(value)
        self.match_percent_lbl.setText(f"{value}%")
        self.match_stage_lbl.setText(self._mapping_stage_label(self._humanize_stage_text(stage)))
        self.match_result_lbl.clear()
        self._set_run_status(
            "运行中",
            "running",
            f"YOLO V3 正在执行，当前进度 {value}%。",
        )
        self._set_run_settings_enabled(False)
        self.match_btn.setEnabled(False)
        self.match_btn.setText(f"运行中 · {value}%")

    def enabled_mapping_aoi_ids(
        self,
        recording_id: str | None = None,
    ) -> tuple[str, ...]:
        """Return all enabled AOIs in scope for one recording (composite planning)."""
        target_recording_id = str(
            recording_id or self._current_recording_id or ""
        ).strip()
        selected: list[str] = []
        for aoi in self._aois:
            if not bool(getattr(aoi, "enabled", True)):
                continue
            aoi_id = str(getattr(aoi, "aoi_id", "")).strip()
            if not aoi_id:
                continue
            variants = tuple(getattr(aoi, "variants", ()) or ())
            if not variants:
                if getattr(aoi, "references", ()) or getattr(aoi, "semantic_label", None):
                    selected.append(aoi_id)
                continue
            applies = False
            for variant in variants:
                if not bool(getattr(variant, "active", True)):
                    continue
                scope_mode = str(getattr(variant, "scope_mode", "ALL") or "ALL").upper()
                recording_ids = {
                    str(value).strip()
                    for value in (getattr(variant, "recording_ids", ()) or ())
                    if str(value).strip()
                }
                if not target_recording_id or scope_mode == "ALL" or target_recording_id in recording_ids:
                    applies = True
                    break
            if applies:
                selected.append(aoi_id)
        return tuple(dict.fromkeys(selected))

    def mapping_plan_settings(self) -> AoiCompositeMappingSettingsView:
        """Snapshot composite execution settings from visible controls."""
        coverage = str(self.coverage_mode_combo.currentData() or "medium")
        candidate_limit = int(self.shortlist_max_spin.value())
        ref_min = float(self.matched_score_spin.value())
        ref_margin = float(self.matched_margin_spin.value())
        return AoiCompositeMappingSettingsView(
            coverage_mode=coverage,
            candidate_limit=candidate_limit,
            reference_min_score=ref_min,
            reference_lead_margin=ref_margin,
            custom_min_score=ref_min,
            custom_lead_margin=ref_margin,
        )

    def set_mapping_plan_preflight(self, preflight: Any) -> None:
        """Apply composite preflight results to the run monitor."""
        self.set_mapping_preflight_result(preflight)

    def set_composite_matching_result(self, result: Any) -> None:
        status = str(getattr(result, "status", "")).upper()
        fixation_count = int(getattr(result, "fixation_count", 0) or getattr(result, "total_fixations", 0) or 0)
        self._refresh_inline_mapping_progress()
        self._set_run_settings_enabled(True)
        self.match_btn.setBusy(False)
        self._update_run_gating()
        self._update_run_status()
        if not self._is_v3_mapping_result(result):
            self.match_stage_lbl.setText("结果版本不匹配")
            self.match_result_lbl.setText(
                "Page6 运行工作区只接受 YOLO V3 结果；请检查该运行的 algorithm_version。"
            )
            self.match_btn.setText("运行 Mapping")
            return
        matched = int(getattr(result, "matched_count", 0) or 0)
        ambiguous = int(getattr(result, "ambiguous_count", 0) or 0)
        not_matched = int(getattr(result, "not_matched_count", 0) or 0)
        source_id = str(getattr(result, "analysis_source_id", "") or "—")
        source_kind = str(getattr(result, "analysis_source_kind", "") or "unknown")
        event_run_id = str(getattr(result, "event_run_id", "") or "")
        event_projection_id = str(getattr(result, "event_projection_id", "") or "")
        event_label = (
            f"external projection {event_projection_id or event_run_id or '—'}"
            if source_kind == "synced_external"
            else f"native Event {event_run_id or '—'}"
        )
        device = str(getattr(result, "device_resolved", "") or "—")
        algorithm = str(getattr(result, "algorithm_version", "yolo_v3.0_stable") or "YOLO V3")
        run_id = str(getattr(result, "run_id", "") or "—")
        message = str(getattr(result, "message", "") or "")
        rec_id = str(getattr(result, "recording_id", "") or "").strip()
        rec_label = self._recording_label(rec_id)
        rec_prefix = f"录制: {rec_label}\n" if rec_id else ""
        if status == "COMPLETED":
            self.match_progress_bar.setValue(100)
            self.match_percent_lbl.setText("100%")
            self.match_stage_lbl.setText(f"{f'录制 {rec_label} · ' if rec_id else ''}YOLO V3 运行完成")
            self.match_result_lbl.setText(
                f"{rec_prefix}"
                f"{algorithm} · Run {run_id}\n"
                f"MATCHED {matched} · AMBIGUOUS {ambiguous} · NOT_MATCHED {not_matched} · Fixation {fixation_count}\n"
                f"Source {source_kind} · {source_id} · {event_label} · Device {device}"
            )
        else:
            label = {"CANCELLED": "已取消", "FAILED": "运行失败"}.get(
                status, status or "未完成"
            )
            self.match_stage_lbl.setText(f"{f'录制 {rec_label} · ' if rec_id else ''}YOLO V3 · {label}")
            self.match_result_lbl.setText(
                f"{rec_prefix}"
                f"Run {run_id} · Source {source_kind} · {source_id} · {event_label} · Device {device}\n"
                f"{message or 'YOLO V3 run did not complete.'}"
            )
        self.match_btn.setText("重新运行")

    set_matching_result = set_composite_matching_result

    @staticmethod
    def _is_v3_mapping_result(result: Any) -> bool:
        algorithm = str(getattr(result, "algorithm_version", "") or "").casefold()
        return isinstance(result, AoiWeightedMappingV3RunView) or algorithm.startswith("yolo_v3")

    def set_matching_error(self, error: Any) -> None:
        message = str(getattr(error, "message", error) or "")
        self._refresh_inline_mapping_progress()
        self._set_run_settings_enabled(True)
        self.match_btn.setBusy(False)
        self._update_run_gating()
        self._update_run_status()
        self.match_btn.setText("重新运行")
        self.match_stage_lbl.setText("运行失败")
        self.match_percent_lbl.setText("—")
        self.match_result_lbl.setText(f"YOLO V3 · {message or 'Mapping failed.'}")

    def set_recording_label_by_id(self, mapping: Any) -> None:
        """Store recording_id -> batch label pairs for run-card rendering."""
        items = mapping.items() if hasattr(mapping, "items") else ()
        self._recording_label_by_id = {
            str(rid): str(label or "").strip()
            for rid, label in items
            if str(rid or "").strip()
        }

    def _recording_label(self, recording_id: str) -> str:
        """Prefer the operator-facing batch label over the raw recording key."""
        value = str(recording_id or "").strip()
        return self._recording_label_by_id.get(value, value)

    def _humanize_stage_text(self, stage: str) -> str:
        """Render embedded recording keys as batch labels inside stage text."""
        text = str(stage or "")
        for rid, label in self._recording_label_by_id.items():
            if rid and rid in text and label:
                text = text.replace(rid, label)
        return text

    def set_matching_item_failed(self, recording_label: str, message: str) -> None:
        """Show one batch item's failure on the run card and release the button."""
        label = str(recording_label or "").strip()
        text = str(message or "").strip() or "Mapping failed."
        self._refresh_inline_mapping_progress()
        self._set_run_settings_enabled(True)
        self.match_btn.setBusy(False)
        self._update_run_gating()
        self._update_run_status()
        self.match_btn.setText("重新运行")
        self.match_stage_lbl.setText(
            f"录制 {label} · 运行失败" if label else "运行失败"
        )
        self.match_percent_lbl.setText("—")
        self.match_result_lbl.setText(
            f"录制: {label}\n{text}" if label else text
        )

    def set_aois(self, aois: Sequence[Any]) -> None:
        self._aois = tuple(aois)
        available_ids = {
            str(getattr(aoi, "aoi_id", "")).strip()
            for aoi in self._aois
            if str(getattr(aoi, "aoi_id", "")).strip()
        }
        if self._selected_aoi_id not in available_ids:
            self._selected_aoi_id = None
        self._render()
        self._update_run_gating()

    def batch_selection_covers_library(self, recording_ids: Sequence[str]) -> bool:
        """True when every selected recording is covered by an enabled AOI.

        A variant with scope ``ALL`` covers any recording; an ``EXPLICIT``
        variant covers exactly the recordings listed in its ``recording_ids``.
        """
        selected = tuple(str(v).strip() for v in recording_ids if str(v).strip())
        if not selected or not self._aois:
            return False
        for recording_id in selected:
            covered = False
            for aoi in self._aois:
                if not getattr(aoi, "enabled", True):
                    continue
                variants = tuple(getattr(aoi, "variants", ()) or ())
                if not variants:
                    if getattr(aoi, "references", ()):
                        covered = True
                        break
                    continue
                for variant in variants:
                    if not bool(getattr(variant, "active", True)):
                        continue
                    scope_mode = str(getattr(variant, "scope_mode", "") or "ALL").upper()
                    if scope_mode in ("ALL", "ALL_RECORDINGS"):
                        covered = True
                        break
                    variant_rec_ids = {
                        str(v).strip()
                        for v in (getattr(variant, "recording_ids", ()) or ())
                        if str(v).strip()
                    }
                    canonical = str(getattr(variant, "canonical_recording_id", "") or "").strip()
                    if canonical:
                        variant_rec_ids.add(canonical)
                    for ov in getattr(variant, "overrides", ()) or ():
                        if getattr(ov, "active", True):
                            ov_rec = str(getattr(ov, "recording_id", "") or "").strip()
                            if ov_rec:
                                variant_rec_ids.add(ov_rec)
                    if recording_id in variant_rec_ids:
                        covered = True
                        break
                if covered:
                    break
            if not covered:
                return False
        return True

    def _update_run_gating(self) -> None:
        """Gate the batch run on whether the recordings selected in match_btn are covered by enabled AOIs."""
        if not hasattr(self, "match_btn") or not isinstance(self.match_btn, RecordingBatchRunButton):
            return
        if self.match_btn.isBusy():
            return
        selected = self.match_btn.selected_recording_ids()
        if not selected:
            self.match_btn.setRunEnabled(False, "请先选择需要运行 Mapping 的 recording。")
            return
        if self._aois:
            if self.batch_selection_covers_library(selected):
                self.match_btn.setRunEnabled(True)
            else:
                self.match_btn.setRunEnabled(
                    False,
                    "运行条件未满足：所选 recording 尚未被 AOI Library 覆盖。",
                )
        else:
            # No AOI coverage exists anywhere; the left list's preflight is
            # irrelevant to the run scope and must not enable it.
            self.match_btn.setRunEnabled(
                False,
                "当前项目没有已启用的 AOI，请先在 AOI Library 中定义。",
            )

    @property
    def selected_aoi_id(self) -> str | None:
        return self._selected_aoi_id

    def set_selected_aoi(self, aoi_id: str | None, *, emit: bool = False) -> None:
        """Select one card and optionally publish the page-level AOI intent."""
        normalized = str(aoi_id or "").strip() or None
        available = {
            str(getattr(aoi, "aoi_id", "")).strip()
            for aoi in self._aois
            if str(getattr(aoi, "aoi_id", "")).strip()
        }
        self._selected_aoi_id = normalized if normalized in available else None
        self._refresh_card_selection()
        if emit and self._selected_aoi_id:
            self.aoi_selected.emit(self._selected_aoi_id)

    def get_aoi(self, aoi_id: str) -> Any | None:
        target = str(aoi_id or "").strip()
        for aoi in self._aois:
            if str(getattr(aoi, "aoi_id", "")).strip() == target:
                return aoi
        return None

    def set_active_editor_mode(self, mode: str) -> None:
        is_semantic = (mode == "semantic")
        self.add_semantic_btn.setProperty("active", is_semantic)
        self.add_frame_btn.setProperty("active", mode == "frame")
        self.add_photo_btn.setProperty("active", mode == "photo")
        for btn in (self.add_semantic_btn, self.add_frame_btn, self.add_photo_btn):
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def mapping_aoi_ids(
        self,
        recording_id: str | None = None,
    ) -> tuple[str, ...]:
        """Return AOIs whose library scope applies to one recording.

        Recording scope is part of the AOI Library definition.  In
        particular, the source selector in the video header is not consulted
        here; it is only an editor/viewer context used while defining an AOI.
        Legacy visual AOIs without an explicit variant remain eligible when
        they carry a reference, while semantic-only AOIs are not sent to the
        visual continuation matcher.
        """
        target_recording_id = str(
            recording_id or self._current_recording_id or ""
        ).strip()
        selected: list[str] = []
        for aoi in self._aois:
            aoi_id = str(getattr(aoi, "aoi_id", "")).strip()
            if not aoi_id:
                continue
            variants = tuple(getattr(aoi, "variants", ()) or ())
            if not variants:
                if getattr(aoi, "references", ()):
                    selected.append(aoi_id)
                continue
            applies = False
            for variant in variants:
                if not bool(getattr(variant, "active", True)):
                    continue
                scope_mode = str(getattr(variant, "scope_mode", "ALL") or "ALL").upper()
                recording_ids = {
                    str(value).strip()
                    for value in (getattr(variant, "recording_ids", ()) or ())
                    if str(value).strip()
                }
                if not target_recording_id or scope_mode == "ALL" or target_recording_id in recording_ids:
                    applies = True
                    break
            if applies:
                selected.append(aoi_id)
        return tuple(dict.fromkeys(selected))

    def set_current_recording(self, recording_id: str | None) -> None:
        self._current_recording_id = str(recording_id) if recording_id else None
        # A recording switch starts from that recording's own catalog health;
        # the page-level switch path re-applies any cached failure marker.
        self._event_catalog_failed = False
        self._rebuild_event_run_combo()

    def set_resolution(self, resolution: Any | None) -> None:
        self._resolution = resolution
        self._render()

    def set_asset_root(self, root: Any | None) -> None:
        self._asset_root = root
        self._render()

    def _render(self) -> None:
        while self.library_items_layout.count():
            item = self.library_items_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        if not self._aois:
            empty = QLabel("No AOIs in library")
            empty.setObjectName("aoiPage6LibraryEmpty")
            empty.setMinimumHeight(80)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.library_items_layout.addWidget(empty)
        else:
            for aoi in self._aois:
                self.library_items_layout.addWidget(self._aoi_card(aoi))
        self.library_items_layout.addStretch(1)
        self.library_total.setText(f"Total AOIs: {len(self._aois)}")
        self._apply_card_density(force=True)
        self._refresh_card_selection()

    def _refresh_card_selection(self) -> None:
        light_theme = is_analysis_light_widget(self)
        for card in self.findChildren(_Page6AoiLibraryCard, "aoiPage6LibraryCard"):
            selected = card.aoi_id == self._selected_aoi_id
            card.setProperty("selected", selected)
            card.setProperty("selectedAoi", selected)
            border = (
                ANALYSIS_LIGHT_ACCENT
                if selected
                else ANALYSIS_LIGHT_BORDER
                if light_theme
                else "#E5E7EB"
            )
            background = (
                "#EAF1FD"
                if selected and light_theme
                else "#EFF6FF"
                if selected
                else ANALYSIS_LIGHT_CARD
                if light_theme
                else "#FFFFFF"
            )
            card.setStyleSheet(
                "QFrame#aoiPage6LibraryCard { "
                f"background-color: {background}; border: 1px solid {border}; "
                "border-radius: 10px; }"
            )
            card.style().unpolish(card)
            card.style().polish(card)
            card.update()

    def _apply_card_density(self, *, force: bool = False) -> None:
        """Keep the reference layout readable when the right rail gets narrow."""
        compact = self.width() < 330
        if not force and compact == self._last_card_density:
            return
        self._last_card_density = compact
        for card in self.findChildren(QFrame, "aoiPage6LibraryCard"):
            for button in card.findChildren(QPushButton, "aoiPage6CardButton"):
                reference_icon = getattr(button, "_aoi_reference_icon", None)
                if reference_icon is None:
                    continue
                if force or button.property("compactAction") != compact:
                    button.setProperty("compactAction", compact)
                    button.setIcon(QIcon() if compact else reference_icon)
                    target_icon_size = QSize(15, 15) if compact else QSize(18, 18)
                    if button.iconSize() != target_icon_size:
                        button.setIconSize(target_icon_size)
                    button.style().unpolish(button)
                    button.style().polish(button)
                    button.update()

            delete = card.findChild(QToolButton, "aoiPage6CardDeleteButton")
            if delete is not None:
                if force or delete.property("compactCard") != compact:
                    delete.setProperty("compactCard", compact)
                    delete.style().unpolish(delete)
                    delete.style().polish(delete)
                    delete.update()
                # The destructive action stays a compact icon affordance at
                # every inspector width; density changes must not resurrect
                # the old tall text button.
                if delete.size() != QSize(32, 32):
                    delete.setFixedSize(32, 32)
                if delete.iconSize() != QSize(16, 16):
                    delete.setIconSize(QSize(16, 16))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._resize_update_scheduler.request()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._apply_card_density()

    def _resolve_aoi_strategy(self, aoi: Any) -> str:
        variants = tuple(getattr(aoi, "variants", ()) or ())
        for variant in variants:
            if getattr(variant, "semantic_binding", None) is not None:
                return "PRETRAINED_YOLO"
            photo_set = getattr(variant, "photo_reference_set", None)
            if photo_set is not None:
                backend = str(getattr(getattr(photo_set, "backend", None), "value", getattr(photo_set, "backend", ""))).upper()
                if backend == "CUSTOM_YOLO_SEG":
                    return "CUSTOM_YOLO_SEG"
                return "REFERENCE_V3"
        if getattr(aoi, "semantic_label", None):
            return "PRETRAINED_YOLO"
        return "REFERENCE_V3"

    def _aoi_card(self, aoi: Any) -> QFrame:
        aoi_id = str(getattr(aoi, "aoi_id", "")).strip()
        card = _Page6AoiLibraryCard(aoi_id)
        card.setObjectName("aoiPage6LibraryCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        card.setFixedHeight(74)
        layout = QGridLayout(card)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(5)

        color = self._color_for(aoi)
        red, green, blue, _alpha = color.getRgb()
        card.clicked.connect(lambda _aoi_id=aoi_id: self._select_aoi(_aoi_id))

        resolved_strategy = self._resolve_aoi_strategy(aoi)
        is_semantic = (resolved_strategy == "PRETRAINED_YOLO")

        thumbnail = QLabel()
        thumbnail.setObjectName("aoiPage6LibraryThumbnail")
        thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumbnail.setFixedSize(58, 58)
        if is_semantic:
            thumbnail.setStyleSheet(
                "QLabel { "
                f"background-color: rgba({red}, {green}, {blue}, 54); "
                f"border: 1px solid {ANALYSIS_LIGHT_BORDER if is_analysis_light_widget(self) else '#E5E7EB'}; "
                "border-radius: 8px; "
                f"color: {color.name()}; font-weight: 700; font-size: 11px; }}"
            )
            thumbnail.setText("YOLO")
        else:
            thumbnail.setStyleSheet(
                "QLabel { "
                f"background-color: rgba({red}, {green}, {blue}, 54); "
                f"border: 1px solid {ANALYSIS_LIGHT_BORDER if is_analysis_light_widget(self) else '#E5E7EB'}; "
                "border-radius: 8px; "
                f"color: {ANALYSIS_LIGHT_MUTED if is_analysis_light_widget(self) else '#64748B'}; }}"
            )
            thumbnail.setText("无预览")
            preview_path = self._object_preview_path(aoi)
            if preview_path is not None:
                pixmap = QPixmap(str(preview_path))
                if not pixmap.isNull():
                    thumbnail.setText("")
                    scaled = pixmap.scaled(
                        thumbnail.size(),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    left = max(0, (scaled.width() - thumbnail.width()) // 2)
                    top = max(0, (scaled.height() - thumbnail.height()) // 2)
                    thumbnail.setPixmap(scaled.copy(left, top, thumbnail.width(), thumbnail.height()))

        variants = tuple(getattr(aoi, "variants", ()) or ())
        photo_variant = next(
            (variant for variant in variants if getattr(variant, "photo_reference_set", None) is not None),
            None,
        )
        photo_set = getattr(photo_variant, "photo_reference_set", None)
        photo_references = [
            reference for reference in tuple(getattr(aoi, "references", ()) or ())
            if getattr(reference, "photo_asset", None) is not None
        ]
        is_photo_aoi = photo_set is not None or bool(photo_references)

        raw_name = str(getattr(aoi, "name", "Unnamed AOI"))
        name = QLabel(raw_name)
        name.setObjectName("aoiPage6LibraryName")
        name.setWordWrap(False)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        name.setMinimumWidth(0)
        name.setFixedHeight(22)
        name_color = ANALYSIS_LIGHT_TEXT if is_analysis_light_widget(self) else "#111111"
        name.setStyleSheet(f"color: {name_color}; font-weight: 750; font-size: 13px;")
        name.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        card.setToolTip(raw_name)
        name.setToolTip(raw_name)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(5)
        edit = QPushButton("编辑" if is_semantic else ("选择" if is_photo_aoi else "编辑"))
        edit.setObjectName("aoiPage6CardButton")
        edit.setIcon(_aoi_line_icon("edit", QColor("#64748B")))
        edit.setIconSize(QSize(15, 15))
        edit._aoi_reference_icon = edit.icon()
        edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        edit.setFixedHeight(28)
        if is_semantic:
            edit.setToolTip("编辑 YOLO 语义 AOI 定义")
            edit.clicked.connect(lambda _checked=False, item=aoi: self.edit_semantic_aoi_requested.emit(item))
        else:
            edit.setToolTip(
                "选择 Photo AOI；Photo references/masks 不能通过 Frame editor 编辑"
                if is_photo_aoi else "编辑 AOI"
            )
            edit.clicked.connect(
                lambda _checked=False, aid=aoi_id: self._select_aoi(aid)
            )
        apply = QPushButton("范围编辑" if is_photo_aoi else "编辑映射")
        apply.setObjectName("aoiPage6CardButton")
        apply.setProperty("secondaryAction", True)
        apply.setIcon(_aoi_line_icon("apply", QColor("#2563EB")))
        apply.setIconSize(QSize(15, 15))
        apply._aoi_reference_icon = apply.icon()
        apply.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        apply.setFixedHeight(28)
        apply.setToolTip(
            "可在同一 Photo source 内调整 recording scope；Photo references 会保留并钉定到原来的源，更改源需使用专用流程"
            if is_photo_aoi else "编辑这个 AOI 的 mapping 数据源和 recording scope"
        )
        apply.clicked.connect(lambda _checked=False, item=aoi: self._apply_scope(item))
        actions.addWidget(edit)
        actions.addWidget(apply)

        delete = QToolButton()
        delete.setObjectName("aoiPage6CardDeleteButton")
        delete.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        delete_icon = QIcon()
        delete_icon.addPixmap(
            _aoi_line_icon("delete", QColor("#64748B"), 24).pixmap(QSize(24, 24)),
            QIcon.Mode.Normal,
        )
        delete_icon.addPixmap(
            _aoi_line_icon("delete", QColor("#DC2626"), 24).pixmap(QSize(24, 24)),
            QIcon.Mode.Active,
        )
        delete.setIcon(delete_icon)
        delete.setIconSize(QSize(16, 16))
        delete.setText("")
        delete.setFixedSize(32, 32)
        delete.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        delete.setAccessibleName("删除 AOI")
        delete.setToolTip("删除 AOI")
        delete.clicked.connect(
            lambda _checked=False, aid=str(getattr(aoi, "aoi_id", "")): self.delete_aoi_requested.emit(aid)
        )

        layout.addWidget(thumbnail, 0, 0, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(name, 0, 1, 1, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(actions, 1, 1, 1, 1)
        layout.addWidget(delete, 0, 2, 2, 1, Qt.AlignmentFlag.AlignCenter)
        layout.setColumnStretch(0, 0)
        layout.setColumnStretch(1, 1)
        layout.setColumnStretch(2, 0)
        layout.setRowStretch(0, 0)
        layout.setRowStretch(1, 0)
        return card

    @staticmethod
    def _color_for(aoi: Any) -> QColor:
        color = QColor(str(getattr(aoi, "color_hex", "#8B5CF6")))
        return color if color.isValid() else QColor("#8B5CF6")

    def _object_preview_path(self, aoi: Any) -> Path | None:
        """Resolve the cropped SAM2 object asset saved with an AOI reference."""
        if self._asset_root is None:
            return None
        root = Path(str(self._asset_root)).expanduser().resolve()
        references = tuple(getattr(aoi, "references", ()) or ())
        for reference in references:
            metadata = dict(getattr(reference, "metadata", {}) or {})
            relative = metadata.get("object_image_rel_path")
            # Older references may not carry the derived object asset.  The
            # source frame is still a useful, truthful fallback preview.
            relative = relative or metadata.get("source_image_rel_path")
            relative = relative or getattr(reference, "image_rel_path", "")
            if not relative:
                continue
            candidate = Path(str(relative))
            for base in (root, root / "derived" / "aoi_library"):
                try:
                    resolved = (base / candidate).resolve()
                    resolved.relative_to(base.resolve())
                except (OSError, ValueError):
                    continue
                if resolved.is_file():
                    return resolved
        return None

    def _apply_scope(self, aoi: Any) -> None:
        aoi_id = str(getattr(aoi, "aoi_id", ""))
        self._select_aoi(aoi_id)
        variants = tuple(getattr(aoi, "variants", ()) or ())
        variant_id = str(getattr(variants[0], "variant_id", "")) if variants else ""
        if variant_id:
            self.edit_scope_requested.emit(aoi_id, variant_id)

    def _select_aoi(self, aoi_id: str) -> None:
        self.set_selected_aoi(aoi_id, emit=True)


class MappingAvailabilityState(StrEnum):
    """Lifecycle of the persisted mapping registry used by Review gates."""

    LOADING = "LOADING"
    READY = "READY"
    NO_MAPPING = "NO_MAPPING"
    ERROR = "ERROR"


FRAME_AOI_NOT_DEFINED_FOR_SOURCE = "FRAME_AOI_NOT_DEFINED_FOR_SOURCE"


def frame_aoi_skip_notice(rows: Any) -> str:
    """Notice for frame AOIs that a mapping run skipped on the selected source."""
    names: list[str] = []
    for row in tuple(rows or ()):
        getter = getattr(row, "get", None)
        if getter is None or str(getter("reason") or "") != FRAME_AOI_NOT_DEFINED_FOR_SOURCE:
            continue
        name = str(getter("aoi_name") or getter("name") or getter("aoi_id") or "").strip()
        if name:
            names.append(name)
    if not names:
        return ""
    return (
        "以下帧 AOI 只在其他数据源上定义，本次映射已跳过："
        f"{'、'.join(names)}（请在当前视频上重新定义）"
    )


class AOIPage(QWidget):
    """Reference-object matching and frame-editor presentation workspace."""

    RECORDING_BROWSER_EVENT_STYLE = True

    save_requested = Signal(object)  # AOIConfigView
    vision_save_requested = Signal(object)  # VisionConfigView
    reference_upload_requested = Signal()
    matching_requested = Signal()
    event_source_selected = Signal(str, str, str)  # recording_id, source_kind, event_run_id
    review_requested = Signal()
    new_aoi_requested = Signal()
    semantic_save_requested = Signal(object)
    new_frame_aoi_requested = Signal()
    new_photo_aoi_requested = Signal()
    new_semantic_aoi_requested = Signal()
    edit_semantic_aoi_requested = Signal(object)
    cancel_new_frame_aoi_requested = Signal()
    recording_selected = Signal(str)
    analysis_source_changed = Signal(str, str)
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    playback_rate_changed = Signal(float)
    sam_point_requested = Signal(float, float)
    undo_point_requested = Signal()
    clear_points_requested = Signal()
    save_aoi_requested = Signal(object)
    tracking_anchor_requested = Signal(str, int, str)
    define_tracking_anchor_requested = Signal(str, str)
    sam_cancel_requested = Signal()
    mode_changed = Signal(str)
    aoi_selected = Signal(str)
    edit_group_requested = Signal(str, str)
    edit_scope_requested = Signal(str, str)
    create_override_requested = Signal(str)
    delete_override_requested = Signal(str)
    create_group_requested = Signal(str)
    delete_aoi_requested = Signal(str)
    track_full_video_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiVisualPage")
        self._playback_shadow_controller = PlaybackShadowController(self)
        self.setAutoFillBackground(False)
        register_analysis_light_page(self)
        self._last_page6_viewport_metrics: tuple[int, ...] | None = None
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._update_page6_viewport_metrics,
        )
        self._recording_choices: tuple[Any, ...] = ()
        self._current_playback_state = PlaybackState.EMPTY
        self._sam_editing = False
        self._new_frame_aoi_active = False
        self._escape_filter_installed = False
        self._sam_progress_active = False
        # Real SAM2 runtime readiness, driven only by controller progress
        # events.  The page never pretends the model is loaded.
        self._sam_runtime_ready = False
        self._editor_state_name = AoiEditorState.IDLE.value
        self._candidate: AoiCandidateView | None = None
        self._tracking_anchor_target: str | None = None
        self._page6_current_recording_id: str | None = None
        # recording_id -> operator-facing batch label, used when rendering run
        # results so the card shows the recording the run actually targeted.
        self._recording_label_by_id: dict[str, str] = {}
        self._event_run_id: str | None = None
        self._event_run_by_recording: dict[str, str | None] = {}
        # Per-recording event-run catalogs.  The library widget renders from a
        # single slot; this registry is what makes switching A → B → A restore
        # each recording's own options instead of whatever arrived last.
        # ``_event_run_catalog_state_by_recording`` records "loaded"/"failed"
        # so an empty catalog stays distinguishable from a failed read.
        self._event_run_options_by_recording: dict[str, tuple[Any, ...]] = {}
        self._event_run_catalog_state_by_recording: dict[str, str] = {}
        # Authority marker for the swim-lane event stream.  A
        # ``(recording_id, event_run_id)`` pair means review-loaded events
        # for that explicit run own the lanes; ``None`` means the current
        # data source is source-level (external sync) and the immutable
        # overlay rows own them.
        self._expected_events_context: tuple[str, str] | None = None
        self._mapping_runs_by_recording: dict[str, tuple[str, ...]] = {}
        # Mapping provenance is read asynchronously after the recording list.
        # A bare page (and legacy integrations) starts in the conservative
        # NO_MAPPING state; the application bootstrap marks the real page
        # LOADING before it starts the registry read.  This prevents a user
        # click during that gap from being reported as a missing mapping.
        self._mapping_availability_state = MappingAvailabilityState.NO_MAPPING
        self._mapping_review_tab_pending = False
        self._analysis_sources_by_recording: dict[str, tuple[Any, ...]] = {}
        self._selected_source_by_recording: dict[str, str] = {}
        self._page6_source_combo_updating = False
        self._project_id: str | None = None
        self._project_name: str | None = None
        self._external_videos_by_recording: dict[str, bool] = {}
        self._deferred_projection_enabled = False
        self._pending_deferred_events_dirty = False
        self._page6_source: SceneVideoDescriptorView | None = None
        self._page6_events: tuple[Any, ...] = ()
        self._page6_gaze_samples: list[Any] = []
        # Keep a sorted, timestamp-only index for the hot playback overlay
        # path.  The page can receive thousands of samples; scanning the
        # complete list for every decoded frame made the shared player less
        # responsive when the user pressed pause.
        self._page6_gaze_index_timestamps: tuple[float, ...] = ()
        self._page6_gaze_index_samples: tuple[Any, ...] = ()
        # action-video frame -> gaze sample, rebuilt with the index above.
        self._page6_gaze_by_action_frame: dict[int, Any] = {}
        # (events tuple, its length, lookup); see _page6_active_event_lookup.
        self._page6_active_event_cache: tuple[Any, int, ActiveEventLookup] | None = None
        self._raw_page6_events: tuple[Any, ...] = ()
        self._raw_page6_gaze_samples: list[Any] = []
        self._analysis_overlay_source_id = "original_scene"
        # Source catalog and immutable overlay rows are loaded by separate
        # workers.  Keep rows that arrive before the source-specific video
        # descriptor so ``set_source`` cannot reset a valid external overlay
        # while switching away from the previous recording/source.
        self._pending_analysis_source_overlay: tuple[
            str, tuple[Any, ...] | None, tuple[Any, ...] | None
        ] | None = None
        # Last sync: overlay that was APPLIED to the page (source id, recording
        # id, gaze, events).  A descriptor reload for the same source does not
        # re-deliver rows, so set_source restores them from here.
        self._applied_analysis_source_overlay: tuple[
            str, str | None, tuple[Any, ...], tuple[Any, ...]
        ] | None = None
        self._mapping_running = False
        self._page6_duration_us = 85_000_000
        self._page6_frame_timeline: VideoFrameTimeline | None = None
        self._page6_viewport_update_pending = False
        self._build_ui()

    def _build_ui(self) -> None:
        """Build the Penpot Page6 surface around the existing AOI contracts."""
        self._build_legacy_ui()

        legacy_root = self._legacy_root_layout
        # Match the Golden page's page-root shadow reserve below its scroll
        # viewport so both workspaces derive identical vertical metrics.
        legacy_root.setContentsMargins(0, 0, 0, PAGE5_MARGIN_PAGE)
        legacy_root.removeWidget(self._legacy_header)
        legacy_root.removeWidget(self._legacy_body)
        self._legacy_controls = QWidget(self)
        self._legacy_controls.setObjectName("aoiLegacyControls")
        self._legacy_controls.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._legacy_controls.setGeometry(-20000, -20000, 1800, 2400)
        legacy_layout = QVBoxLayout(self._legacy_controls)
        legacy_layout.setContentsMargins(0, 0, 0, 0)
        legacy_layout.setSpacing(0)
        for widget in (self._legacy_header, self._legacy_body):
            widget.setParent(self._legacy_controls)
            legacy_layout.addWidget(widget)
        # Keep the old widgets measurable and addressable for controller and
        # page-contract tests, but never let them paint over the Page6 shell.
        self._legacy_controls.show()

        self._legacy_library = self.library
        self.library = _Page6AoiLibrarySurface()
        self.library.match_btn.selectionChanged.connect(
            lambda _ids: self._update_run_gating()
        )
        self.library.new_frame_aoi_requested.connect(self._request_new_frame_aoi)
        self.library.new_photo_aoi_requested.connect(self._request_new_photo_aoi)
        # The visible Page6 action starts the fixation-object attribution job.
        # It must not navigate to the legacy mapping-review workspace.
        self.library.matching_requested.connect(self._request_fixation_attribution)
        self.library.event_source_changed.connect(self._on_event_source_changed)
        self.library.aoi_selected.connect(self._on_page6_aoi_selected)
        self.library.aoi_selected.connect(self.aoi_selected.emit)
        self.library.aoi_selected.connect(self._select_tracking_anchor_aoi)
        self.library.edit_group_requested.connect(self.edit_group_requested.emit)
        self.library.edit_scope_requested.connect(self.edit_scope_requested.emit)
        self.library.create_override_requested.connect(self.create_override_requested.emit)
        self.library.create_group_requested.connect(self.create_group_requested.emit)
        self.library.delete_override_requested.connect(self.delete_override_requested.emit)
        self.library.delete_aoi_requested.connect(self.delete_aoi_requested.emit)
        self.library_total = self.library.library_total
        self.library_items_layout = self.library.library_items_layout
        self.new_aoi_btn = self.library.new_aoi_btn
        self.add_frame_aoi_btn = self.library.add_frame_btn
        self.add_semantic_aoi_btn = self.library.add_semantic_btn
        self.match_btn = self.library.match_btn
        self.run_btn = self.library.match_btn
        self.library.new_semantic_aoi_requested.connect(self._request_new_semantic_aoi)
        self.library.edit_semantic_aoi_requested.connect(self._edit_semantic_aoi)

        self._build_page6_surface()
        legacy_root.addWidget(self.page6_scroll, 1)

    def _build_legacy_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget()
        header.setObjectName("aoiPageHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(28, 22, 28, 12)
        header_layout.setSpacing(6)
        self.title_lbl = QLabel("AOI & visual recognition")
        self.title_lbl.setObjectName("aoiPageTitle")
        subtitle = QLabel("Create AOIs from reference objects or directly on a scene frame.")
        subtitle.setObjectName("aoiPageSubtitle")
        header_layout.addWidget(self.title_lbl)
        header_layout.addWidget(subtitle)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.reference_mode_btn = QPushButton("◉  Reference-object matching")
        self.reference_mode_btn.setObjectName("aoiModeReference")
        self.reference_mode_btn.setCheckable(True)
        self.reference_mode_btn.setChecked(True)
        self.reference_mode_btn.setAccessibleName("Reference-object matching mode")
        self.frame_mode_btn = QPushButton("▣  Frame editor")
        self.frame_mode_btn.setObjectName("aoiModeFrame")
        self.frame_mode_btn.setCheckable(True)
        self.frame_mode_btn.setAccessibleName("Frame editor mode")
        # Keep the two page modes mutually exclusive even when a navigation
        # or restore handler changes a button state programmatically.  The
        # explicit state sync in ``_set_mode`` still controls the workspace
        # visibility, while the group enforces the button invariant itself.
        self._mode_button_group = QButtonGroup(self)
        self._mode_button_group.setExclusive(True)
        self._mode_button_group.addButton(self.reference_mode_btn)
        self._mode_button_group.addButton(self.frame_mode_btn)
        self.reference_mode_btn.clicked.connect(lambda: self._set_mode("reference"))
        self.frame_mode_btn.clicked.connect(lambda: self._set_mode("frame"))
        controls.addWidget(self.reference_mode_btn)
        controls.addWidget(self.frame_mode_btn)
        self.track_full_video_btn = QPushButton("Map full video")
        self.track_full_video_btn.setObjectName("aoiTrackFullVideoButton")
        self.track_full_video_btn.setToolTip("Open Run monitor to configure and start AOI mapping.")
        self.track_full_video_btn.clicked.connect(self.track_full_video_requested.emit)
        controls.addWidget(self.track_full_video_btn)
        controls.addStretch()
        self.recording_combo = QComboBox()
        self.recording_combo.setObjectName("aoiRecordingSelector")
        self.recording_combo.setMinimumWidth(280)
        self.recording_combo.setMaxVisibleItems(10)
        self.recording_combo.addItem("●  Recording: no recording selected", None)
        self.recording_combo.setEnabled(False)
        self.recording_combo.setAccessibleName("Selected recording")
        self.recording_combo.currentIndexChanged.connect(self._recording_changed)
        self.recording_combo.view().setMinimumWidth(320)
        controls.addWidget(self.recording_combo)
        header_layout.addLayout(controls)
        root.addWidget(header)

        body = QWidget()
        body.setObjectName("aoiPageBody")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(28, 0, 28, 24)
        body_layout.setSpacing(16)

        self.main_scroll = QScrollArea()
        self.main_scroll.setObjectName("aoiMainScroll")
        self.main_scroll.setWidgetResizable(True)
        self.main_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.main_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        main_content = QWidget()
        main_content.setObjectName("aoiMainContent")
        main_layout = QVBoxLayout(main_content)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(16)
        self.tracking_anchor_setup_bar = self._build_tracking_anchor_bar()
        # Tracking initialization is derived automatically when the user
        # enters the tracking workspace.  Keep the legacy controls alive for
        # compatibility with old controller calls, but do not expose them in
        # the normal AOI definition flow.
        self.tracking_anchor_setup_bar.hide()
        main_layout.addWidget(self.tracking_anchor_setup_bar)
        self.reference_workspace = QWidget()
        reference_layout = QVBoxLayout(self.reference_workspace)
        reference_layout.setContentsMargins(0, 0, 0, 0)
        reference_layout.setSpacing(16)
        self.reference_card = self._build_reference_card()
        reference_layout.addWidget(self.reference_card)
        reference_layout.addWidget(self._build_matching_card())
        reference_layout.addWidget(self._build_run_matching_card())
        reference_layout.addWidget(self._build_reference_help())
        main_layout.addWidget(self.reference_workspace)
        self.frame_editor_card = self._build_frame_editor_card()
        main_layout.addWidget(self.frame_editor_card)
        self.frame_editor_card.hide()
        main_layout.addStretch()
        self.main_scroll.setWidget(main_content)
        body_layout.addWidget(self.main_scroll, 1)

        self.library = AoiLibraryWidget()
        self.library.new_aoi_requested.connect(self.new_aoi_requested.emit)
        self.library.aoi_selected.connect(self.aoi_selected.emit)
        self.library.aoi_selected.connect(self._select_tracking_anchor_aoi)
        self.library.edit_group_requested.connect(self.edit_group_requested.emit)
        self.library.edit_scope_requested.connect(self.edit_scope_requested.emit)
        self.library.create_override_requested.connect(self.create_override_requested.emit)
        self.library.create_group_requested.connect(self.create_group_requested.emit)
        self.library.delete_override_requested.connect(self.delete_override_requested.emit)
        self.library.delete_aoi_requested.connect(self.delete_aoi_requested.emit)
        # Keep the established page-level handles for existing shell wiring.
        self.library_total = self.library.library_total
        self.library_items_layout = self.library.library_items_layout
        self.new_aoi_btn = self.library.new_aoi_btn
        body_layout.addWidget(self.library)
        self._legacy_root_layout = root
        self._legacy_header = header
        self._legacy_body = body
        root.addWidget(body, 1)

    def _build_page6_surface(self) -> None:
        """Build the visible Page6 AOI-definition workspace."""
        self.page6_scroll = QScrollArea(self)
        self.page6_scroll.setObjectName("aoiPage6Scroll")
        self.page6_scroll.setWidgetResizable(True)
        self.page6_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page6_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.page6_scroll.viewport().setObjectName("aoiPage6Viewport")
        self.page6_scroll.viewport().setAutoFillBackground(False)

        content = AnalysisLightGridContent()
        content.setObjectName("aoiPage6Content")
        content.setAutoFillBackground(False)
        register_analysis_light_grid_host(self, content, self.page6_scroll)
        content_layout = QVBoxLayout(content)
        # The shared Analysis navigation owns the left gutter. Keep the same
        # 12 px top inset and 24 px shadow band as the Golden workspace.
        content_layout.setContentsMargins(0, PAGE5_MARGIN_PAGE, 12, 0)
        content_layout.setSpacing(0)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.page6_content_layout = content_layout

        body = QWidget()
        body.setObjectName("aoiPage6Workspace")
        body.setMinimumWidth(
            PAGE5_RECORDINGS_WIDTH
            + PAGE5_SPACING
            + PAGE5_CENTER_MIN_WIDTH
            + PAGE5_SPACING
            + PAGE5_INSPECTOR_WIDTH
        )
        body.setMaximumWidth(16777215)
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._page6_workspace = body
        body_layout = QGridLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setHorizontalSpacing(PAGE5_SPACING)
        body_layout.setVerticalSpacing(PAGE5_TIMELINE_GAP)
        self.page6_body_grid = body_layout
        self.page6_main_row = body_layout

        # Golden three-column grid: recording browser and centre video form
        # the top row, the timeline crosses both columns, and the AOI
        # inspector spans the complete right edge.
        recordings_panel = self._build_page6_recordings_panel()

        # Centre column: compact Page6 title/tabs followed by the video card.
        main_column = QWidget()
        main_column.setObjectName("aoiPage6MainWorkspace")
        main_column.setMinimumWidth(PAGE5_CENTER_MIN_WIDTH)
        main_column.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.page6_main_column = main_column
        main_column_layout = QVBoxLayout(main_column)
        main_column_layout.setContentsMargins(0, 0, 0, 0)
        main_column_layout.setSpacing(PAGE5_HEADER_GAP)
        self.page6_main_column_layout = main_column_layout

        header = QWidget()
        header.setObjectName("aoiPage6Header")
        header.setFixedHeight(PAGE5_HEIGHT_HEADER)
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(10)
        title = QLabel("AOI Mapping")
        title.setObjectName("aoiPage6Title")
        # Golden title sits at y+4 inside the 32 px header (label y=80 h=28).
        title.setContentsMargins(0, 4, 0, 0)
        title.setFixedHeight(PAGE5_HEIGHT_HEADER)
        title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        header_layout.addWidget(title)
        header_layout.setAlignment(title, Qt.AlignmentFlag.AlignVCenter)
        self.page6_mapping_gate_label = QLabel("请先运行 mapping")
        self.page6_mapping_gate_label.setObjectName("aoiPage6MappingGateLabel")
        self.page6_mapping_gate_label.setAccessibleName("Mapping 审核提示")
        self.page6_mapping_gate_label.setToolTip("当前记录列表没有已完成 mapping 的 recording")
        self.page6_mapping_gate_label.setProperty("stateKind", "warning")
        self.page6_mapping_gate_label.hide()
        header_layout.addWidget(self.page6_mapping_gate_label)
        header_layout.addStretch(1)

        # 30 px pill keeps the header at the golden 32 px, so the video card
        # gets the golden 528 px height and 424 px canvas.
        self.page6_mode_toggle = AoiSegmentedPillToggle(
            self,
            height=30,
        )
        header.setFixedHeight(
            max(PAGE5_HEIGHT_HEADER, self.page6_mode_toggle.height())
        )
        self.page6_aoi_tab_btn = self.page6_mode_toggle.aoi_btn
        self.page6_aoi_tab_btn.clicked.connect(lambda: self._set_page6_tab("define"))
        self.page6_mapping_tab_btn = self.page6_mode_toggle.mapping_btn
        self.page6_mapping_tab_btn.clicked.connect(lambda: self._set_page6_tab("review"))
        self._page6_tab_group = self.page6_mode_toggle.button_group
        self.page6_mode_toggle.tab_transition_requested.connect(
            self._on_page6_tab_transition_requested
        )
        header_layout.addWidget(self.page6_mode_toggle)
        header_layout.setAlignment(self.page6_mode_toggle, Qt.AlignmentFlag.AlignVCenter)
        main_column_layout.addWidget(header)
        self.page6_header = header

        main_column_layout.addWidget(self._build_page6_video_column(), 1)

        inspector_scroll = QScrollArea()
        inspector_scroll.setObjectName("aoiPage6InspectorScroll")
        inspector_scroll.setWidgetResizable(True)
        inspector_scroll.setFrameShape(QFrame.Shape.NoFrame)
        inspector_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        inspector_scroll.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Expanding,
        )
        inspector_scroll.setFixedWidth(PAGE5_INSPECTOR_WIDTH)
        inspector_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        inspector_scroll.viewport().setAutoFillBackground(False)
        inspector_scroll.setWidget(self.library)
        self.page6_inspector_scroll = inspector_scroll

        body_layout.addWidget(recordings_panel, 0, 0)
        body_layout.addWidget(main_column, 0, 1)
        body_layout.addWidget(self.page6_timeline_card, 1, 0, 1, 2)
        body_layout.addWidget(inspector_scroll, 0, 2, 2, 1)
        body_layout.setColumnStretch(0, 0)
        body_layout.setColumnStretch(1, 1)
        body_layout.setColumnStretch(2, 0)
        body_layout.setRowStretch(0, 1)
        body_layout.setRowStretch(1, 0)

        content_layout.addWidget(body, 0)
        self.page6_scroll.setWidget(content)
        self._sync_page6_event_combo_options()

    def _build_page6_recordings_panel(self) -> QWidget:
        self.recording_browser = RecordingListPanel(
            self,
            show_analysis_source_selector=False,
            panel_mode="aoi",
            enable_shadow=False,
            golden_geometry=True,
            event_style=self.RECORDING_BROWSER_EVENT_STYLE,
        )
        self.recording_browser.setObjectName("aoiPage6RecordingsCard")
        _install_aoi_surface_shadow(self.recording_browser)
        self.recording_browser.recording_selected.connect(
            self._on_page6_browser_recording_selected
        )
        self.recording_browser.analysis_source_changed.connect(
            self.analysis_source_changed.emit
        )
        self.page6_recordings_card = self.recording_browser
        self.page6_recording_list = self.recording_browser.list_widget
        self.page6_recording_search = self.recording_browser.search
        self.page6_recording_page_lbl = self.recording_browser.page_label
        return self.recording_browser

    def _build_page6_video_column(self) -> QWidget:
        column = QWidget()
        column.setObjectName("aoiPage6CenterColumn")
        # Event-page behaviour: the center column spans the available width
        # (previously locked to 562 px) so the video canvas stretches with
        # the window instead of staying a fixed 534 px viewport.
        column.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.page6_center_column = column
        layout = QVBoxLayout(column)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.page6_video_column_layout = layout

        # Gaze overlay toggles and the data-source combo used to live in a
        # dedicated ``aoiPage6TopControlBar`` card. The Golden-aligned toolbar
        # keeps both controls beside the video source without adding a row.
        self.page6_show_gaze_btn = QToolButton()
        self.page6_show_gaze_btn.setObjectName("eventPage5OverlayToggle")
        self.page6_show_gaze_btn.setText("显示注视")
        self.page6_show_gaze_btn.setCheckable(True)
        self.page6_show_gaze_btn.setChecked(True)
        self.page6_show_gaze_btn.toggled.connect(self._on_page6_overlay_toggled)

        self.page6_show_gaze_trail_btn = QToolButton()
        self.page6_show_gaze_trail_btn.setObjectName("eventPage5OverlayToggle")
        self.page6_show_gaze_trail_btn.setText("注视拖尾")
        self.page6_show_gaze_trail_btn.setCheckable(True)
        self.page6_show_gaze_trail_btn.setChecked(False)
        self.page6_show_gaze_trail_btn.toggled.connect(self._on_page6_overlay_toggled)

        # Data-source combo.  The merged "video source + event source" items
        # stay a Page6 feature; only the visual follows the Event-page header
        # trigger (eventPage5EventCombo geometry).
        self.page6_source_combo = _Page6SourceComboBox()
        self.page6_source_combo.setObjectName("aoiPage6SourceCombo")
        self.page6_source_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.page6_source_combo.setToolTip(
            "用于查看和定义 AOI 的视频坐标空间；运行 Mapping 时以 AOI Library 中保存的 source 为准。"
        )
        self.page6_source_combo.currentIndexChanged.connect(
            self._on_page6_source_combo_changed
        )
        self._sync_page6_source_options()

        # Compatibility handles (kept hidden; consumed by the Review route and
        # by this page's event-source sync helpers).
        self.page6_overlay_row = None  # assigned once the video card is built
        self.page6_event_combo = AoiRunComboBox(self)
        self.page6_event_combo.setObjectName("aoiPage6EventCombo")
        self.page6_event_combo.setMaxVisibleItems(8)
        self.page6_event_combo.setToolTip(
            "当前事件来源由事件检测页选择；recording 请在左侧记录列表中切换。"
        )
        self.page6_event_combo.setEnabled(False)
        self.page6_event_combo.hide()

        self.page6_gaze_status = QLabel("Gaze Event: —", self)
        self.page6_gaze_status.setObjectName("aoiPage6MutedLabel")
        self.page6_gaze_status.hide()

        self.page6_recording_combo = QComboBox(self)
        self.page6_recording_combo.setObjectName("aoiPage6RecordingCombo")
        self.page6_recording_combo.currentIndexChanged.connect(self._on_page6_recording_combo_changed)
        self.page6_recording_combo.hide()

        # Video card follows Golden's 40 px toolbar and playback row. Repoint
        # and Save AOI stay in the scrollable inspector so the canvas keeps the
        # same 104 px card overhead as Page5.
        video_card = QFrame()
        video_card.setObjectName("aoiPage6VideoCard")
        video_card.setFixedHeight(536)
        _install_aoi_surface_shadow(video_card)
        video_layout = QVBoxLayout(video_card)
        video_layout.setContentsMargins(8, 8, 8, 6)
        video_layout.setSpacing(4)

        toolbar = QWidget()
        toolbar.setObjectName("eventPage5VideoToolbar")
        toolbar.setFixedHeight(PAGE5_HEIGHT_TOOLBAR)
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(0, 0, 0, 0)
        toolbar_layout.setSpacing(8)
        source_header_widget = QWidget(toolbar)
        source_header = QHBoxLayout(source_header_widget)
        source_header.setContentsMargins(0, 0, 0, 0)
        source_header.setSpacing(8)
        source_label = QLabel("数据源：", objectName="aoiPage6MutedLabel")
        source_label.setFixedHeight(28)
        source_header.addWidget(source_label)
        source_header.addWidget(self.page6_source_combo, 1)
        self.page6_gaze_status.setFixedWidth(96)
        self.page6_gaze_status.setFixedHeight(28)
        self.page6_gaze_status.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.page6_gaze_status.show()
        source_header.addWidget(self.page6_gaze_status)
        toolbar_layout.addWidget(source_header_widget, 1)

        # Keep live video metadata compact, then mirror Golden's divider and
        # both overlay toggles on this same toolbar row.
        toolbar_divider = QFrame()
        toolbar_divider.setObjectName("eventPage5ControlDivider")
        toolbar_divider.setFrameShape(QFrame.Shape.VLine)
        toolbar_divider.setFixedHeight(22)
        toolbar_layout.addWidget(toolbar_divider)
        self.page6_overlay_row = self.library.editor_overlay_row
        for button in (self.page6_show_gaze_btn, self.page6_show_gaze_trail_btn):
            button.setFixedHeight(30)
            toolbar_layout.addWidget(button)

        self.page6_video_state_lbl = QLabel("未加载视频")
        self.page6_video_state_lbl.setObjectName("aoiPage6VideoStatus")
        self.page6_video_state_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.page6_video_state_lbl.setMaximumWidth(72)
        self.page6_video_state_lbl.setToolTip(self.page6_video_state_lbl.text())
        toolbar_layout.addStretch(1)
        toolbar_layout.addWidget(self.page6_video_state_lbl)
        self.page6_aspect_badge = QLabel("—")
        self.page6_aspect_badge.setObjectName("aoiPage6AspectBadge")
        self.page6_aspect_badge.setFixedHeight(18)
        # Epoch's compact toolbar omits aspect-ratio metadata. Keep the
        # compatibility label available to code, but do not show a dangling
        # placeholder dash beside the video status.
        self.page6_aspect_badge.hide()
        toolbar_layout.addWidget(self.page6_aspect_badge)
        video_layout.addWidget(toolbar)

        # Viewport Canvas (Event-page geometry: width follows the card,
        # height fixed at 310 px)
        self.page6_frame_canvas = _Page6FrameCanvas()
        self.page6_frame_canvas.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.page6_frame_canvas.setFixedHeight(310)
        self.page6_frame_canvas.point_clicked.connect(self.sam_point_requested.emit)
        video_layout.addWidget(self.page6_frame_canvas)

        # One 40 px playback row combines the seek/time display with all
        # transport controls, matching the Golden card's fixed-height band.
        progress_row = QWidget()
        progress_row.setObjectName("aoiPage6TransportRow")
        progress_row.setFixedHeight(PAGE5_HEIGHT_CONTROL_BAR)
        seek_row = QGridLayout(progress_row)
        seek_row.setContentsMargins(0, 0, 0, 0)
        seek_row.setHorizontalSpacing(8)
        seek_row.setVerticalSpacing(0)

        self.page6_current_time_lbl = QLabel("00:00:00.000")
        self.page6_current_time_lbl.setObjectName("aoiPage6TimeLabel")
        self.page6_current_time_lbl.setFixedWidth(92)
        self.page6_current_time_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        seek_row.addWidget(self.page6_current_time_lbl, 0, 0)

        self.page6_seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.page6_seek_slider.setObjectName("aoiPage6SeekSlider")
        self.page6_seek_slider.setRange(0, 0)
        self.page6_seek_slider.setValue(0)
        # Keep the seek track flexible across the full center width, matching
        # Epoch while retaining the AOI-specific transport actions.
        self.page6_seek_slider.sliderMoved.connect(self._on_page6_seek_moved)
        self.page6_seek_slider.sliderReleased.connect(self._emit_page6_seek)
        seek_row.addWidget(self.page6_seek_slider, 0, 1)

        self.page6_duration_lbl = QLabel("00:00:00.000")
        self.page6_duration_lbl.setObjectName("aoiPage6EndTime")
        self.page6_duration_lbl.setFixedWidth(92)
        self.page6_duration_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        seek_row.addWidget(self.page6_duration_lbl, 0, 2)
        transport_divider = QFrame(progress_row)
        transport_divider.setObjectName("eventPage5ControlDivider")
        transport_divider.setFrameShape(QFrame.Shape.VLine)
        transport_divider.setFixedHeight(24)
        seek_row.addWidget(transport_divider, 0, 3)
        transport_controls = QWidget(progress_row)
        transport_controls.setObjectName("aoiPage6TransportControls")
        action_row = QHBoxLayout(transport_controls)
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(6)
        seek_row.addWidget(transport_controls, 0, 4)
        seek_row.setColumnStretch(1, 1)
        seek_row.setRowStretch(0, 1)
        self.page6_transport_row = progress_row
        self.page6_transport_controls = transport_controls
        self.page6_transport_divider = transport_divider
        self._page6_timecodes_stacked = False

        # Transport order: start, previous frame, play/pause, next frame, end.
        jump_start = QToolButton()
        jump_start.setObjectName("aoiPage6PlaybackTool")
        set_playback_icon(jump_start, "first_frame")
        jump_start.setToolTip("跳到开头")
        jump_start.setAccessibleName("跳到开头")
        jump_start.setFixedSize(32, 30)
        jump_start.setEnabled(False)
        jump_start.clicked.connect(lambda: self.seek_frame_requested.emit(0))
        action_row.addWidget(jump_start)
        self.page6_jump_start_btn = jump_start
        step_back = QToolButton()
        step_back.setObjectName("aoiPage6PlaybackTool")
        set_playback_icon(step_back, "previous_frame")
        step_back.setToolTip("上一帧")
        step_back.setAccessibleName("上一帧")
        step_back.setFixedSize(32, 30)
        step_back.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        step_back.setEnabled(False)
        step_back.clicked.connect(lambda: self.step_frames_requested.emit(-1))
        action_row.addWidget(step_back)
        self.page6_step_back_btn = step_back

        play_btn = QToolButton()
        play_btn.setObjectName("aoiPage6PlayButton")
        set_playback_icon(play_btn, "play", primary=True)
        play_btn.setToolTip("播放")
        play_btn.setAccessibleName("播放或暂停")
        play_btn.setFixedSize(32, 30)
        play_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        play_btn.setEnabled(False)
        play_btn.clicked.connect(self._toggle_page6_playback)
        action_row.addWidget(play_btn)
        self.page6_play_btn = play_btn

        step_forward = QToolButton()
        step_forward.setObjectName("aoiPage6PlaybackTool")
        set_playback_icon(step_forward, "next_frame")
        step_forward.setToolTip("下一帧")
        step_forward.setAccessibleName("下一帧")
        step_forward.setFixedSize(32, 30)
        step_forward.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        step_forward.setEnabled(False)
        step_forward.clicked.connect(lambda: self.step_frames_requested.emit(1))
        action_row.addWidget(step_forward)
        self.page6_step_forward_btn = step_forward

        jump_end = QToolButton()
        jump_end.setObjectName("aoiPage6PlaybackTool")
        set_playback_icon(jump_end, "last_frame")
        jump_end.setToolTip("跳到结尾")
        jump_end.setAccessibleName("跳到结尾")
        jump_end.setFixedSize(32, 30)
        jump_end.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        jump_end.setEnabled(False)
        jump_end.clicked.connect(self._jump_page6_to_end)
        action_row.addWidget(jump_end)
        self.page6_jump_end_btn = jump_end

        self.page6_rate_combo = _Page5SpeedComboBox(dark_palette=False)
        self.page6_rate_combo.setObjectName("aoiPage6RateCombo")
        self.page6_rate_combo.setFixedSize(68, 32)
        self.page6_rate_combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.page6_rate_combo.addItems(BASIC_RATE_ITEMS)
        self.page6_rate_combo.setCurrentIndex(1)
        self.page6_rate_combo.setToolTip("播放速度：0.5×、1.0×、2.0×")
        self.page6_rate_combo.setAccessibleName("播放速度")
        self.page6_rate_combo.setEnabled(False)
        self.page6_rate_combo.currentIndexChanged.connect(
            lambda index: self.playback_rate_changed.emit((0.5, 1.0, 2.0)[index])
        )
        action_row.addWidget(self.page6_rate_combo)

        self.page6_time_frame_btn = QToolButton()
        # Dedicated name so the toggle can match the Event page style without
        # affecting the shared aoiPage6UtilityButton timeline tools.
        self.page6_time_frame_btn.setObjectName("aoiPage6TimeFrameToggle")
        self.page6_time_frame_btn.setText("时间")
        self.page6_time_frame_btn.setCheckable(True)
        self.page6_time_frame_btn.setToolTip("切换时间或帧数显示")
        self.page6_time_frame_btn.setFixedHeight(30)
        self.page6_time_frame_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.page6_time_frame_btn.setMinimumWidth(
            max(
                QFontMetrics(self.page6_time_frame_btn.font()).horizontalAdvance(label)
                for label in ("时间", "帧数")
            ) + 20
        )
        self.page6_time_frame_btn.toggled.connect(
            lambda checked: self.page6_time_frame_btn.setText("帧数" if checked else "时间")
        )
        action_row.addWidget(self.page6_time_frame_btn)
        video_layout.addWidget(progress_row)

        # AOI edit actions stay prominent in the adjacent inspector instead
        # of reducing the playback controls' available width.
        self.page6_repoint_btn = QPushButton("Repoint", self.library)
        self.page6_repoint_btn.setObjectName("aoiPage6ActionButton")
        self.page6_repoint_btn.setFixedHeight(28)
        self.page6_repoint_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.page6_repoint_btn.setMinimumWidth(
            QFontMetrics(self.page6_repoint_btn.font()).horizontalAdvance("Repoint") + 20
        )
        self.page6_repoint_btn.clicked.connect(self._on_page6_repoint_requested)
        self.library.editor_action_row.addWidget(self.page6_repoint_btn, 1)

        self.page6_save_aoi_btn = QPushButton("Save AOI", self.library)
        self.page6_save_aoi_btn.setObjectName("aoiPage6ActionButton")
        self.page6_save_aoi_btn.setFixedHeight(28)
        self.page6_save_aoi_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.page6_save_aoi_btn.setMinimumWidth(
            QFontMetrics(self.page6_save_aoi_btn.font()).horizontalAdvance("Save AOI") + 20
        )
        self.page6_save_aoi_btn.clicked.connect(self._open_save_dialog)
        self.library.editor_action_row.addWidget(self.page6_save_aoi_btn, 1)

        # Retained compatibility widgets permanently hidden
        self.page6_volume_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.page6_volume_slider.setObjectName("aoiPage6VolumeSlider")
        self.page6_volume_slider.setRange(0, 100)
        self.page6_volume_slider.setValue(80)
        self.page6_volume_slider.setMinimumWidth(24)
        self.page6_volume_slider.setMaximumWidth(70)
        self.page6_volume_slider.hide()

        self.page6_snapshot_btn = QToolButton(self)
        self.page6_snapshot_btn.setObjectName("aoiPage6UtilityButton")
        self.page6_snapshot_btn.setText("📷")
        self.page6_snapshot_btn.hide()

        self.page6_fullscreen_btn = QToolButton(self)
        self.page6_fullscreen_btn.setObjectName("aoiPage6UtilityButton")
        self.page6_fullscreen_btn.setText("⛶")
        self.page6_fullscreen_btn.hide()

        self.page6_center_stack = QStackedWidget(column)
        self.page6_center_stack.setObjectName("aoiPage6CenterStack")
        self.page6_center_stack.addWidget(video_card)
        layout.addWidget(self.page6_center_stack)
        self.page6_video_card = video_card

        self.semantic_editor = SemanticAoiEditor(self)
        self.semantic_editor.save_requested.connect(self._on_semantic_editor_save_requested)
        self.semantic_editor.cancel_requested.connect(self._on_semantic_editor_cancel_requested)

        timeline_card = QFrame()
        timeline_card.setObjectName("aoiPage6TimelineCard")
        timeline_card.setFixedHeight(PAGE5_TIMELINE_HEIGHT_MIN)
        _install_aoi_surface_shadow(timeline_card)
        timeline_layout = QVBoxLayout(timeline_card)
        # Exact Page5 card chrome: the board itself is composed below from a
        # frozen label column plus a horizontally scrolling ruler/track body.
        timeline_layout.setContentsMargins(12, 4, 12, 4)
        timeline_layout.setSpacing(2)
        timeline_toolbar = QWidget(timeline_card)
        timeline_toolbar.setObjectName("aoiPage6TimelineToolbar")
        timeline_toolbar.setFixedHeight(34)
        timeline_toolbar.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        timeline_header = QHBoxLayout(timeline_toolbar)
        timeline_header.setContentsMargins(0, 0, 0, 0)
        timeline_header.setSpacing(8)
        self.page6_timeline_toolbar = timeline_toolbar
        timeline_header.addWidget(QLabel("时间轴 / 事件区", objectName="aoiPage6SectionTitle"))
        # Truthful empty/loading state for the swim lanes (e.g. "事件加载中…"
        # while a run loads, "该数据源暂无事件投影" for a projection-less
        # external source) so a cleared board is never silently blank. Keep a
        # compact visible marker in the Golden toolbar; the full explanation
        # remains in its tooltip and accessible description.
        self.page6_timeline_status_lbl = QLabel("")
        self.page6_timeline_status_lbl.setObjectName("aoiPage6TimelineEventStatus")
        self.page6_timeline_status_lbl.setFixedSize(22, 22)
        self.page6_timeline_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page6_timeline_status_lbl.setAccessibleName("时间轴事件状态")
        self.page6_timeline_status_lbl.hide()
        timeline_header.addWidget(self.page6_timeline_status_lbl)
        zoom_buttons: dict[str, QToolButton] = {}
        for action, text, tooltip in (
            ("zoom_in", "放大", "放大时间轴（显示更短的时间窗口）"),
            ("zoom_out", "缩小", "缩小时间轴（显示更长的时间窗口）"),
            ("fit", "适配", "适配完整时间范围"),
        ):
            button = TimelineToolButton(text, tooltip)
            button.setObjectName("aoiPage6TimelineTool")
            button.setProperty("page6TimelineAction", action)
            # Keep the Golden 28 px tool height; the text and QSS determine
            # the same natural width as the shared Event timeline controls.
            button.setFixedHeight(28)
            timeline_header.addWidget(button)
            zoom_buttons[action] = button
        timeline_header.addStretch(1)
        self.page6_timeline_zoom_in_btn = zoom_buttons["zoom_in"]
        self.page6_timeline_zoom_out_btn = zoom_buttons["zoom_out"]
        self.page6_timeline_fit_btn = zoom_buttons["fit"]
        self.page6_timeline_zoom_out_btn.clicked.connect(
            lambda _checked=False: self._zoom_page6_timeline(1.5)
        )
        self.page6_timeline_zoom_in_btn.clicked.connect(
            lambda _checked=False: self._zoom_page6_timeline(1.0 / 1.5)
        )
        self.page6_timeline_fit_btn.clicked.connect(self._fit_page6_timeline)
        self.page6_timeline_current_lbl = QLabel("当前 —")
        self.page6_timeline_current_lbl.setObjectName("aoiPage6TimelineReadout")
        timeline_header.addWidget(self.page6_timeline_current_lbl)
        self.page6_timeline_range_lbl = QLabel("总长 —")
        self.page6_timeline_range_lbl.setObjectName("aoiPage6TimelineReadout")
        timeline_header.addWidget(self.page6_timeline_range_lbl)
        self.page6_timeline_visible_lbl = QLabel("可视 —")
        self.page6_timeline_visible_lbl.setObjectName("aoiPage6TimelineReadout")
        timeline_header.addWidget(self.page6_timeline_visible_lbl)
        timeline_layout.addWidget(timeline_toolbar)
        self.page6_timeline = _Page6TimelineCanvas()
        self.page6_timeline.setProperty("page5Golden", True)
        self.page6_timeline.LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
        self.page6_timeline.LANE_EVENT_BAR_HEIGHT = PAGE5_TIMELINE_EVENT_BAR_HEIGHT
        self.page6_timeline.LANE_EVENT_BAR_TOP_OFFSET = (
            PAGE5_TIMELINE_LANE_HEIGHT - PAGE5_TIMELINE_EVENT_BAR_HEIGHT
        ) // 2
        self.page6_timeline.setFixedHeight(PAGE5_TIMELINE_CANVAS_HEIGHT)
        self.page6_timeline.playhead_timestamp_changed.connect(
            self._sync_page6_timeline_visible_window
        )
        self.page6_timeline.playhead_timestamp_changed.connect(
            self._update_page6_timeline_current
        )
        self.page6_timeline.seek_requested.connect(self._on_page6_timeline_seek)
        self.page6_timeline_content = _Page5TimelineContent(self.page6_timeline)
        self.page6_timeline_content.ruler.setProperty("page5Golden", True)
        self.page6_timeline_content.sync_width()
        self.page6_timeline_scroll = _Page5TimelineScrollArea()
        self.page6_timeline_scroll.setWidget(self.page6_timeline_content)
        self.page6_timeline_scroll.viewport_width_changed.connect(
            self.page6_timeline.set_viewport_width
        )
        self.page6_timeline_scroll.viewport_width_changed.connect(
            self._sync_page6_timeline_visible_window
        )
        self.page6_timeline_scroll.horizontalScrollBar().valueChanged.connect(
            self._sync_page6_timeline_visible_window
        )
        self.page6_timeline.width_changed.connect(
            self.page6_timeline_content.sync_width
        )
        self.page6_timeline.width_changed.connect(
            self._sync_page6_timeline_visible_window
        )
        self.page6_timeline.time_range_changed.connect(
            self._sync_page6_timeline_visible_window
        )
        self.page6_timeline.time_range_changed.connect(
            lambda *_args: self._update_page6_timeline_range()
        )
        self.page6_timeline.viewport_us_changed.connect(
            self._sync_page6_timeline_visible_window
        )
        self.page6_timeline.viewport_us_changed.connect(
            lambda *_args: self._update_page6_timeline_range()
        )

        timeline_body = QWidget()
        timeline_body.setObjectName("eventPage5TimelineBody")
        timeline_body_layout = QHBoxLayout(timeline_body)
        timeline_body_layout.setContentsMargins(0, 0, 0, 0)
        timeline_body_layout.setSpacing(0)
        timeline_label_column = QWidget()
        timeline_label_column.setObjectName("eventPage5TimelineLabelColumn")
        timeline_label_column.setFixedWidth(_Page6TimelineCanvas.TRACK_LABEL_WIDTH)
        timeline_label_layout = QVBoxLayout(timeline_label_column)
        timeline_label_layout.setContentsMargins(0, 0, 0, 0)
        timeline_label_layout.setSpacing(0)
        timeline_label_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        timeline_label_layout.addSpacing(self.page6_timeline_content.ruler.height())
        self.page6_timeline_labels = _Page6TimelineLabels()
        self.page6_timeline_labels.setProperty("page5Golden", True)
        self.page6_timeline_labels.LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
        self.page6_timeline_labels.setFixedSize(
            _Page6TimelineCanvas.TRACK_LABEL_WIDTH,
            self.page6_timeline.height(),
        )
        timeline_label_layout.addWidget(self.page6_timeline_labels)
        timeline_label_layout.addStretch(1)
        timeline_body_layout.addWidget(timeline_label_column)
        timeline_body_layout.addWidget(self.page6_timeline_scroll, 1)
        self.page6_timeline_label_column = timeline_label_column
        self.page6_timeline_body = timeline_body
        timeline_layout.addWidget(timeline_body, 1)
        self.page6_timeline_card = timeline_card
        self._update_page6_timeline_current(None)
        self._update_page6_timeline_range()
        self._sync_page6_timeline_visible_window()
        return column

    def _set_page6_tab(self, mode: str) -> None:
        is_define = mode == "define"
        self.page6_aoi_tab_btn.setChecked(is_define)
        self.page6_mapping_tab_btn.setChecked(not is_define)
        if is_define:
            self._set_mapping_review_gate_message("")
            self._set_mode("reference")
            return
        availability = self.mapping_availability_state
        if availability is MappingAvailabilityState.LOADING and not self.has_mapping_for_review():
            self._mapping_review_tab_pending = True
            self._set_mapping_review_gate_message("正在读取 mapping…")
            self.page6_mode_toggle.set_mode("define", animated=True)
            return
        if availability is MappingAvailabilityState.ERROR and not self.has_mapping_for_review():
            self._set_mapping_review_gate_message("暂时无法读取 mapping，请稍后重试")
            self.page6_mode_toggle.set_mode("define", animated=True)
            return
        if not self.has_mapping_for_review():
            self.page6_aoi_tab_btn.setChecked(True)
            self.page6_mapping_tab_btn.setChecked(False)
            self._set_mapping_review_gate_message("请先运行 mapping")
            self.page6_mode_toggle.set_mode("define", animated=True)
            return
        self._mapping_review_tab_pending = False
        self._set_mapping_review_gate_message("")
        # Keep the established signal contract for integrations that open the
        # mapping workspace from this tab, while the visible run button above
        # remains on Page6 and never emits ``review_requested``.
        self.track_full_video_requested.emit()
        # In interactive GUI where the toggle is visible, review_requested
        # is emitted upon the pill sliding animation completion. If hidden
        # (e.g. headless tests), emit immediately.
        if not self.isVisible() or not self.page6_mode_toggle.isVisible():
            self.review_requested.emit()

    def _on_page6_tab_transition_requested(self, mode: str) -> None:
        """Handle animated completion of the toggle slider."""
        if mode == "review":
            if self.has_mapping_for_review():
                self.review_requested.emit()
            else:
                self.page6_mode_toggle.set_mode("define", animated=True)
        elif mode == "define":
            self._set_mode("reference")

    def _set_mapping_review_gate_message(self, message: str) -> None:
        """Show the local Review gate without navigating away from AOI Define."""
        label = getattr(self, "page6_mapping_gate_label", None)
        if label is None:
            return
        text = str(message or "").strip()
        label.setText(text)
        label.setVisible(bool(text))

    @property
    def mapping_availability_state(self) -> MappingAvailabilityState:
        """Return the lifecycle state of the persisted mapping registry."""
        return self._mapping_availability_state

    def set_mapping_availability_state(self, state: MappingAvailabilityState | str) -> None:
        """Publish mapping registry lifecycle without changing its contents.

        The registry is intentionally kept while a refresh is LOADING so a
        known-good mapping remains usable.  Only a completed READY/NO_MAPPING
        result changes the Review gate from pending to a definitive answer.
        """
        try:
            normalized = (
                state
                if isinstance(state, MappingAvailabilityState)
                else MappingAvailabilityState(str(state).strip().upper())
            )
        except ValueError:
            normalized = MappingAvailabilityState.ERROR
        self._mapping_availability_state = normalized
        if normalized is MappingAvailabilityState.LOADING:
            if self._mapping_review_tab_pending:
                self._set_mapping_review_gate_message("正在读取 mapping…")
            return
        if normalized is MappingAvailabilityState.ERROR:
            if not self.has_mapping_for_review():
                self._set_mapping_review_gate_message("暂时无法读取 mapping，请稍后重试")
            return
        if normalized is MappingAvailabilityState.NO_MAPPING:
            if self._mapping_review_tab_pending or self.page6_mapping_tab_btn.isChecked():
                self.page6_aoi_tab_btn.setChecked(True)
                self.page6_mapping_tab_btn.setChecked(False)
                self._mapping_review_tab_pending = False
                self._set_mapping_review_gate_message("请先运行 mapping")
            return
        # READY: honor a click that happened while the asynchronous registry
        # was loading, but only when the persisted result contains a run.
        if self._mapping_review_tab_pending and self.has_mapping_for_review():
            self._mapping_review_tab_pending = False
            self._set_mapping_review_gate_message("")
            self.page6_mapping_tab_btn.setChecked(True)
            self.track_full_video_requested.emit()
            self.review_requested.emit()
        elif self.has_mapping_for_review():
            self._set_mapping_review_gate_message("")

    def mapping_review_recording_ids(self) -> tuple[str, ...]:
        """Return listed recordings with an authoritative completed mapping run.

        ``RecordingVideoChoiceView.mapping_available`` remains useful row
        metadata, but it is a fast artifact hint and is not source-scoped.
        Review navigation therefore uses only the explicit registry populated
        by ``ReviewPort.list_mapping_runs`` so an external source cannot
        accidentally inherit a scene mapping.
        """
        recording_ids: list[str] = []
        for recording in self._recording_choices:
            recording_id = str(getattr(recording, "recording_id", "") or "").strip()
            if recording_id and self._mapping_runs_by_recording.get(recording_id):
                recording_ids.append(recording_id)
        if not recording_ids:
            for recording_id, runs in self._mapping_runs_by_recording.items():
                if runs:
                    recording_ids.append(recording_id)
        return tuple(dict.fromkeys(recording_ids))

    def has_mapping_for_review(self) -> bool:
        """Return whether the current recording list can enter Mapping Review."""
        return bool(self.mapping_review_recording_ids())

    def _sync_page6_event_combo_options(
        self,
        preferred_event_run_id: str | None = None,
        *,
        sync_source_options: bool = True,
    ) -> None:
        """Mirror the Event Detection source list in the video header.

        The visible combo is deliberately read-only: the Event Detection page
        remains the single owner of event-source selection, while AOI Define
        exposes the same current event context above its video.
        """
        if not hasattr(self, "page6_event_combo") or not hasattr(self.library, "event_run_combo"):
            return
        source = self.library.event_run_combo
        target = self.page6_event_combo
        if preferred_event_run_id is None and source.currentIndex() >= 0:
            preferred_event_run_id = source.currentData(Qt.ItemDataRole.UserRole)

        target.blockSignals(True)
        target.clear()
        for source_index in range(source.count()):
            label = str(source.itemText(source_index) or "")
            event_run_id = source.itemData(source_index, Qt.ItemDataRole.UserRole)
            source_kind = str(
                source.itemData(source_index, _EVENT_SOURCE_KIND_ROLE) or ""
            )
            if source_kind == "NATIVE":
                label = "原厂 Event"
            elif source_kind == "RECOMPUTED" and label.startswith("重新分割 Event · "):
                label = f"本地 Run · {label.removeprefix('重新分割 Event · ')}"
            elif source_kind == "SYNC_FIXATION":
                source_id = str(event_run_id or "").strip()
                source_view = next(
                    (
                        candidate
                        for candidate in self._analysis_sources_by_recording.get(
                            str(self._page6_current_recording_id or ""), ()
                        )
                        if str(getattr(candidate, "source_id", "") or "") == source_id
                    ),
                    None,
                )
                label = analysis_source_display_name(
                    source_view,
                    source_id=source_id,
                    source_kind="synced_external",
                    fallback="同步视频+同步事件",
                )
            color = str(source.itemData(source_index, _RUN_CHOICE_COLOR_ROLE) or "#AAB4C2")
            target_index = target.add_colored_item(label, event_run_id, color)
            target.setItemData(
                target_index,
                source_kind,
                _EVENT_SOURCE_KIND_ROLE,
            )
            tooltip = source.itemData(source_index, Qt.ItemDataRole.ToolTipRole)
            if tooltip:
                target.setItemData(target_index, tooltip, Qt.ItemDataRole.ToolTipRole)
            source_item = source.model().item(source_index)
            target_item = target.model().item(target_index)
            if source_item is not None and target_item is not None:
                target_item.setEnabled(source_item.isEnabled())

        target_index = target.findData(preferred_event_run_id, Qt.ItemDataRole.UserRole)
        if target_index < 0 and source.currentIndex() >= 0:
            target_index = source.currentIndex()
        if target_index >= 0:
            target.setCurrentIndex(target_index)
        target.setEnabled(False)
        target.blockSignals(False)
        if sync_source_options:
            self._sync_page6_source_options()

    def _page6_allowed_source_ids(self, recording_id: str) -> frozenset[str] | None:
        """Source ids the selector may offer; None means no restriction."""
        return None

    def _sync_page6_source_options(self) -> None:
        """Populate the video header data-source combo per subject sources.

        Real data mapping:
        - All recordings have native eye tracker video & native event:
          '原厂视频 + 原厂 Event'
        - Every available synced external source gets its own item.  Its
          operator-facing label is derived from the immutable source creation
          time, so two Sync publications cannot be confused in the dropdown.
        - Other recordings only have 1 option ('原厂视频 + 原厂 Event').
        - All speculative placeholders are removed.
        """
        if not hasattr(self, "page6_source_combo"):
            return
        combo = self.page6_source_combo
        previous_data = combo.currentData()
        previous_text = combo.currentText()
        self._page6_source_combo_updating = True
        combo.blockSignals(True)
        combo.clear()

        rec_id = str(self._page6_current_recording_id or "").strip()
        if not rec_id:
            rec_id = str(self.recording_combo.currentData() or "").strip()
        if not rec_id and getattr(self, "_page6_source", None):
            rec_id = str(getattr(self._page6_source, "recording_id", "") or "").strip()
        if not rec_id and getattr(self, "_recording_choices", ()):
            rec_id = str(getattr(self._recording_choices[0], "recording_id", "") or "").strip()

        sources = self._analysis_sources_by_recording.get(rec_id, ())
        synced_sources = [
            s
            for s in sources
            if str(getattr(s, "kind", "") or "") == "synced_external"
            and str(getattr(s, "source_id", "") or "").strip()
            and bool(getattr(s, "available", False))
            and str(getattr(s, "status", "") or "").upper() != "SYNC_PENDING"
            and not (getattr(s, "provenance", {}) or {}).get("diagnostic_only", False)
        ]
        # Subclasses (AOI Review) may restrict the list to sources that have
        # results. Never leave the selector empty: if none of the offered
        # sources is allowed, fall back to showing them all.
        allowed_ids = self._page6_allowed_source_ids(rec_id)
        offered_ids = {"original_scene"} | {
            str(getattr(s, "source_id", "") or "").strip() for s in synced_sources
        }
        if allowed_ids is not None and not (set(allowed_ids) & offered_ids):
            allowed_ids = None
        if allowed_ids is not None:
            synced_sources = [
                s
                for s in synced_sources
                if str(getattr(s, "source_id", "") or "").strip() in allowed_ids
            ]
        native_allowed = allowed_ids is None or "original_scene" in allowed_ids
        native_event_id = "__device_native__"
        native_index = 0
        if native_allowed:
            combo.addItem(
                "原厂视频 + 原厂 Event",
                {
                    "video": "scene",
                    "event": native_event_id,
                    "source_id": "original_scene",
                    "source_kind": "original_scene",
                },
            )
            native_index = combo.count() - 1
            combo.setItemData(
                native_index,
                "数据源 ID：original_scene",
                Qt.ItemDataRole.ToolTipRole,
            )

        external_indices: dict[str, int] = {}
        for synced_source in synced_sources:
            ext_source_id = str(getattr(synced_source, "source_id", "") or "").strip()
            label = analysis_source_display_name(
                synced_source,
                original_label="原始视频 + 原厂 Event",
            )
            combo.addItem(
                label,
                {
                    "video": "external",
                    "event": ext_source_id,
                    "source_id": ext_source_id,
                    "source_kind": "synced_external",
                },
            )
            ext_index = combo.count() - 1
            external_indices[ext_source_id] = ext_index
            combo.setItemData(
                ext_index,
                analysis_source_tooltip(synced_source),
                Qt.ItemDataRole.ToolTipRole,
            )
            if not bool(getattr(synced_source, "available", True)):
                item = combo.model().item(ext_index)
                if item is not None:
                    item.setEnabled(False)

        # Computed runs belong to the recording that owns the result catalog.
        computed_indices: dict[str, int] = {}
        for run in self.library._event_run_options:
            run_id = self.library._event_run_id(run)
            if (
                not run_id
                or not native_allowed
                or self.library._event_run_recording_id(run) != rec_id
                or self.library._event_run_source_kind(run) != "RECOMPUTED"
                or self.library._event_run_status(run) not in {"completed", "succeeded", "success"}
            ):
                continue
            created = str(self.library._event_run_value(run, "created_at_utc", "") or "")
            suffix = created[:19] or run_id
            combo.addItem(
                f"原厂视频 + 计算 Event · {suffix}",
                {
                    "video": "scene",
                    "event": run_id,
                    "source_id": "original_scene",
                    "source_kind": "RECOMPUTED",
                },
            )
            computed_indices[run_id] = combo.count() - 1
            combo.setItemData(combo.count() - 1, f"event_run_id: {run_id}", Qt.ItemDataRole.ToolTipRole)

        # Restore or determine active selection
        last_rec_id = getattr(self, "_page6_source_combo_recording_id", None)
        is_same_recording = bool(rec_id and last_rec_id == rec_id)
        self._page6_source_combo_recording_id = rec_id

        selected_source_id = getattr(self, "_selected_source_by_recording", {}).get(rec_id)
        # Only a delivered catalog can contradict a pinned external source.
        # While the catalog has not arrived the pin stays authoritative (the
        # Review replay/initial-seek validation reads it through
        # ``analysis_source_id_for_recording``); resetting it here would make
        # the loaded external source and the recorded pin disagree.
        if (
            selected_source_id
            and str(selected_source_id).startswith("sync:")
            and selected_source_id not in external_indices
            and sources
        ):
            selected_source_id = "original_scene"
            self._selected_source_by_recording[rec_id] = selected_source_id
        previous_source_id = ""
        if is_same_recording and isinstance(previous_data, dict):
            previous_source_id = str(previous_data.get("source_id") or "").strip()
        if not selected_source_id and is_same_recording:
            # The combo starts with native Scene before the catalog arrives.
            # Do not let that bootstrap placeholder override a persisted
            # selected external source; an explicit user selection is stored
            # in ``_selected_source_by_recording`` and remains authoritative.
            selected_source_id = (
                previous_source_id
                if previous_source_id and previous_source_id != "original_scene"
                else None
            )
        if selected_source_id is not None:
            is_current_external = str(selected_source_id).startswith("sync:")
        else:
            backend_selected_external = any(
                str(getattr(s, "kind", "")) == "synced_external" and bool(getattr(s, "selected", False))
                for s in sources
            )
            loaded_source = getattr(self, "_page6_source", None)
            loaded_external = (
                getattr(self, "_analysis_overlay_source_id", "").startswith("sync:")
                or str(getattr(loaded_source, "analysis_source_kind", "") or "") == "synced_external"
            )
            prev_external = False
            if is_same_recording:
                if isinstance(previous_data, dict):
                    prev_external = (
                        previous_data.get("video") == "external"
                        or str(previous_data.get("source_kind", "") or "") == "synced_external"
                    )
                elif "外部" in previous_text:
                    prev_external = True

            is_current_external = prev_external or backend_selected_external or loaded_external

        target_index = -1
        if is_current_external:
            if selected_source_id:
                target_index = external_indices.get(str(selected_source_id), -1)
            if target_index < 0:
                selected_synced = next(
                    (s for s in synced_sources if bool(getattr(s, "selected", False)) and bool(getattr(s, "available", True))),
                    None,
                )
                if selected_synced is None:
                    selected_synced = next(
                        (s for s in synced_sources if bool(getattr(s, "available", True))),
                        None,
                    )
                if selected_synced is not None:
                    target_index = external_indices.get(
                        str(getattr(selected_synced, "source_id", "") or ""),
                        -1,
                    )
        if target_index < 0:
            target_index = computed_indices.get(str(self.library.selected_event_run_id or ""), native_index)
        combo.setCurrentIndex(target_index)
        combo.blockSignals(False)
        self._page6_source_combo_updating = False

        current_data = combo.currentData()
        current_source_id = (
            str(current_data.get("source_id") or "")
            if isinstance(current_data, dict)
            else ""
        )
        self.library.set_external_mapping_event_source(
            rec_id,
            current_source_id if current_source_id.startswith("sync:") else None,
        )
        self._sync_page6_event_combo_options(
            self.library.selected_event_run_id,
            sync_source_options=False,
        )

    def _on_page6_source_combo_changed(self, index: int) -> None:
        if index < 0 or not self._page6_current_recording_id:
            return
        item_data = self.page6_source_combo.itemData(index)
        if not isinstance(item_data, dict):
            return
        rec_id = str(self._page6_current_recording_id)
        source_id = str(item_data.get("source_id", "") or "")
        source_kind = str(item_data.get("source_kind", "") or "")
        event_id = str(item_data.get("event", "") or "")

        if not hasattr(self, "_selected_source_by_recording"):
            self._selected_source_by_recording = {}
        if not self._page6_source_combo_updating:
            self._selected_source_by_recording[rec_id] = source_id

        cached_overlay = getattr(self, "_applied_analysis_source_overlay", None)
        if cached_overlay is not None and cached_overlay[0] != source_id:
            self._applied_analysis_source_overlay = None
        # Immediate visual feedback: clear stale overlays/timeline during hot-reload
        self.page6_frame_canvas.clear_overlay()
        if source_id == "original_scene":
            self._analysis_overlay_source_id = source_id
            self._page6_gaze_samples = list(self._raw_page6_gaze_samples)
            self._page6_events = tuple(self._raw_page6_events)
            self._rebuild_page6_gaze_index()
            self.page6_gaze_status.setText(
                "Gaze Event: 有" if self._page6_gaze_samples else "Gaze Event: 无"
            )
            self._refresh_expected_events_context(rec_id)
            self._set_page6_timeline_event_status(
                "" if self._page6_events else "事件加载中…"
            )
            self.page6_timeline.set_events(
                self._page6_events,
                start_us=0,
                end_us=self._page6_duration_us,
            )
            self._apply_page6_video_overlays()
        else:
            self._analysis_overlay_source_id = source_id
            # Source-level external data: the immutable overlay owns the
            # lanes; say what is happening instead of going silently blank.
            self._expected_events_context = None
            self._page6_gaze_samples = []
            self._page6_events = ()
            self._rebuild_page6_gaze_index()
            self.page6_gaze_status.setText("Gaze Event: 加载中...")
            self.page6_timeline.clear_events()
            self._set_page6_timeline_event_status("事件加载中…")
            self._apply_page6_video_overlays()

        if source_id:
            self.analysis_source_changed.emit(rec_id, source_id)
        if source_kind and event_id:
            self.library.set_selected_event_run_id(event_id)
            event_kind = "NATIVE" if event_id == NATIVE_EVENT_RUN_ID else ("SYNC_FIXATION" if source_id.startswith("sync:") else "RECOMPUTED")
            self._on_event_source_changed(rec_id, event_kind, event_id)

    def _on_event_source_changed(
        self,
        recording_id: str,
        source_kind: str,
        event_run_id: str,
    ) -> None:
        selected = str(event_run_id) if event_run_id else None
        self._event_run_by_recording[str(recording_id)] = selected
        if self._page6_current_recording_id == str(recording_id):
            self._event_run_id = selected
        self._refresh_expected_events_context(str(recording_id), selected)
        if self._expected_events_context is not None:
            # A concrete run was selected; its events load asynchronously
            # through the review controller before the lanes repaint.
            self._set_page6_timeline_event_status("事件加载中…")
        self._sync_page6_event_combo_options(selected)
        self.event_source_selected.emit(
            str(recording_id),
            str(source_kind),
            str(event_run_id or ""),
        )

    @property
    def fixation_event_run_id(self) -> str | None:
        """Return the event source selected by Event Detection.

        The device-native sentinel is intentionally preserved. The V01 AOI
        adapter materializes the imported native event stream when the
        fixation mapping job needs the labeled event artifacts.
        """
        recording_id = self._page6_current_recording_id
        if recording_id:
            return self._event_run_by_recording.get(recording_id)
        return self._event_run_id

    def mapping_v3_settings(self) -> WeightedMappingV3SettingsView:
        """Return the visible stable-V3 settings for the existing controller API."""
        return self.library.mapping_v3_settings()

    def set_mapping_v3_defaults(
        self,
        *,
        coverage_mode: str,
        spatial_shortlist_max_per_frame: int,
        matched_score_minimum: float,
        matched_margin_minimum: float,
    ) -> None:
        """Prefill the run-settings form from the saved application defaults."""
        self.library.set_mapping_v3_defaults(
            coverage_mode=coverage_mode,
            spatial_shortlist_max_per_frame=spatial_shortlist_max_per_frame,
            matched_score_minimum=matched_score_minimum,
            matched_margin_minimum=matched_margin_minimum,
        )

    def install_mapping_v3_touch_guard(self) -> None:
        """Forward the operator-edit touch guard to the library form."""
        self.library.install_mapping_v3_touch_guard()

    def has_mapping_v3_operator_edits(self) -> bool:
        """Whether the operator has manually touched the run-settings form."""
        return bool(getattr(self.library, "_v3_settings_touched", False))

    def set_mapping_preflight_started(self) -> None:
        self.library.set_mapping_preflight_started()

    def set_mapping_preflight_result(self, prepared: Any) -> None:
        self.library.set_mapping_preflight_result(prepared)

    def set_mapping_preflight_error(self, error: Any) -> None:
        self.library.set_mapping_preflight_error(error)

    def set_inline_mapping_progress_visible(self, visible: bool) -> None:
        """Move AOI run feedback to the shared shell when embedded there."""
        self.library.set_inline_mapping_progress_visible(visible)

    def mapping_aoi_ids(self, recording_id: str | None = None) -> tuple[str, ...]:
        """Return AOI continuation IDs in AOI Library scope for YOLO V3 mapping.

        With ``recording_id`` the result is the library scope of that single
        recording, so callers pass the recording being viewed or the one a run
        item targets.  Without it the result is the ordered union over every
        recording in the batch multi-select, so an AOI scoped to any selected
        recording is kept; when nothing is selected the current page recording
        is used.  The AOI Library owns recording scope and source provenance,
        and the source selector shown while reviewing a video is deliberately
        not consulted; the controller resolves the source again from the
        selected AOI definitions before dispatching the run.
        """
        clean_recording_id = str(recording_id or "").strip()
        if clean_recording_id:
            return self.library.mapping_aoi_ids(clean_recording_id)
        selected = self.selected_recording_ids()
        targets = tuple(selected) if selected else (self._page6_current_recording_id,)
        union: list[str] = []
        for target in targets:
            union.extend(self.library.mapping_aoi_ids(target))
        return tuple(dict.fromkeys(union))

    def set_event_run_options(
        self,
        runs: Sequence[Any],
        preferred_run_id: str | None = None,
        catalog_failed: bool = False,
    ) -> None:
        """Populate the AOI run source selector from Event Detection results."""
        resolved = str(preferred_run_id or "").strip()
        if not resolved:
            # No explicit preference (e.g. a plain page-entry catalog read):
            # apply the operator-facing default selection rule.
            resolved = self._default_event_run_preference(runs)
        recording_id = self._page6_current_recording_id
        if recording_id:
            self._event_run_options_by_recording[recording_id] = tuple(runs or ())
            self._event_run_catalog_state_by_recording[recording_id] = (
                "failed" if catalog_failed else "loaded"
            )
        previous = (
            self._event_run_by_recording.get(recording_id) if recording_id else None
        )
        self.library.set_event_run_options(runs, resolved, catalog_failed=catalog_failed)
        selected = self.library.selected_event_run_id
        if recording_id:
            self._event_run_by_recording[recording_id] = selected
            self._event_run_id = selected
        self._refresh_expected_events_context(recording_id, selected)
        self._sync_page6_event_combo_options(selected)
        # A genuinely changed selection must repaint the swim lanes with the
        # new run's events (same contract as a manual combo change); the
        # bootstrap handler skips source-level selections, so this stays a
        # no-op while an external overlay owns the lanes.
        if (
            recording_id
            and str(previous or "") != str(selected or "")
        ):
            source_kind = self.library.selected_event_source_kind
            self.event_source_selected.emit(
                str(recording_id),
                str(source_kind),
                str(selected or ""),
            )

    def set_event_run_options_for_recording(
        self,
        project_id: str,
        recording_id: str,
        runs: Sequence[Any],
        preferred_run_id: str | None = None,
    ) -> None:
        """Cache one recording's catalog; apply it only when it is current.

        The catalog registry is keyed by recording so a result that arrives
        for another recording (late callback, batch completion elsewhere in
        the project) can never replace the visible selector's options.  The
        page additionally refuses catalogs from a different project than the
        one it was last told about.
        """
        recording = str(recording_id or "").strip()
        if not recording:
            return
        known_project = str(self._project_id or "").strip()
        if known_project and str(project_id or "").strip() != known_project:
            return
        self._event_run_options_by_recording[recording] = tuple(runs or ())
        self._event_run_catalog_state_by_recording[recording] = "loaded"
        if recording != str(self._page6_current_recording_id or ""):
            # Cached only; applied when this recording becomes current via
            # ``_set_page6_recording_selection``.
            return
        self.set_event_run_options(runs, preferred_run_id)

    def set_event_run_catalog_error(
        self,
        project_id: str,
        recording_id: str,
        error: Any,
    ) -> None:
        """Record a failed catalog read without inventing run options."""
        recording = str(recording_id or "").strip()
        if not recording:
            return
        known_project = str(self._project_id or "").strip()
        if known_project and str(project_id or "").strip() != known_project:
            return
        self._event_run_catalog_state_by_recording[recording] = "failed"
        if recording != str(self._page6_current_recording_id or ""):
            return
        # Keep any previously loaded options visible — a failed refresh must
        # not masquerade as "this recording has no computed events" — but show
        # the failure marker when nothing usable was cached.
        cached = self._event_run_options_by_recording.get(recording)
        has_usable_runs = bool(
            cached
            and any(
                self.library._event_run_status(run)
                in {"completed", "succeeded", "success"}
                for run in cached
                if self.library._event_run_id(run)
                and self.library._event_run_id(run) != NATIVE_EVENT_RUN_ID
            )
        )
        if not has_usable_runs:
            self.set_event_run_options((), catalog_failed=True)

    def clear_event_run_catalog(self) -> None:
        """Drop every cached catalog (project close / project switch)."""
        self._event_run_options_by_recording.clear()
        self._event_run_catalog_state_by_recording.clear()
        self.library.set_event_run_options(())

    def event_run_catalog_state(self, recording_id: str | None) -> str:
        """Return "loaded", "failed", or "" (never loaded) for a recording."""
        recording = str(recording_id or "").strip()
        if not recording:
            return ""
        return str(self._event_run_catalog_state_by_recording.get(recording, "") or "")

    def _default_event_run_preference(self, runs: Sequence[Any]) -> str:
        """Pick the default event source for a freshly loaded run list.

        An explicit or remembered selection always wins.  Otherwise the
        current data source's external sync pin (the video-sync matched
        result) is preferred; without it the newest completed local run —
        the run list is ordered oldest-first, so the last entry — and only
        without any local run does the device-native stream become the
        default.
        """
        recording_id = str(self._page6_current_recording_id or "").strip()
        remembered = (
            self._event_run_by_recording.get(recording_id) if recording_id else None
        )
        if remembered:
            return str(remembered)
        external = (
            self.library.external_mapping_event_for_recording(recording_id)
            if recording_id
            else ""
        )
        if external:
            return external
        for run in reversed(tuple(runs or ())):
            run_id = str(self.library._event_run_id(run) or "").strip()
            if not run_id or run_id == NATIVE_EVENT_RUN_ID or run_id.startswith("sync:"):
                continue
            if self.library._event_run_status(run) not in {"completed", "succeeded", "success"}:
                continue
            if self.library._event_run_source_kind(run) == "NATIVE":
                continue
            run_recording_id = self.library._event_run_recording_id(run)
            if run_recording_id and recording_id and run_recording_id != recording_id:
                continue
            return run_id
        return str(NATIVE_EVENT_RUN_ID)

    def expected_events_context(self) -> tuple[str, str] | None:
        """Return ``(recording_id, event_run_id)`` while review events own the lanes.

        ``None`` means the current data source is source-level (external
        sync) and the immutable overlay rows own the swim lanes instead.
        """
        return self._expected_events_context

    def _refresh_expected_events_context(
        self,
        recording_id: str | None = None,
        event_run_id: str | None = None,
    ) -> None:
        """Recompute which event stream owns the swim lanes.

        Review events own the lanes only when the displayed data source is
        the original scene and the selected event source is a concrete run
        (the device-native sentinel included).  Anything source-level —
        an external sync source or its mapping-event pin — hands lane
        ownership to the immutable overlay.
        """
        rec = str(recording_id or self._page6_current_recording_id or "").strip()
        if not rec:
            self._expected_events_context = None
            return
        if event_run_id is None:
            event_run_id = self._event_run_by_recording.get(rec)
        run_id = str(event_run_id or "").strip()
        source_id = str(self.analysis_source_id_for_recording(rec) or "").strip()
        if (
            source_id.startswith("sync:")
            or not run_id
            or run_id.startswith("sync:")
            or run_id == _SYNC_FIXATION_RESERVED_ID
        ):
            self._expected_events_context = None
            return
        self._expected_events_context = (rec, run_id)

    def _set_page6_timeline_event_status(self, text: str) -> None:
        """Publish a compact status marker with the complete explanation."""
        label = getattr(self, "page6_timeline_status_lbl", None)
        if label is None:
            return
        value = str(text or "").strip()
        label.setText("!" if value else "")
        label.setToolTip(value)
        label.setAccessibleDescription(value)
        label.setProperty("hasStatus", bool(value))
        label.setVisible(bool(value))

    def _update_page6_timeline_current(
        self,
        timestamp_us: int | None = None,
    ) -> None:
        board = getattr(self, "page6_timeline", None)
        label = getattr(self, "page6_timeline_current_lbl", None)
        if board is None or label is None:
            return
        value = board.playhead_us if timestamp_us is None else timestamp_us
        text = "当前 —" if value is None else f"当前 {board._format_tick(int(value))}"
        if label.text() != text:
            label.setText(text)

    def _update_page6_timeline_range(self) -> None:
        board = getattr(self, "page6_timeline", None)
        duration_label = getattr(self, "page6_timeline_range_lbl", None)
        visible_label = getattr(self, "page6_timeline_visible_lbl", None)
        if board is None or duration_label is None or visible_label is None:
            return
        duration_us = max(0, int(board._end_us) - int(board._start_us))
        duration_text = board._format_tick(duration_us) if duration_us > 1 else "—"
        visible_seconds = max(0.0, float(board._viewport_us) / 1_000_000.0)
        range_text = f"总长 {duration_text}"
        visible_text = f"可视 {visible_seconds:.1f} s"
        if duration_label.text() != range_text:
            duration_label.setText(range_text)
        if visible_label.text() != visible_text:
            visible_label.setText(visible_text)

    def _fit_page6_timeline(self) -> None:
        board = getattr(self, "page6_timeline", None)
        if board is None or not board.fit_viewport():
            return
        self._follow_page6_timeline_playhead()
        self._update_page6_timeline_range()

    def set_event_run_context(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str | None,
    ) -> None:
        """Mirror Event Detection's selected event source for Page6.

        The project id is part of the shared signal contract; the AOI page
        does not parse files or use it for model work.
        """
        del project_id
        if not recording_id:
            return
        selected = str(event_run_id) if event_run_id else None
        previous = self._event_run_by_recording.get(str(recording_id))
        self._event_run_by_recording[str(recording_id)] = selected
        is_current = self._page6_current_recording_id == str(recording_id)
        if not is_current:
            return
        self.library.set_selected_event_run_id(selected)
        if is_current:
            self._event_run_id = selected
            self._refresh_expected_events_context(str(recording_id), selected)
        self._sync_page6_event_combo_options(selected)
        # Mirror a Page5-side run switch into the lane loader so the swim
        # lanes follow the new (source × run) pair immediately.
        if is_current and str(previous or "") != str(selected or ""):
            self.event_source_selected.emit(
                str(recording_id),
                str(self.library.selected_event_source_kind),
                str(selected or ""),
            )

    def show_aoi_definition(self) -> None:
        """Restore the definition tab when returning from the mapping workspace."""
        self.page6_mode_toggle.set_mode("define", animated=False)
        self._set_page6_tab("define")

    def _on_page6_browser_recording_selected(self, recording_id: str) -> None:
        if not recording_id:
            return
        self._set_page6_recording_selection(recording_id)
        self.recording_selected.emit(recording_id)

    def _on_page6_recording_row_changed(self, row: int) -> None:
        if row < 0 or row >= self.page6_recording_list.count():
            return
        item = self.page6_recording_list.item(row)
        recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not recording_id:
            return
        self._set_page6_recording_selection(recording_id)
        self.recording_selected.emit(recording_id)

    def _on_page6_recording_combo_changed(self, index: int) -> None:
        if index < 0:
            return
        recording_id = str(self.page6_recording_combo.itemData(index) or "")
        if not recording_id:
            return
        self._set_page6_recording_selection(recording_id)
        self.recording_selected.emit(recording_id)

    def _set_page6_recording_selection(self, recording_id: str) -> None:
        next_recording_id = str(recording_id)
        switched_recording = bool(
            self._page6_current_recording_id
            and self._page6_current_recording_id != next_recording_id
        )
        if switched_recording:
            # Event spans belong to one recording. Do not leave the previous
            # recording's events painted while the new video is loading.
            self._applied_analysis_source_overlay = None
            self.page6_timeline.clear_events()
            self._page6_events = ()
            self._page6_gaze_samples = []
            self._rebuild_page6_gaze_index()
            self.page6_gaze_status.setText("Gaze Event: —")
            self.page6_frame_canvas.clear_overlay()
            # The new recording's event stream (review run or overlay) is
            # requested by the bootstrap right after this; say so instead of
            # leaving silently blank lanes.
            self._set_page6_timeline_event_status("事件加载中…")
        self._page6_current_recording_id = next_recording_id
        self._event_run_id = self._event_run_by_recording.get(next_recording_id)
        self._refresh_expected_events_context(next_recording_id, self._event_run_id)
        self.library.set_current_recording(next_recording_id)
        # Restore this recording's cached catalog whenever one exists — the
        # cold-start snapshot seeds caches before the page has selected a
        # recording, so the first selection must apply them, not just a real
        # A → B switch.  Without a cache on an actual switch, clear the slot
        # so no stale run can leak into the new recording (runs whose DTOs
        # lack provenance would otherwise survive the rebuild filter).  A
        # fresh catalog read is requested separately by the bootstrap right
        # after the switch.
        cached_runs = self._event_run_options_by_recording.get(next_recording_id)
        if cached_runs is not None or switched_recording:
            self.library.set_event_run_options(
                cached_runs if cached_runs is not None else (),
                self._event_run_id,
                catalog_failed=(
                    self._event_run_catalog_state_by_recording.get(next_recording_id)
                    == "failed"
                ),
            )
        self.library.set_selected_event_run_id(self._event_run_id)
        self._sync_page6_event_combo_options(self._event_run_id)
        self._sync_page6_source_options()
        self.page6_timeline.set_current_recording(next_recording_id)
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_current_recording(next_recording_id)
        self.page6_recording_combo.blockSignals(True)
        combo_index = self.page6_recording_combo.findData(str(recording_id))
        if combo_index >= 0:
            self.page6_recording_combo.setCurrentIndex(combo_index)
        self.page6_recording_combo.blockSignals(False)

    def _sync_page6_recording_rows(self) -> None:
        current = self.page6_recording_list.currentRow()
        for index in range(self.page6_recording_list.count()):
            item = self.page6_recording_list.item(index)
            row = self.page6_recording_list.itemWidget(item)
            if isinstance(row, _Page6RecordingRow):
                row.set_active(index == current)

    def _on_page6_seek_moved(self, _value: int) -> None:
        self.page6_timeline.set_playhead(self.page6_seek_slider.value())
        self._follow_page6_timeline_playhead()

    def _emit_page6_seek(self) -> None:
        self.seek_frame_requested.emit(self.page6_seek_slider.value())

    def _on_page6_timeline_seek(self, frame_idx: int) -> None:
        self.page6_seek_slider.setValue(frame_idx)
        self.seek_frame_requested.emit(frame_idx)
        self._sync_page6_timeline_visible_window()

    def _sync_page6_timeline_visible_window(self, *_args: object) -> None:
        """Keep the AOI ruler and cursor tag aligned with the live scroll viewport."""
        scroll = getattr(self, "page6_timeline_scroll", None)
        board = getattr(self, "page6_timeline", None)
        content = getattr(self, "page6_timeline_content", None)
        if scroll is None or board is None or content is None:
            return
        scroll_x = scroll.horizontalScrollBar().value()
        viewport_width = scroll.viewport().width()
        labels = getattr(self, "page6_timeline_labels", None)
        if labels is not None:
            labels.LANE_ROW_HEIGHT = int(getattr(board, "LANE_ROW_HEIGHT", 22))
            labels.setFixedSize(_Page6TimelineCanvas.TRACK_LABEL_WIDTH, board.height())
        content.setFixedHeight(content.ruler.height() + board.height())
        board.setProperty("page5Golden", True)
        board.set_visible_window(scroll_x, viewport_width)
        ruler = content.ruler
        ruler.setProperty("page5Golden", True)
        ruler.set_visible_window(scroll_x, viewport_width)
        ruler.update_playhead(getattr(board, "playhead_us", None))
        self._update_page6_timeline_range()

    def _follow_page6_timeline_playhead(self) -> None:
        """Keep the shared AOI board's playhead in view during playback."""
        scroll = getattr(self, "page6_timeline_scroll", None)
        board = getattr(self, "page6_timeline", None)
        if scroll is None or board is None:
            return
        x_for_frame = getattr(board, "x_for_frame", None)
        if not callable(x_for_frame):
            # Review intentionally replaces the Define board with its compact
            # canvas and does not use the horizontally scrolling composition.
            return
        scroll.follow_x(x_for_frame(getattr(board, "_playhead", 0)))
        self._sync_page6_timeline_visible_window()

    def _zoom_page6_timeline(self, factor: float) -> None:
        """Zoom the visible time span while keeping the current frame in view."""
        # Review adds its own slider and owns its zoom interaction.
        if hasattr(self, "timeline_zoom_slider"):
            return
        board = getattr(self, "page6_timeline", None)
        if board is None or not board.zoom_viewport(float(factor)):
            return
        self._follow_page6_timeline_playhead()
        self._sync_page6_timeline_visible_window()

    def _build_reference_card(self) -> QFrame:
        card = self._card("aoiReferenceCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self._card_title("1. Reference objects", "Upload one or more reference images that contain only the target object."))
        upload = QFrame()
        upload.setObjectName("aoiUploadZone")
        upload_layout = QVBoxLayout(upload)
        upload_layout.setContentsMargins(12, 14, 12, 14)
        upload_layout.setSpacing(4)
        icon = QLabel("⇧")
        icon.setObjectName("aoiUploadIcon")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        upload_layout.addWidget(icon)
        upload_layout.addWidget(self._center_label("Drag & drop reference images here", "aoiUploadTitle"))
        upload_layout.addWidget(self._center_label("or", "aoiUploadHint"))
        self.upload_reference_btn = QPushButton("Browse files")
        self.upload_reference_btn.setObjectName("aoiBrowseReferenceButton")
        self.upload_reference_btn.setAccessibleName("Browse reference-object images")
        self.upload_reference_btn.clicked.connect(self.reference_upload_requested.emit)
        upload_layout.addWidget(self.upload_reference_btn, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(upload)
        title = QLabel("Reference image list (0)")
        title.setObjectName("aoiSubsectionLabel")
        layout.addWidget(title)
        self.reference_empty = QLabel("No reference images added yet.")
        self.reference_empty.setObjectName("aoiEmptyState")
        self.reference_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reference_empty.setMinimumHeight(82)
        layout.addWidget(self.reference_empty)
        bottom = QHBoxLayout()
        self.add_reference_btn = QPushButton("＋ Add reference object")
        self.add_reference_btn.setObjectName("aoiAddReferenceButton")
        self.add_reference_btn.clicked.connect(self.reference_upload_requested.emit)
        bottom.addWidget(self.add_reference_btn)
        max_images = QLabel("Max 20 images")
        max_images.setObjectName("aoiMutedText")
        bottom.addWidget(max_images)
        bottom.addStretch()
        layout.addLayout(bottom)
        return card

    def _build_matching_card(self) -> QFrame:
        card = self._card("aoiMatchingCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self._card_title("2. Matching settings", "Configure matching before a supported detector is connected."))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        self.range_combo = QComboBox()
        self.range_combo.addItems(["Entire recording", "Selected time range"])
        self.start_time = QLineEdit("Unavailable")
        self.end_time = QLineEdit("Unavailable")
        self.start_time.setReadOnly(True)
        self.end_time.setReadOnly(True)
        self.model_combo = QComboBox()
        self.model_combo.addItem("YOLO detector unavailable")
        self.model_combo.setEnabled(False)
        self.confidence_spin = QDoubleSpinBox()
        self.confidence_spin.setRange(0.0, 1.0)
        self.confidence_spin.setSingleStep(0.05)
        self.confidence_spin.setValue(0.40)
        self.iou_spin = QDoubleSpinBox()
        self.iou_spin.setRange(0.0, 1.0)
        self.iou_spin.setSingleStep(0.05)
        self.iou_spin.setValue(0.50)
        self.max_detections_spin = QSpinBox()
        self.max_detections_spin.setRange(1, 999)
        self.max_detections_spin.setValue(100)
        for col, (label, widget) in enumerate((
            ("Matching range", self.range_combo), ("Start time", self.start_time),
            ("End time", self.end_time), ("Detection model", self.model_combo),
            ("Default min confidence", self.confidence_spin), ("NMS IoU threshold", self.iou_spin),
            ("Max detections per frame", self.max_detections_spin),
        )):
            row = 0 if col < 4 else 2
            column = col if col < 4 else col - 4
            grid.addWidget(self._field_label(label), row, column)
            grid.addWidget(widget, row + 1, column)
        layout.addLayout(grid)
        track_row = QHBoxLayout()
        self.track_toggle = ToggleSwitch()
        self.track_toggle.setObjectName("aoiTrackToggle")
        self.track_toggle.setChecked(True)
        self.track_toggle.setAccessibleName("Track objects across frames")
        track_row.addWidget(self.track_toggle)
        track_row.addWidget(QLabel("Track objects across frames", objectName="aoiToggleLabel"))
        track_row.addStretch()
        layout.addLayout(track_row)
        advanced = QToolButton()
        advanced.setObjectName("aoiAdvancedOptions")
        advanced.setText("Advanced options                                      ⌄")
        advanced.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        advanced.setEnabled(False)
        layout.addWidget(advanced)
        return card

    def _build_run_matching_card(self) -> QFrame:
        card = self._card("aoiRunMatchingCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        layout.addWidget(self._card_title("3. Run matching", "Run YOLO detection on the selected video using the reference objects."))
        action = QHBoxLayout()
        self.run_matching_btn = QPushButton("▶  Run reference-object matching")
        self.run_matching_btn.setObjectName("aoiRunMatchingButton")
        self.run_matching_btn.setEnabled(False)
        self.run_matching_btn.setToolTip("YOLO detection is not available in this build.")
        action.addWidget(self.run_matching_btn)
        reserved = QLabel("Reserved")
        reserved.setObjectName("aoiReservedPill")
        action.addWidget(reserved)
        action.addStretch()
        layout.addLayout(action)
        self.matching_status = QLabel("Status:  Unavailable\nYOLO detection is not available in this build.")
        self.matching_status.setObjectName("aoiUnavailableStatus")
        layout.addWidget(self.matching_status)
        return card

    def _build_reference_help(self) -> QFrame:
        card = QFrame()
        card.setObjectName("aoiReferenceHelp")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        title = QLabel("ⓘ  About reference-object matching")
        title.setObjectName("aoiHelpTitle")
        layout.addWidget(title)
        for text in (
            "• Upload reference images containing only the target object.",
            "• A supported YOLO model will find the object in the selected video.",
            "• Results will be added to the AOI library with traceable provenance.",
            "• You can review and refine matches in the AOI library.",
        ):
            layout.addWidget(QLabel(text, objectName="aoiHelpText"))
        return card

    def _build_frame_editor_card(self) -> QFrame:
        card = self._card("aoiFrameEditorCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.frame_status_badge = QLabel("Paused")
        self.frame_status_badge.setObjectName("aoiFrameStatusBadge")
        self.frame_error_lbl = QLabel("")
        self.frame_error_lbl.setObjectName("aoiFrameError")
        self.frame_error_lbl.setWordWrap(True)
        self.frame_error_lbl.hide()
        layout.addWidget(self.frame_error_lbl)
        self.frame_sam_status_lbl = QLabel("SAM2 未初始化 · 进入页面时后台加载")
        self.frame_sam_status_lbl.setObjectName("aoiSamRuntimeStatus")
        self.frame_sam_status_lbl.setWordWrap(True)
        layout.addWidget(self.frame_sam_status_lbl)
        # SAM inference is a blocking user action, but its progress belongs in
        # a separate transient dialog so it never pushes the video viewport
        # or covers the frame controls inside the editor card.
        self.sam_progress_dialog = QProgressDialog(
            "",
            "Cancel SAM2",
            0,
            100,
            self,
        )
        self.sam_progress_dialog.setObjectName("aoiSamProgressDialog")
        self.sam_progress_dialog.setWindowTitle("SAM2 segmentation")
        self.sam_progress_dialog.setWindowModality(Qt.WindowModality.NonModal)
        self.sam_progress_dialog.setModal(False)
        self.sam_progress_dialog.setMinimumDuration(0)
        self.sam_progress_dialog.setAutoClose(False)
        self.sam_progress_dialog.setAutoReset(False)
        self.sam_progress_dialog.setMinimumWidth(480)
        self.sam_progress_label = QLabel(
            "SAM2 is segmenting the paused frame.\n"
            "Please wait, or cancel this request to return to SAM editing."
        )
        self.sam_progress_label.setWordWrap(True)
        self.sam_progress_label.setMinimumHeight(46)
        self.sam_progress_dialog.setLabel(self.sam_progress_label)
        self.sam_progress_bar = QProgressBar()
        self.sam_progress_bar.setTextVisible(True)
        self.sam_progress_bar.setFormat("%p%")
        self.sam_progress_dialog.setBar(self.sam_progress_bar)
        self.sam_progress_dialog.canceled.connect(self.sam_cancel_requested.emit)
        # QProgressDialog starts a delayed auto-show timer while its custom
        # label/bar are being installed.  ``hide()`` only masks it briefly;
        # ``reset()`` cancels that timer so an idle, eagerly-created AOI page
        # cannot show a SAM2 popup on application startup.
        self.sam_progress_dialog.reset()
        self.frame_canvas = AoiFrameCanvas()
        self._video_available = False
        self._sam_locked = False
        self.frame_canvas.setMaximumHeight(420)

        self.frame_video_player_panel = UnifiedVideoPlayerPanel("Scene video · AOI editor")
        self.frame_video_player_panel.set_status_widget(self.frame_status_badge)
        self.frame_video_player_panel.set_viewport(self.frame_canvas)
        self.frame_video_controls = QWidget()
        self.frame_video_controls.setObjectName("aoiFrameVideoControls")
        controls_layout = QVBoxLayout(self.frame_video_controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(8)
        controls_layout.addWidget(self.frame_error_lbl)
        controls_layout.addWidget(self.frame_sam_status_lbl)

        meta = QHBoxLayout()
        self.frame_index_spin = QSpinBox()
        self.frame_index_spin.setRange(0, 0)
        self.frame_index_spin.setEnabled(False)
        self.frame_index_spin.valueChanged.connect(self.seek_frame_requested.emit)
        self.frame_fps_lbl = QLabel("FPS: —")
        self.frame_time_lbl = QLabel("Time: —")
        self.frame_current_time_lbl = QLabel("00:00.000")
        self.frame_total_time_lbl = QLabel("00:00.000")
        self.frame_source_lbl = QLabel("Video: unavailable")
        meta.addWidget(QLabel("Frame"))
        meta.addWidget(self.frame_index_spin)
        meta.addWidget(self.frame_fps_lbl)
        meta.addWidget(self.frame_time_lbl)
        meta.addWidget(QLabel("/"))
        meta.addWidget(self.frame_total_time_lbl)
        meta.addWidget(self.frame_source_lbl, 1)
        controls_layout.addLayout(meta)

        self.frame_timeline = QSlider(Qt.Orientation.Horizontal)
        self.frame_timeline.setObjectName("aoiFrameTimeline")
        self.frame_timeline.setRange(0, 0)
        self.frame_timeline.setValue(0)
        self.frame_timeline.setEnabled(False)
        self.frame_timeline.setAccessibleName("AOI scene video timeline")
        # Scrubbing is debounced so a long drag does not start one FFmpeg
        # decode thread per mouse-move, while still seeking before release.
        self._timeline_seek_timer = QTimer(self)
        self._timeline_seek_timer.setSingleShot(True)
        self._timeline_seek_timer.setInterval(50)
        self._timeline_seek_timer.timeout.connect(self._emit_timeline_seek)
        self.frame_timeline.sliderMoved.connect(self._schedule_timeline_seek)
        self.frame_timeline.sliderReleased.connect(self._emit_timeline_seek)
        controls_layout.addWidget(self.frame_timeline)

        playback = QHBoxLayout()
        self.frame_play_btn = QPushButton("Play")
        self.frame_play_btn.setObjectName("aoiFramePlayButton")
        set_playback_icon(
            self.frame_play_btn,
            "play",
            primary=True,
            text="Play",
            icon_size=14,
        )
        self.frame_play_btn.clicked.connect(self._toggle_frame_editor_playback)
        self.frame_pause_btn = QPushButton("Pause")
        self.frame_pause_btn.setObjectName("aoiFramePauseButton")
        set_playback_icon(
            self.frame_pause_btn,
            "pause",
            primary=True,
            text="Pause",
            icon_size=14,
        )
        self.frame_pause_btn.clicked.connect(self.pause_requested.emit)
        self.frame_pause_btn.hide()
        self.frame_prev_btn = QPushButton("Frame")
        self.frame_prev_btn.setObjectName("aoiFramePreviousButton")
        set_playback_icon(
            self.frame_prev_btn,
            "previous_frame",
            text="Frame",
            icon_size=14,
        )
        self.frame_prev_btn.setAccessibleName("Previous frame")
        self.frame_prev_btn.clicked.connect(lambda: self.step_frames_requested.emit(-1))
        self.frame_next_btn = QPushButton("Frame")
        self.frame_next_btn.setObjectName("aoiFrameNextButton")
        set_playback_icon(
            self.frame_next_btn,
            "next_frame",
            text="Frame",
            icon_size=14,
        )
        self.frame_next_btn.setAccessibleName("Next frame")
        self.frame_next_btn.clicked.connect(lambda: self.step_frames_requested.emit(1))
        self.frame_jump_start_btn = QToolButton()
        self.frame_jump_start_btn.setObjectName("aoiFramePlaybackTool")
        set_playback_icon(self.frame_jump_start_btn, "first_frame")
        self.frame_jump_start_btn.setFixedSize(30, 28)
        self.frame_jump_start_btn.setToolTip("跳到开头")
        self.frame_jump_start_btn.setAccessibleName("跳到开头")
        self.frame_jump_start_btn.clicked.connect(lambda: self.seek_frame_requested.emit(0))
        self.frame_jump_end_btn = QToolButton()
        self.frame_jump_end_btn.setObjectName("aoiFramePlaybackTool")
        set_playback_icon(self.frame_jump_end_btn, "last_frame")
        self.frame_jump_end_btn.setFixedSize(30, 28)
        self.frame_jump_end_btn.setToolTip("跳到结尾")
        self.frame_jump_end_btn.setAccessibleName("跳到结尾")
        self.frame_jump_end_btn.clicked.connect(
            lambda: self.seek_frame_requested.emit(max(0, self.frame_index_spin.maximum()))
        )
        for button in (
            self.frame_jump_start_btn,
            self.frame_prev_btn,
            self.frame_play_btn,
            self.frame_next_btn,
            self.frame_jump_end_btn,
        ):
            button.setEnabled(False)
        self.frame_rate_combo = QComboBox()
        self.frame_rate_combo.addItems(QUARTER_STEP_RATE_ITEMS)
        self.frame_rate_combo.setCurrentIndex(2)
        self.frame_rate_combo.currentIndexChanged.connect(
            lambda index: self.playback_rate_changed.emit((0.25, 0.5, 1.0, 2.0)[index])
        )
        playback.addWidget(self.frame_jump_start_btn)
        playback.addWidget(self.frame_prev_btn)
        playback.addWidget(self.frame_play_btn)
        playback.addWidget(self.frame_next_btn)
        playback.addWidget(self.frame_jump_end_btn)
        playback.addStretch()
        playback.addWidget(QLabel("Playback rate"))
        playback.addWidget(self.frame_rate_combo)
        controls_layout.addLayout(playback)

        self.frame_tools: list[QPushButton] = []  # retained for compatibility; obsolete polygon/box tools are removed
        self.new_frame_aoi_btn = QPushButton("＋  New AOI on paused frame")
        self.new_frame_aoi_btn.setObjectName("aoiNewFrameButton")
        self.new_frame_aoi_btn.clicked.connect(self._request_new_frame_aoi)
        self.sam_mode_btn = QPushButton("◎  Enable SAM prompt")
        self.sam_mode_btn.setCheckable(True)
        self.sam_mode_btn.setObjectName("aoiSamModeButton")
        self.sam_mode_btn.clicked.connect(self._sam_mode_toggled)
        self.undo_point_btn = QPushButton("Undo point")
        self.undo_point_btn.setObjectName("aoiUndoPointButton")
        self.undo_point_btn.clicked.connect(self.undo_point_requested.emit)
        self.clear_points_btn = QPushButton("Clear points")
        self.clear_points_btn.setObjectName("aoiClearPointsButton")
        self.clear_points_btn.clicked.connect(self.clear_points_requested.emit)
        self.save_aoi_btn = QPushButton("Save AOI")
        self.save_aoi_btn.setObjectName("aoiSaveButton")
        self.save_aoi_btn.clicked.connect(self._open_save_dialog)
        self.save_tracking_anchor_button = QPushButton("Save mapping anchor")
        self.save_tracking_anchor_button.setObjectName("aoiSaveTrackingAnchorButton")
        self.save_tracking_anchor_button.setToolTip(
            "Save the current SAM mask as a recording-local mapping anchor."
        )
        self.save_tracking_anchor_button.clicked.connect(self._emit_tracking_anchor)
        self.open_tracking_button = QPushButton("Open Run monitor")
        self.open_tracking_button.setObjectName("aoiOpenTrackingButton")
        self.open_tracking_button.setToolTip("Open Run monitor to configure and start AOI mapping.")
        self.open_tracking_button.clicked.connect(self.track_full_video_requested.emit)
        self.new_frame_aoi_btn.setEnabled(False)
        self.sam_mode_btn.setEnabled(False)
        self.undo_point_btn.setEnabled(False)
        self.clear_points_btn.setEnabled(False)
        self.save_aoi_btn.setEnabled(False)
        self.save_tracking_anchor_button.setEnabled(False)
        self.save_tracking_anchor_button.hide()
        action_widget = QWidget()
        self.frame_action_widget = action_widget
        action_widget.setObjectName("aoiFrameActions")
        action_layout = QHBoxLayout(action_widget)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(8)
        for widget in (
            self.new_frame_aoi_btn,
            self.sam_mode_btn,
            self.undo_point_btn,
            self.clear_points_btn,
            self.save_aoi_btn,
            self.save_tracking_anchor_button,
        ):
            action_layout.addWidget(widget)
        action_layout.addStretch()
        action_layout.addWidget(self.open_tracking_button)
        controls_layout.addWidget(action_widget)
        self.frame_video_player_panel.set_controls_widget(self.frame_video_controls)
        layout.addWidget(self.frame_video_player_panel, 1)
        card.setMinimumHeight(440)
        self.frame_canvas.point_clicked.connect(self.sam_point_requested.emit)
        self._set_frame_editing_enabled(False)
        return card

    def _build_tracking_anchor_bar(self) -> QWidget:
        """Build the always-visible entry point for existing AOI anchors."""
        bar = QFrame()
        bar.setObjectName("aoiTrackingAnchorBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        layout.addWidget(QLabel("Recording-local anchor"))
        self.tracking_anchor_aoi_combo = QComboBox()
        self.tracking_anchor_aoi_combo.setObjectName("aoiTrackingAnchorSelector")
        self.tracking_anchor_aoi_combo.addItem("Select an existing AOI…", None)
        self.tracking_anchor_aoi_combo.setMinimumWidth(220)
        self.tracking_anchor_aoi_combo.currentIndexChanged.connect(
            lambda _index: self._update_tracking_anchor_definition_action()
        )
        layout.addWidget(self.tracking_anchor_aoi_combo)
        self.define_tracking_anchor_button = QPushButton("Define local anchor")
        self.define_tracking_anchor_button.setObjectName("aoiDefineTrackingAnchorButton")
        self.define_tracking_anchor_button.setToolTip(
            "Choose an existing AOI and define its anchor on the current recording frame."
        )
        self.define_tracking_anchor_button.clicked.connect(self._emit_define_tracking_anchor)
        self.define_tracking_anchor_button.setEnabled(False)
        layout.addWidget(self.define_tracking_anchor_button)
        self.tracking_anchor_hint = QLabel(
            "Same-recording AOI references are initialized automatically during mapping preflight."
        )
        self.tracking_anchor_hint.setObjectName("aoiTrackingAnchorHint")
        self.tracking_anchor_hint.setWordWrap(True)
        layout.addWidget(self.tracking_anchor_hint, 1)
        return bar

    def set_aois(self, aois: Sequence[Any]) -> None:
        """Render active list of AOI definitions from backend."""
        items = tuple(aois)
        self.library.set_aois(items)
        self._legacy_library.set_aois(items)
        self.page6_timeline.set_aois(items)
        current = self.tracking_anchor_aoi_combo.currentData()
        self.tracking_anchor_aoi_combo.blockSignals(True)
        self.tracking_anchor_aoi_combo.clear()
        self.tracking_anchor_aoi_combo.addItem("Select an existing AOI…", None)
        for aoi in items:
            aoi_id = str(getattr(aoi, "aoi_id", ""))
            if not aoi_id:
                continue
            name = str(getattr(aoi, "name", aoi_id))
            self.tracking_anchor_aoi_combo.addItem(f"{name} ({aoi_id})", aoi_id)
        if current:
            index = self.tracking_anchor_aoi_combo.findData(current)
            if index >= 0:
                self.tracking_anchor_aoi_combo.setCurrentIndex(index)
        self.tracking_anchor_aoi_combo.blockSignals(False)
        self._update_tracking_anchor_definition_action()
        self._update_run_gating()

    def _update_run_gating(self) -> None:
        """Gate the batch run on AOI Library coverage of the run-row selection.

        The old gate coupled the button to the left panel's current recording
        and its resource preflight; the batch run validates per recording and
        reports partial failures, so coverage here is the run condition.
        """
        if hasattr(self, "library") and hasattr(self.library, "_update_run_gating"):
            self.library._update_run_gating()
            return
        match_btn = getattr(self, "match_btn", None) or getattr(getattr(self, "library", None), "match_btn", None)
        if match_btn is None:
            return
        selected = self.selected_recording_ids()
        covers = self.library.batch_selection_covers_library(selected) if hasattr(self, "library") else False
        if covers:
            match_btn.setRunEnabled(True)
        else:
            match_btn.setRunEnabled(
                False,
                "运行条件未满足：所选 recording 尚未被 AOI Library 覆盖。",
            )

    def enable_deferred_projection(self, enabled: bool = True) -> None:
        """Allow containers (like AnalysisWorkspace) to defer timeline work while hidden."""
        self._deferred_projection_enabled = bool(enabled)

    def flush_deferred_projection(self) -> None:
        """Immediately apply pending deferred timeline updates."""
        if getattr(self, "_pending_deferred_events_dirty", False):
            self._flush_deferred_events()

    def set_events(self, events: Sequence[Any], *, defer: bool = True) -> None:
        """Mirror the currently selected Event Detection result on Page6."""
        self._raw_page6_events = tuple(events)
        if self._analysis_overlay_source_id == "original_scene":
            self._page6_events = self._raw_page6_events
        if defer and getattr(self, "_deferred_projection_enabled", False) and not self.isVisible():
            self._pending_deferred_events_dirty = True
            return
        self._flush_deferred_events()

    def _flush_deferred_events(self) -> None:
        self._pending_deferred_events_dirty = False
        self.page6_timeline.set_events(
            self._page6_events,
            start_us=0,
            end_us=self._page6_duration_us,
        )
        if (
            self._analysis_overlay_source_id == "original_scene"
            and self._expected_events_context is not None
        ):
            # The lanes just took the review-owned run's events; publish a
            # truthful empty state instead of silent blank lanes.
            self._set_page6_timeline_event_status(
                "" if self._raw_page6_events else "该事件源暂无事件"
            )
        self._apply_page6_video_overlays()

    def set_gaze_samples(self, samples: Sequence[Any]) -> None:
        """Mirror the gaze stream used by Event Detection on the AOI video."""
        self._raw_page6_gaze_samples = list(samples)
        if self._analysis_overlay_source_id == "original_scene":
            self._page6_gaze_samples = list(self._raw_page6_gaze_samples)
        self._rebuild_page6_gaze_index()
        self.page6_gaze_status.setText(
            "Gaze Event: 有" if self._page6_gaze_samples else "Gaze Event: 无"
        )
        self._apply_page6_video_overlays()

    def set_analysis_source_overlay(
        self,
        source_id: str | None,
        gaze_samples: Sequence[Any] | None = None,
        events: Sequence[Any] | None = None,
    ) -> None:
        """Apply source-specific overlay rows supplied by the application port.

        External overlays are fixation-level mapped rows and projected event
        spans from the immutable Sync artifact.  ``gaze_samples`` and
        ``events`` may arrive independently; passing ``None`` preserves the
        already loaded half so source/context and gaze workers can merge
        without waiting for one another.  The page never reads artifact
        files; on returning to ``original_scene`` it restores the raw Event
        Detection stream held by ``set_events``/``set_gaze_samples``.
        """
        normalized_source_id = str(source_id or "original_scene")
        normalized_gaze_samples = (
            tuple(gaze_samples) if gaze_samples is not None else None
        )
        normalized_events = tuple(events) if events is not None else None
        current_source = getattr(self, "_page6_source", None)
        current_source_id = str(
            getattr(current_source, "analysis_source_id", "original_scene")
            or "original_scene"
        )
        if current_source is None or current_source_id != normalized_source_id:
            # Do not paint rows in the previous pixel space.  ``set_source``
            # will replay this exact DTO tuple after the matching descriptor
            # has arrived; a later source generation can safely replace it.
            previous = self._pending_analysis_source_overlay
            previous_gaze = previous[1] if previous and previous[0] == normalized_source_id else None
            previous_events = previous[2] if previous and previous[0] == normalized_source_id else None
            if previous is not None and previous[0] != normalized_source_id:
                _log_overlay_event(
                    "aoi_page.analysis_source_overlay_pending_dropped",
                    dropped_source_id=previous[0],
                    incoming_source_id=normalized_source_id,
                )
            self._pending_analysis_source_overlay = (
                normalized_source_id,
                normalized_gaze_samples if normalized_gaze_samples is not None else previous_gaze,
                normalized_events if normalized_events is not None else previous_events,
            )
            _log_overlay_event(
                "aoi_page.analysis_source_overlay_deferred",
                incoming_source_id=normalized_source_id,
                current_source_id=current_source_id if current_source is not None else None,
                current_source_present=current_source is not None,
                gaze_count=_overlay_len(normalized_gaze_samples),
                event_count=_overlay_len(normalized_events),
            )
            return
        dropped_pending = self._pending_analysis_source_overlay
        if dropped_pending is not None and dropped_pending[0] != normalized_source_id:
            _log_overlay_event(
                "aoi_page.analysis_source_overlay_pending_dropped",
                dropped_source_id=dropped_pending[0],
                incoming_source_id=normalized_source_id,
            )
        self._pending_analysis_source_overlay = None
        self._pending_analysis_source_overlay = None
        self._analysis_overlay_source_id = normalized_source_id
        if normalized_source_id.startswith("sync:") or str(getattr(current_source, "analysis_source_kind", "") or "") == "synced_external":
            # Source-level external data: the immutable overlay owns the
            # swim lanes; a concurrently selected review run must not
            # overwrite them.
            self._expected_events_context = None
            if normalized_gaze_samples is not None:
                self._page6_gaze_samples = list(normalized_gaze_samples)
            if normalized_events is not None:
                self._page6_events = normalized_events
            self._applied_analysis_source_overlay = (
                normalized_source_id,
                getattr(current_source, "recording_id", None),
                tuple(self._page6_gaze_samples),
                tuple(self._page6_events),
            )
        else:
            self._page6_gaze_samples = list(self._raw_page6_gaze_samples)
            self._page6_events = tuple(self._raw_page6_events)
            self._refresh_expected_events_context()
            # Back on the original scene the review-owned run's events own
            # the lanes again; drop a stale overlay loading note.
            self._set_page6_timeline_event_status(
                "" if self._page6_events else "事件加载中…"
            )
        _log_overlay_event(
            "aoi_page.analysis_source_overlay_applied",
            source_id=normalized_source_id,
            gaze_count=_overlay_len(self._page6_gaze_samples),
            event_count=_overlay_len(self._page6_events),
        )
        self._rebuild_page6_gaze_index()
        self.page6_gaze_status.setText(
            "Gaze Event: 有" if self._page6_gaze_samples else "Gaze Event: 无"
        )
        self.page6_timeline.set_events(
            self._page6_events,
            start_us=0,
            end_us=self._page6_duration_us,
        )
        if normalized_source_id.startswith("sync:") or str(getattr(current_source, "analysis_source_kind", "") or "") == "synced_external":
            self._set_page6_timeline_event_status(
                "" if self._page6_events else "该数据源暂无事件投影"
            )
        self._apply_page6_video_overlays()

    def set_library_asset_root(self, root: str | Any | None) -> None:
        """Point the library preview resolver at the active project folder."""
        self.library.set_asset_root(root)
        self._legacy_library.set_asset_root(root)

    @staticmethod
    def _normalize_mapping_run_ids(value: Any) -> tuple[str, ...]:
        """Normalize run identities supplied by different application ports."""
        if value is None:
            return ()
        if isinstance(value, (str, int)):
            values = (value,)
        else:
            try:
                values = tuple(value)
            except TypeError:
                values = (value,)

        run_ids: list[str] = []
        for item in values:
            if isinstance(item, (str, int)):
                run_id = str(item).strip()
            else:
                run_id = str(
                    getattr(item, "run_id", None)
                    or getattr(item, "mapping_run_id", None)
                    or getattr(item, "id", "")
                ).strip()
            if run_id and run_id not in run_ids:
                run_ids.append(run_id)
        return tuple(run_ids)

    def set_mapping_runs_by_recording(self, mapping_runs: Any) -> None:
        """Set persisted mapping identities used by the left recording list.

        The method intentionally accepts a small mapping-like payload instead
        of a V01-specific DTO so future backends can publish the same UI
        contract without importing their storage models into this page.
        """
        normalized: dict[str, tuple[str, ...]] = {}
        items = mapping_runs.items() if hasattr(mapping_runs, "items") else ()
        for recording_id, run_ids in items:
            key = str(recording_id or "").strip()
            if key:
                normalized[key] = self._normalize_mapping_run_ids(run_ids)
        self._mapping_runs_by_recording = normalized
        self.set_mapping_availability_state(
            MappingAvailabilityState.READY
            if any(normalized.values())
            else MappingAvailabilityState.NO_MAPPING
        )
        if self.has_mapping_for_review():
            self._set_mapping_review_gate_message("")
        if self._recording_choices:
            self._populate_page6_recordings(
                self._recording_choices,
                self._page6_current_recording_id,
            )
        self._sync_page6_source_options()

    def set_mapping_runs(self, recording_id: str, run_ids: Any) -> None:
        """Add or replace mapping identities for one recording."""
        key = str(recording_id or "").strip()
        if not key:
            return
        self._mapping_runs_by_recording[key] = self._normalize_mapping_run_ids(run_ids)
        self.set_mapping_availability_state(
            MappingAvailabilityState.READY
            if any(self._mapping_runs_by_recording.values())
            else MappingAvailabilityState.NO_MAPPING
        )
        if self.has_mapping_for_review():
            self._set_mapping_review_gate_message("")
        if self._recording_choices:
            self._populate_page6_recordings(
                self._recording_choices,
                self._page6_current_recording_id,
            )
        self._sync_page6_source_options()

    def mapping_runs_for_recording(self, recording_id: str) -> tuple[str, ...]:
        """Expose the current mapping registry to page integrations/tests."""
        return self._mapping_runs_by_recording.get(str(recording_id or ""), ())

    def set_analysis_sources_by_recording(self, sources_by_recording: Any) -> None:
        """Render the shared post-Sync source selector on Page6 cards.

        Source views are application DTOs.  The page only renders their label
        and emits a source id; persistence/resolution remains in bootstrap.
        AOI Review inherits this surface, so it receives the exact same
        selector without creating a second navigation or row implementation.
        """
        items = (
            sources_by_recording.items()
            if hasattr(sources_by_recording, "items")
            else ()
        )
        self._analysis_sources_by_recording = {
            str(recording_id): tuple(sources or ())
            for recording_id, sources in items
            if str(recording_id or "").strip()
        }
        self.library.set_analysis_sources_by_recording(
            self._analysis_sources_by_recording
        )
        if self._recording_choices:
            self._populate_page6_recordings(
                self._recording_choices,
                self._page6_current_recording_id,
            )
        self._sync_page6_source_options()

    def set_recordings(self, recordings: Sequence[Any]) -> None:
        """Populate the shared recording selector without changing the AOI library."""
        choices = tuple(recordings)
        self._recording_choices = choices
        self._recording_label_by_id = {
            str(getattr(recording, "recording_id", "") or ""): self._recording_display_label(recording)
            for recording in choices
            if str(getattr(recording, "recording_id", "") or "")
        }
        if hasattr(self, "library"):
            self.library.set_recording_label_by_id(dict(self._recording_label_by_id))
        current = self.recording_combo.currentData()
        self.recording_combo.blockSignals(True)
        self.recording_combo.clear()
        for recording in choices:
            recording_id = getattr(recording, "recording_id", "")
            label = self._recording_display_label(recording)
            available = getattr(recording, "video_available", True)
            if not available:
                label = f"{label}  (video unavailable)"
            self.recording_combo.addItem(f"●  {label}", recording_id)
            self.recording_combo.setItemData(
                self.recording_combo.count() - 1,
                recording_id,
                Qt.ItemDataRole.UserRole,
            )
        if current:
            index = self.recording_combo.findData(current)
            if index >= 0:
                self.recording_combo.setCurrentIndex(index)
        if self.recording_combo.count() == 0:
            self.recording_combo.addItem("●  Recording: no recording selected", None)
        self.recording_combo.setEnabled(bool(choices))
        self.recording_combo.blockSignals(False)
        self._populate_page6_recordings(choices, current)
        if (
            hasattr(self, "library")
            and hasattr(self.library, "match_btn")
            and isinstance(self.library.match_btn, RecordingBatchRunButton)
        ):
            # The left list's active recording is deliberately NOT a default
            # here: the run scope must come from an explicit panel selection.
            self.library.match_btn.set_recordings(
                choices,
                default_recording_id=None,
                preserve_selection=True,
            )
        self._update_tracking_anchor_definition_action()
        self._sync_page6_source_options()
        self._update_run_gating()

    def selected_recording_ids(self) -> tuple[str, ...]:
        """Return the current multi-recording selection for AOI Mapping."""
        if (
            hasattr(self, "library")
            and hasattr(self.library, "match_btn")
            and isinstance(self.library.match_btn, RecordingBatchRunButton)
        ):
            return tuple(self.library.match_btn.selected_recording_ids())
        if getattr(self, "_page6_current_recording_id", None):
            return (str(self._page6_current_recording_id),)
        return ()

    def set_selected_recording_ids(
        self,
        recording_ids: Sequence[str],
        *,
        emit_signal: bool = False,
    ) -> None:
        """Programmatically set the checked recording IDs for batch mapping."""
        if (
            hasattr(self, "library")
            and hasattr(self.library, "match_btn")
            and isinstance(self.library.match_btn, RecordingBatchRunButton)
        ):
            self.library.match_btn.set_selected_recording_ids(
                recording_ids,
                emit_signal=emit_signal,
            )
            self._update_run_gating()

    def set_project_context(
        self,
        project_id: str | None,
        project_name: str | None = None,
    ) -> None:
        """Inform the page about the current project identity."""
        self._project_id = str(project_id or "").strip() or None
        self._project_name = str(project_name or "").strip() or None
        if (
            hasattr(self, "library")
            and hasattr(self.library, "match_btn")
            and isinstance(self.library.match_btn, RecordingBatchRunButton)
        ):
            self.library.match_btn.set_project_id(self._project_id)
        self._sync_page6_source_options()

    def set_external_videos_by_recording(
        self,
        mapping: dict[str, bool],
    ) -> None:
        """Record external video availability discovered by backend."""
        self._external_videos_by_recording = dict(mapping or {})
        self._sync_page6_source_options()

    @staticmethod
    def _recording_display_label(recording: object) -> str:
        """Use the imported subject/file label instead of the raw recording key."""
        for attribute in (
            "display_label",
            "participant_id",
            "recording_label",
            "name",
            "subject_id",
            "file_name",
            "recording_id",
        ):
            value = str(getattr(recording, attribute, "") or "").strip()
            if value:
                return value
        return "—"

    def _populate_page6_recordings(
        self,
        choices: Sequence[Any],
        current_recording_id: str | None,
    ) -> None:
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_recordings(choices)
            self.recording_browser.set_analysis_sources_by_recording(
                self._analysis_sources_by_recording
            )
            self.recording_browser.set_mapping_runs_by_recording(
                self._mapping_runs_by_recording
            )
        self.page6_recording_combo.blockSignals(True)
        self.page6_recording_combo.clear()
        for recording in choices:
            rid = str(getattr(recording, "recording_id", ""))
            if not rid:
                continue
            label = self._recording_display_label(recording)
            self.page6_recording_combo.addItem(label, rid)
            self.page6_recording_combo.setItemData(
                self.page6_recording_combo.count() - 1,
                f"{label} · {rid}",
                Qt.ItemDataRole.ToolTipRole,
            )

        selected = str(current_recording_id or "")
        if not selected and hasattr(self, "recording_browser") and self.recording_browser.current_recording_id():
            selected = self.recording_browser.current_recording_id()
        if not selected and self.page6_recording_combo.count():
            selected = str(self.page6_recording_combo.itemData(0) or "")
        if selected:
            self._set_page6_recording_selection(selected)
        self.page6_recording_combo.blockSignals(False)

    def set_current_recording(self, recording_id: str | None) -> None:
        next_recording_id = str(recording_id) if recording_id else None
        current_recording_id = str(self._page6_current_recording_id or "") or None
        if next_recording_id != current_recording_id:
            self._playback_shadow_controller.restore()
        self.library.set_current_recording(recording_id)
        self._legacy_library.set_current_recording(recording_id)
        index = self.recording_combo.findData(recording_id)
        if index >= 0:
            self.recording_combo.blockSignals(True)
            self.recording_combo.setCurrentIndex(index)
            self.recording_combo.blockSignals(False)
        if recording_id:
            self._set_page6_recording_selection(str(recording_id))
        self._update_tracking_anchor_definition_action()

    def analysis_source_id_for_recording(
        self, recording_id: str | None = None
    ) -> str:
        """Return the currently displayed source pin for a recording card."""
        target = str(recording_id or self._page6_current_recording_id or "").strip()
        if not target:
            return "original_scene"

        if hasattr(self, "_selected_source_by_recording") and target in self._selected_source_by_recording:
            return str(self._selected_source_by_recording[target] or "original_scene")

        if (
            target == str(getattr(self, "_page6_current_recording_id", "") or "").strip()
            and hasattr(self, "page6_source_combo")
            and self.page6_source_combo.count() > 0
        ):
            combo_data = self.page6_source_combo.currentData()
            if isinstance(combo_data, dict) and combo_data.get("source_id"):
                return str(combo_data["source_id"])

        current_source = getattr(self, "_page6_source", None)
        if (
            current_source is not None
            and str(getattr(current_source, "recording_id", "") or "").strip() == target
        ):
            source_id = getattr(current_source, "analysis_source_id", None)
            if source_id:
                return str(source_id)

        sources = getattr(self, "_analysis_sources_by_recording", {}).get(target, ())
        for s in sources:
            if getattr(s, "selected", False):
                return str(getattr(s, "source_id", "") or "original_scene")

        recording_list = getattr(self, "page6_recording_list", None)
        if recording_list is not None:
            for index in range(recording_list.count()):
                item = recording_list.item(index)
                if str(item.data(Qt.ItemDataRole.UserRole) or "").strip() != target:
                    continue
                row = recording_list.itemWidget(item)
                selector = getattr(row, "analysis_source_selector", None)
                if selector is not None:
                    source_id = getattr(selector, "current_source_id", "")
                    if source_id:
                        return str(source_id)

        return "original_scene"

    def _open_save_dialog(self) -> None:
        dialog = AoiSaveDialog(self._recording_choices, self.recording_combo.currentData(), self)
        if dialog.exec() == dialog.DialogCode.Accepted:
            self.save_aoi_requested.emit(dialog.payload())

    def photo_dialog_context(self) -> tuple[tuple[Any, ...], str | None]:
        """Return recordings plus the current recording for the photo dialog."""
        current = self.recording_combo.currentData()
        return self._recording_choices, (str(current) if current else None)

    def _toggle_page6_playback(self) -> None:
        """Toggle the visible Page6 transport using the controller state."""
        if self._current_playback_state is PlaybackState.PLAYING:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    def _toggle_frame_editor_playback(self) -> None:
        """Toggle the frame editor's single central play/pause control."""
        if self._current_playback_state is PlaybackState.PLAYING:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    def _jump_page6_to_end(self) -> None:
        self.seek_frame_requested.emit(max(0, self.page6_seek_slider.maximum()))

    def _request_new_frame_aoi(self) -> None:
        """Pause the shared video before entering the controller's SAM flow."""
        self._set_definition_editor_mode("frame")
        if self._sam_editing:
            self.activate_sam_prompt()
            return
        if self._current_playback_state is PlaybackState.PLAYING:
            self.pause_requested.emit()
        self._set_new_frame_aoi_active(True)
        self.new_frame_aoi_requested.emit()
        # The bootstrap reports a failed start through its error signal and
        # leaves the editor in its prior state.  Do not leave Escape armed if
        # the controller could not enter the new-AOI workflow.
        if self._editor_state_name not in {"SAM_EDITING", "SEGMENTING"}:
            self._set_new_frame_aoi_active(False)
            self._set_definition_editor_mode("video")

    def _on_page6_repoint_requested(self) -> None:
        """Reset the active SAM draft or begin one from the paused frame."""
        if not self.page6_repoint_btn.isEnabled():
            return
        if self._editor_state_name in {"SAM_EDITING", "SEGMENTING"}:
            self.clear_points_requested.emit()
            if not self.sam_mode_btn.isChecked():
                self.activate_sam_prompt()
            return
        self._request_new_frame_aoi()

    def _set_new_frame_aoi_active(self, active: bool) -> None:
        self._new_frame_aoi_active = bool(active)
        application = QApplication.instance()
        if application is None:
            return
        if self._new_frame_aoi_active and not self._escape_filter_installed:
            application.installEventFilter(self)
            self._escape_filter_installed = True
        elif not self._new_frame_aoi_active and self._escape_filter_installed:
            application.removeEventFilter(self)
            self._escape_filter_installed = False

    def _is_page_owned_widget(self, widget: QWidget) -> bool:
        current: QObject | None = widget
        while current is not None:
            if current is self:
                return True
            current = current.parent()
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            self._new_frame_aoi_active
            and self.isVisible()
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
            and isinstance(watched, QWidget)
            and self._is_page_owned_widget(watched)
        ):
            # Let modal dialogs and popups handle their own Escape key.  The
            # application filter also sees focus in the non-modal SAM
            # progress dialog, where Escape must discard the pending draft.
            if QApplication.activeModalWidget() is not None:
                return False
            if QApplication.activePopupWidget() is not None:
                return False
            self._cancel_new_frame_aoi_on_escape()
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def _cancel_new_frame_aoi_on_escape(self) -> None:
        """Discard only a pending AOI started by the visible frame action."""
        if (
            not self._new_frame_aoi_active
            or self._editor_state_name not in {"SAM_EDITING", "SEGMENTING"}
        ):
            self._set_new_frame_aoi_active(False)
            return
        # Modal and popup checks live in eventFilter(), so those widgets keep
        # their native Escape behavior without consuming a page-level event.
        self._set_new_frame_aoi_active(False)
        self.cancel_new_frame_aoi_requested.emit()

    def activate_sam_prompt(self) -> None:
        """Activate paused-frame SAM clicks after the controller starts a new AOI."""
        if not self._sam_editing:
            return
        self.sam_mode_btn.setChecked(True)
        self._sam_mode_toggled(True)

    def _on_page6_overlay_toggled(self, _checked: bool = False) -> None:
        self._apply_page6_video_overlays()

    @staticmethod
    def _page6_event_label(event: Any) -> str:
        return {
            "fixation": "注视",
            "saccade": "扫视",
            "blink": "眨眼",
        }.get(str(getattr(event, "event_type", "")).strip().casefold(), str(getattr(event, "event_type", "")))

    @staticmethod
    def _page6_event_active(event: Any, frame_index: int, frame_time_ms: float) -> bool:
        start_frame = getattr(event, "start_frame", None)
        end_frame = getattr(event, "end_frame", None)
        if start_frame is not None and end_frame is not None:
            try:
                return int(start_frame) <= frame_index <= int(end_frame)
            except (TypeError, ValueError):
                pass

        start_ms = getattr(event, "start_time_ms", None)
        end_ms = getattr(event, "end_time_ms", None)
        if start_ms is None:
            start_ms = float(getattr(event, "start_us", 0.0) or 0.0) / 1000.0
        if end_ms is None:
            end_us = getattr(event, "end_us", None)
            if end_us is not None:
                end_ms = float(end_us or 0.0) / 1000.0
            else:
                end_ms = float(start_ms or 0.0) + float(getattr(event, "duration_ms", 0.0) or 0.0)
        try:
            return float(start_ms) <= frame_time_ms <= float(end_ms)
        except (TypeError, ValueError):
            return False

    def _page6_active_event_lookup(self) -> ActiveEventLookup:
        """Return the event lookup for the current events tuple.

        The events tuple is replaced as a whole, so identity plus length is
        enough to detect changes.  The cache holds a reference to the tuple
        rather than its id(), so a freed tuple's id cannot be reused by a new
        tuple and produce a stale hit.
        """
        events = self._page6_events
        cache = self._page6_active_event_cache
        if cache is None or cache[0] is not events or cache[1] != len(events):
            cache = (events, len(events), ActiveEventLookup(events))
            self._page6_active_event_cache = cache
        return cache[2]

    def _apply_page6_video_overlays(self, frame_time_us: int | None = None) -> None:
        """Keep AOI video overlays in sync with the current shared frame."""
        canvas = getattr(self, "page6_frame_canvas", None)
        if canvas is None:
            return
        show_gaze = self.page6_show_gaze_btn.isChecked()
        show_trail = self.page6_show_gaze_trail_btn.isChecked()
        canvas.set_show_gaze_trail(show_trail)
        canvas.set_overlay_options(
            show_mapping_mask=True,
            show_aoi_labels=True,
            show_gaze=show_gaze,
            show_events=True,
            mask_opacity=0.45,
        )
        frame = canvas.current_frame
        if frame is None:
            canvas.set_gaze_overlay(None, None)
            canvas.set_gaze_trail(())
            canvas.set_event_overlay(None)
            return

        if frame_time_us is None:
            if self._page6_frame_timeline is not None:
                frame_time_us = self._page6_frame_timeline.time_for_frame(frame.frame_index) or 0
            else:
                source = self._page6_source
                fps = float(getattr(source, "fps", 0.0) or 0.0)
                frame_time_us = round(frame.frame_index / fps * 1_000_000) if 0 < fps <= 480 else 0
        frame_time_ms = float(frame_time_us) / 1000.0

        if getattr(self, "_page6_gaze_index_dirty", False):
            self._rebuild_page6_gaze_index(force=True)
        timestamps = self._page6_gaze_index_timestamps
        indexed_samples = self._page6_gaze_index_samples
        nearest = None
        exact_action_frame_match = False
        source_id = str(getattr(self, "_analysis_overlay_source_id", "original_scene") or "original_scene")
        if source_id.startswith("sync:"):
            # External gaze coordinates are indexed by the exact action-video
            # frame.  Nearest-time matching can carry a fixation marker into
            # an adjacent saccade/unknown interval or across a zero-width
            # projected event boundary.
            nearest = self._page6_gaze_by_action_frame.get(int(frame.frame_index))
            if nearest is not None:
                exact_action_frame_match = True
        elif indexed_samples:
            index = bisect_left(timestamps, frame_time_ms)
            candidates: list[int] = []
            if index < len(indexed_samples):
                candidates.append(index)
            if index:
                candidates.append(index - 1)
            nearest = min(
                (indexed_samples[item] for item in candidates),
                key=lambda sample: abs(
                    float(getattr(sample, "timestamp_ms", 0.0)) - frame_time_ms
                ),
                default=None,
            )
        if (
            nearest is not None
            and not exact_action_frame_match
            and abs(float(getattr(nearest, "timestamp_ms", 0.0)) - frame_time_ms) > 60.0
        ):
            nearest = None

        if nearest is None or not (
            bool(getattr(nearest, "valid", True))
            or bool(getattr(nearest, "candidate_available", False))
        ):
            canvas.set_gaze_overlay(None, None)
        else:
            canvas.set_gaze_overlay(
                getattr(nearest, "x_px", None),
                getattr(nearest, "y_px", None),
                bool(getattr(nearest, "valid", True)),
                candidate_available=bool(
                    getattr(nearest, "candidate_available", False)
                    or (
                        getattr(nearest, "x_px", None) is not None
                        and getattr(nearest, "y_px", None) is not None
                    )
                ),
                mapping_valid=getattr(nearest, "mapping_valid", None),
                manual_review_required=bool(
                    getattr(nearest, "manual_review_required", False)
                ),
                evidence_backed=getattr(nearest, "evidence_backed", None),
                review_reason=getattr(nearest, "mapping_reason", None),
            )

        start_index = bisect_left(timestamps, frame_time_ms - 500.0)
        end_index = bisect_right(timestamps, frame_time_ms)
        trail = [
            (
                float(getattr(sample, "x_px", 0.0)),
                float(getattr(sample, "y_px", 0.0)),
                bool(getattr(sample, "valid", True)),
            )
            for sample in indexed_samples[start_index:end_index]
            if (
                bool(getattr(sample, "valid", True))
                or bool(getattr(sample, "candidate_available", False))
            )
            and getattr(sample, "x_px", None) is not None
            and getattr(sample, "y_px", None) is not None
            and isfinite(float(getattr(sample, "x_px")))
            and isfinite(float(getattr(sample, "y_px")))
        ][-24:]
        canvas.set_gaze_trail(trail)

        active_event = self._page6_active_event_lookup().find(
            frame.frame_index, frame_time_ms
        )
        canvas.set_event_overlay(
            self._page6_event_label(active_event) if active_event is not None else None
        )

    def set_source(self, source: SceneVideoDescriptorView) -> None:
        if source is not self._page6_source:
            self._playback_shadow_controller.restore()
        if source is None:
            self._page6_source = None
            self._applied_analysis_source_overlay = None
            self._page6_frame_timeline = None
            if hasattr(self, "page6_timeline"):
                self.page6_timeline.set_frame_timeline(None)
            self._analysis_overlay_source_id = "original_scene"
            self._page6_events = tuple(self._raw_page6_events)
            self._page6_gaze_samples = list(self._raw_page6_gaze_samples)
            self._rebuild_page6_gaze_index()
            return
        self._page6_source = source
        self._page6_frame_timeline = None
        self._analysis_overlay_source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        )
        restored_sync_overlay = False
        if self._analysis_overlay_source_id.startswith("sync:"):
            cached_overlay = getattr(self, "_applied_analysis_source_overlay", None)
            if (
                cached_overlay is not None
                and cached_overlay[0] == self._analysis_overlay_source_id
                and cached_overlay[1] == getattr(source, "recording_id", None)
            ):
                # The immutable overlay was already applied and will not be
                # re-delivered for this descriptor reload; restore it.
                self._page6_gaze_samples = list(cached_overlay[2])
                self._page6_events = tuple(cached_overlay[3])
                restored_sync_overlay = True
                _log_overlay_event(
                    "aoi_page.analysis_source_overlay_restored",
                    source_id=self._analysis_overlay_source_id,
                    gaze_count=_overlay_len(self._page6_gaze_samples),
                    event_count=_overlay_len(self._page6_events),
                )
            else:
                # Do not let late raw-gaze callbacks paint scene coordinates onto
                # the external pixel space before the mapped artifact arrives.
                self._page6_events = ()
                self._page6_gaze_samples = []
        else:
            self._page6_events = tuple(self._raw_page6_events)
            self._page6_gaze_samples = list(self._raw_page6_gaze_samples)
        self._rebuild_page6_gaze_index()
        self.frame_source_lbl.setText(f"Video: {source.file_name or 'unavailable'}")
        self.frame_fps_lbl.setText(f"FPS: {source.fps:.2f}" if source.fps else "FPS: —")
        self.frame_index_spin.setRange(0, max(0, source.total_frames - 1))
        available = bool(source.video_available and source.total_frames > 0)
        self._video_available = available
        self.frame_index_spin.setEnabled(available)
        self.frame_timeline.setRange(0, max(0, source.total_frames - 1))
        self.frame_timeline.setEnabled(available)
        self.frame_total_time_lbl.setText(self._format_time(source.duration_us))
        self.frame_rate_combo.setEnabled(available)
        self.frame_canvas.setEnabled(available)
        self._set_frame_editing_enabled(self._sam_locked)
        self._page6_duration_us = max(1, int(source.duration_us or 85_000_000))
        self.page6_timeline.set_source(source)
        if restored_sync_overlay:
            self.page6_timeline.set_events(
                self._page6_events,
                start_us=0,
                end_us=self._page6_duration_us,
            )
            self.page6_gaze_status.setText(
                "Gaze Event: 有" if self._page6_gaze_samples else "Gaze Event: 无"
            )
            self._set_page6_timeline_event_status(
                "" if self._page6_events else "该数据源暂无事件投影"
            )
        self.page6_seek_slider.blockSignals(True)
        self.page6_seek_slider.setRange(0, max(0, source.total_frames - 1))
        self.page6_seek_slider.setEnabled(available)
        preview_fraction = min(1.0, 12_368_000 / self._page6_duration_us)
        preview_frame = round(preview_fraction * max(0, source.total_frames - 1))
        self.page6_seek_slider.setValue(preview_frame)
        self.page6_seek_slider.blockSignals(False)
        self.page6_duration_lbl.setText(self._format_time(source.duration_us))
        self.page6_frame_canvas.setEnabled(available)
        self.page6_timeline.set_playhead(preview_frame)
        self._follow_page6_timeline_playhead()
        self.page6_current_time_lbl.setText(
            self._format_time(int(self._page6_duration_us * preview_fraction))
        )
        self._set_page6_recording_selection(source.recording_id)
        self._set_page6_video_status("视频已加载" if available else "视频不可用")
        if hasattr(self, "page6_source_combo") and self.page6_source_combo.count() > 0:
            target_idx = 0
            target_source_id = self._analysis_overlay_source_id
            for index in range(self.page6_source_combo.count()):
                item_data = self.page6_source_combo.itemData(index)
                if isinstance(item_data, dict) and str(item_data.get("source_id") or "") == target_source_id:
                    target_idx = index
                    break
            self._page6_source_combo_updating = True
            self.page6_source_combo.blockSignals(True)
            self.page6_source_combo.setCurrentIndex(target_idx)
            self.page6_source_combo.blockSignals(False)
            self._page6_source_combo_updating = False
        pending = self._pending_analysis_source_overlay
        if pending is not None:
            pending_source_id, pending_gaze_samples, pending_events = pending
            if pending_source_id in {self._analysis_overlay_source_id, getattr(source, "analysis_source_id", "")}:
                # Replay through the normal setter so event timeline and
                # canvas state are updated exactly as in the no-race path.
                _log_overlay_event(
                    "aoi_page.analysis_source_overlay_replayed",
                    source_id=pending_source_id,
                )
                self.set_analysis_source_overlay(
                    pending_source_id,
                    pending_gaze_samples,
                    pending_events,
                )
        self._apply_page6_video_overlays(int(self._page6_duration_us * preview_fraction))
        if not available:
            self.frame_status_badge.setText("Video unavailable")
        self._update_page6_actions()
        if not self._analysis_source_supports_aoi_editing():
            self.frame_sam_status_lbl.setText(
                "同步外部视频已加载；AOI reference/tracking/attribution 尚未支持该数据源。"
            )

    def set_frame_timeline(self, timeline: VideoFrameTimeline | None) -> None:
        """Install the asynchronously loaded display-time timeline on Page6."""
        self._page6_frame_timeline = timeline
        self.page6_timeline.set_frame_timeline(timeline)
        if timeline is None:
            return
        self._page6_duration_us = max(1, int(timeline.duration_us))
        self.frame_total_time_lbl.setText(self._format_time(timeline.duration_us))
        self.page6_duration_lbl.setText(self._format_time(timeline.duration_us))
        desired_preview_us = 12_368_000
        preview_frame = timeline.frame_at_time(desired_preview_us) or 0
        self.page6_seek_slider.blockSignals(True)
        self.page6_seek_slider.setValue(preview_frame)
        self.page6_seek_slider.blockSignals(False)
        self.page6_timeline.set_playhead(preview_frame)
        frame_time_us = timeline.time_for_frame(preview_frame) or 0
        self.page6_current_time_lbl.setText(self._format_time(frame_time_us))
        self._follow_page6_timeline_playhead()
        self._apply_page6_video_overlays(frame_time_us)

    def _rebuild_page6_gaze_index(self, *, force: bool = False) -> None:
        """Build the timestamp index used by frame-local AOI overlays.

        Samples are supplied as DTOs by the application layer and may not be
        sorted consistently across adapters.  Sorting once per data update
        keeps playback work bounded by the visible 500 ms trail window rather
        than by the complete recording sample count.
        """
        # Both AOI pages receive every overlay update; a hidden page defers
        # the build to its first overlay paint instead of doubling the cost.
        if not force and not self.isVisible():
            self._page6_gaze_index_dirty = True
            return
        self._page6_gaze_index_dirty = False
        # Overlay updates often re-deliver the same sample objects (e.g. an
        # events-only update); the index is a pure function of the samples,
        # so skip the O(n log n) rebuild when they are unchanged.
        samples = self._page6_gaze_samples
        # Hold the probe objects themselves (not their ids) so a freed id can
        # never be mistaken for an unchanged sample.
        probes = (
            (samples[0], samples[len(samples) // 2], samples[-1]) if samples else ()
        )
        previous = getattr(self, "_page6_gaze_index_signature", None)
        if (
            previous is not None
            and previous[0] == len(samples)
            and len(previous[1]) == len(probes)
            and all(a is b for a, b in zip(previous[1], probes))
        ):
            return
        self._page6_gaze_index_signature = (len(samples), probes)
        indexed: list[tuple[float, Any]] = []
        for sample in self._page6_gaze_samples:
            try:
                timestamp = float(getattr(sample, "timestamp_ms", 0.0))
            except (TypeError, ValueError):
                continue
            if isfinite(timestamp):
                indexed.append((timestamp, sample))
        indexed.sort(key=lambda item: item[0])
        self._page6_gaze_index_timestamps = tuple(item[0] for item in indexed)
        self._page6_gaze_index_samples = tuple(item[1] for item in indexed)
        self._page6_gaze_by_action_frame = build_action_frame_gaze_lookup(
            self._page6_gaze_index_samples
        )

    def ensure_page6_source(self, source: SceneVideoDescriptorView | None) -> None:
        """Replay a cached source when the page becomes visible.

        ``AoiFrameController`` owns the source lifecycle and emits
        ``source_loaded`` asynchronously.  A page can be selected in the
        small window between that callback and page activation, or a caller
        can reuse a controller that already has a loaded source.  In that
        case the seek slider must not remain in its constructor ``0..0``
        state.  This method is intentionally DTO-only; Bootstrap supplies
        the cached source and the page keeps all widget updates local.
        """
        if source is None:
            return
        total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
        expected_maximum = max(0, total_frames - 1)
        current_source = getattr(self, "_page6_source", None)
        current_recording_id = str(
            getattr(current_source, "recording_id", "") or ""
        ).strip()
        source_recording_id = str(
            getattr(source, "recording_id", "") or ""
        ).strip()
        current_source_id = str(
            getattr(current_source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        source_is_stale = (
            current_source is None
            or current_recording_id != source_recording_id
            or current_source_id != source_id
            or int(getattr(current_source, "total_frames", 0) or 0) != total_frames
            or self.page6_seek_slider.maximum() != expected_maximum
            or int(getattr(self.page6_timeline, "_total_frames", 0) or 0) != total_frames
        )
        if source_is_stale:
            self.set_source(source)

    def restore_page6_playback_position(self, frame_index: int | None) -> None:
        """Replay the controller's cached frame on the Page6 progress UI.

        ``frame_ready`` carries the decoded image, so it can be missed while a
        page is hidden.  The controller still owns the authoritative frame
        index; restoring that scalar keeps the seek bar, time label and
        timeline playhead aligned without decoding the frame a second time.
        """
        if frame_index is None:
            return
        source = getattr(self, "_page6_source", None)
        if source is None:
            return
        total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
        maximum = max(0, total_frames - 1)
        value = max(0, min(int(frame_index), maximum))
        duration_us = max(1, int(getattr(source, "duration_us", 0) or 1))
        timeline = self._page6_frame_timeline
        if timeline is not None:
            frame_time_us = timeline.time_for_frame(value) or 0
            duration_us = max(1, timeline.duration_us)
        else:
            fps = float(getattr(source, "fps", 0.0) or 0.0)
            if 0 < fps <= 480:
                frame_time_us = min(duration_us, max(0, round(value / fps * 1_000_000)))
            else:
                frame_time_us = round(duration_us * value / max(1, maximum))

        self.page6_seek_slider.blockSignals(True)
        self.page6_seek_slider.setRange(0, maximum)
        self.page6_seek_slider.setValue(value)
        self.page6_seek_slider.blockSignals(False)
        self.page6_current_time_lbl.setText(self._format_time(frame_time_us))
        self.page6_timeline.set_playhead(value)
        self._follow_page6_timeline_playhead()
        self._apply_page6_video_overlays(frame_time_us)

    def set_error(self, error: Any) -> None:
        message = getattr(error, "message", str(error))
        self.frame_error_lbl.setText(message)
        self.frame_error_lbl.show()
        code = str(getattr(error, "code", ""))
        if self._mapping_running and (
            code.startswith("FIXATION_ATTRIBUTION")
            or code.startswith("AOI_MATCHING")
        ):
            self.set_fixation_attribution_error(error)
        if "SAM_UNAVAILABLE" in code:
            self.frame_sam_status_lbl.setText("SAM2 unavailable · check runtime and checkpoint")
        if any(term in code for term in ("VIDEO_LOAD", "VIDEO_DECODE", "FFMPEG", "PLAYBACK_FAILED")):
            self._set_page6_video_status("播放失败")

    def set_fixation_attribution_error(self, error: Any) -> None:
        """Handle the dedicated mapping failure without consuming load errors."""
        message = str(getattr(error, "message", error) or "")
        self.frame_error_lbl.setText(f"YOLO V3 · {message}")
        self.frame_error_lbl.show()
        if self._mapping_running:
            self._mapping_running = False
            self.library.set_matching_error(error)
        self._set_page6_video_status("运行失败")

    def _request_fixation_attribution(self) -> None:
        """Start the fixation-driven mapping job without leaving AOI Mapping."""
        self._mapping_running = True
        self.library.set_matching_started()
        self.matching_requested.emit()

    def set_fixation_attribution_started(self, _task_id: str) -> None:
        self._mapping_running = True
        self.library.set_matching_started()

    def set_fixation_attribution_progress(self, percent: int, stage: str) -> None:
        """Reflect backend fixation mapping state in the visible Page6 card."""
        self._mapping_running = True
        value = max(0, min(100, int(percent)))
        label = str(stage).replace("_", " ").title()
        self.library.set_matching_progress(value, stage)
        self.library.match_btn.setToolTip(
            f"YOLO V3 Mapping: {label}"
        )
        self.frame_sam_status_lbl.setText(f"YOLO V3 Mapping: {label} ({value}%)")

    def set_fixation_attribution_result(self, result: Any) -> None:
        """Show the committed run summary in the visible Page6 result card."""
        self._mapping_running = False
        self.library.set_matching_result(result)
        status = str(getattr(result, "status", ""))
        fixation_count = int(getattr(result, "fixation_count", 0) or 0)
        rec_id = str(getattr(result, "recording_id", "") or "").strip()
        rec_prefix = f"录制 {rec_id} · " if rec_id else ""
        if self.library._is_v3_mapping_result(result):
            matched_count = int(getattr(result, "matched_count", 0) or 0)
            self.frame_sam_status_lbl.setText(
                f"{rec_prefix}YOLO V3 {status.lower()} · {fixation_count} fixations · MATCHED {matched_count} · "
                f"{getattr(result, 'device_resolved', 'device unavailable')}"
            )
        else:
            self.frame_sam_status_lbl.setText(
                f"{rec_prefix}Page6 received a result without a YOLO V3 algorithm version."
            )
        skip_notice = frame_aoi_skip_notice(
            (getattr(result, "summary", None) or {}).get("excluded_aois", ())
        )
        if skip_notice:
            self.frame_sam_status_lbl.setText(
                f"{self.frame_sam_status_lbl.text()} · {skip_notice}"
            )
        run_id = str(getattr(result, "run_id", "") or "").strip()
        recording_id = rec_id
        if run_id and recording_id and status.upper() in {"COMPLETED", "SUCCESS", ""}:
            existing_runs = self._mapping_runs_by_recording.get(recording_id, ())
            if run_id not in existing_runs:
                new_runs = (run_id, *existing_runs)
            else:
                new_runs = existing_runs
            self.set_mapping_runs(recording_id, new_runs)
            self.set_mapping_availability_state(MappingAvailabilityState.READY)
            self._set_mapping_review_gate_message("")

    @staticmethod
    def _batch_status_text(value: Any) -> str:
        """Normalize (str, Enum) batch statuses to their plain value text."""
        return str(getattr(value, "value", value) or "").upper()

    def set_fixation_attribution_batch_item_result(
        self,
        index: int,
        total: int,
        item_result: Any,
    ) -> None:
        """Surface one batch item's terminal failure on the run card.

        Successful items deliver their receipt through the normal
        ``set_fixation_attribution_result`` path; only failures arrive here.
        """
        status = self._batch_status_text(getattr(item_result, "status", ""))
        if status not in {"FAILED", "ERROR", "CANCELLED", "SKIPPED", "SKIPPED_INELIGIBLE", "NOT_RUN"}:
            return
        if not self._mapping_running:
            return
        rec_id = str(getattr(item_result, "recording_id", "") or "").strip()
        rec_label = self._recording_label_by_id.get(rec_id) or rec_id
        message = str(getattr(item_result, "error_message", "") or "").strip()
        code = str(getattr(item_result, "error_code", "") or "").strip()
        text = message or code or "Mapping failed."
        self._mapping_running = False
        self.library.set_matching_item_failed(rec_label, text)
        self._set_page6_video_status("运行失败")

    def set_fixation_attribution_batch_finished(self, summary: Any) -> None:
        """Reset the run card when a batch ends without any delivered receipt."""
        if not self._mapping_running:
            return
        self._mapping_running = False
        failed = int(getattr(summary, "failed_count", 0) or 0)
        skipped = int(getattr(summary, "skipped_count", 0) or 0)
        not_run = int(getattr(summary, "not_run_count", 0) or 0)
        parts = []
        if failed:
            parts.append(f"失败 {failed}")
        if skipped:
            parts.append(f"跳过 {skipped}")
        if not_run:
            parts.append(f"未运行 {not_run}")
        detail = "、".join(parts) or "无完成项"
        self.library.set_matching_item_failed("", f"批量运行结束（{detail}）。")

    def set_frame_presentation(self, presentation: AoiFramePresentationView) -> None:
        self.frame_canvas.set_frame(presentation.frame)
        self.page6_frame_canvas.set_frame(presentation.frame)
        self._prime_canvas_image_rect(self.frame_canvas)
        self._prime_canvas_image_rect(self.page6_frame_canvas)
        self.frame_index_spin.blockSignals(True)
        self.frame_index_spin.setValue(presentation.frame.frame_index)
        self.frame_index_spin.blockSignals(False)
        if not self.frame_timeline.isSliderDown():
            self.frame_timeline.blockSignals(True)
            self.frame_timeline.setValue(presentation.frame.frame_index)
            self.frame_timeline.blockSignals(False)
        current_time = self._format_time(presentation.frame_time_us)
        self.frame_current_time_lbl.setText(current_time)
        self.frame_time_lbl.setText(f"Time: {current_time}")
        self.page6_seek_slider.blockSignals(True)
        self.page6_seek_slider.setRange(0, max(0, presentation.frame.frame_index, self.page6_seek_slider.maximum()))
        self.page6_seek_slider.setValue(presentation.frame.frame_index)
        self.page6_seek_slider.blockSignals(False)
        self.page6_current_time_lbl.setText(current_time)
        self.page6_timeline.set_playhead(presentation.frame.frame_index)
        self._follow_page6_timeline_playhead()
        self._apply_page6_video_overlays(presentation.frame_time_us)

    def show_frame_editor(self) -> None:
        """Show the shared paused-frame editor without changing its recording."""
        self._set_mode("frame")

    def set_tracking_anchor_target(self, aoi_id: str | None) -> None:
        """Arm the frame editor to save a mask for one recording-local AOI anchor."""
        self._tracking_anchor_target = str(aoi_id) if aoi_id else None
        if self._tracking_anchor_target:
            index = self.tracking_anchor_aoi_combo.findData(self._tracking_anchor_target)
            if index >= 0:
                self.tracking_anchor_aoi_combo.setCurrentIndex(index)
        self._update_tracking_anchor_definition_action()
        self._update_tracking_anchor_button()

    def set_tracking_anchor_saved(self, aoi_id: str) -> None:
        """Clear the one-shot anchor action after the controller persists it."""
        if self._tracking_anchor_target == str(aoi_id):
            self._tracking_anchor_target = None
        self._update_tracking_anchor_definition_action()
        self._update_tracking_anchor_button()
        self.frame_sam_status_lbl.setText(
            f"Mapping anchor saved for {aoi_id}. Return to Run monitor and run preflight again."
        )

    def set_playback_state(self, state: PlaybackState) -> None:
        self._playback_shadow_controller.set_playing(state is PlaybackState.PLAYING)
        self._current_playback_state = state
        self.frame_status_badge.setText(state.value.capitalize())
        ready = state in {
            PlaybackState.READY,
            PlaybackState.PAUSED,
            PlaybackState.PLAYING,
            PlaybackState.SEEKING,
            PlaybackState.ENDED,
        }
        paused = state in {PlaybackState.PAUSED, PlaybackState.READY, PlaybackState.ENDED}
        for widget in (
            self.frame_jump_start_btn,
            self.frame_prev_btn,
            self.frame_play_btn,
            self.frame_next_btn,
            self.frame_jump_end_btn,
            self.frame_timeline,
        ):
            widget.setEnabled(ready)
        set_playback_icon(
            self.frame_play_btn,
            "pause" if state is PlaybackState.PLAYING else "play",
            primary=True,
            text="Pause" if state is PlaybackState.PLAYING else "Play",
            icon_size=14,
        )
        self.frame_play_btn.setToolTip("暂停" if state is PlaybackState.PLAYING else "播放")
        self.frame_play_btn.setAccessibleName(self.frame_play_btn.toolTip())
        self.new_frame_aoi_btn.setEnabled(
            state is PlaybackState.PAUSED
            and not self._sam_locked
            and self._analysis_source_supports_aoi_editing()
        )
        set_playback_icon(
            self.page6_play_btn,
            "pause" if state is PlaybackState.PLAYING else "play",
            primary=True,
        )
        self.page6_play_btn.setToolTip("暂停" if state is PlaybackState.PLAYING else "播放")
        self.page6_play_btn.setAccessibleName(self.page6_play_btn.toolTip())
        self._set_page6_video_status({
            PlaybackState.EMPTY: "未加载视频",
            PlaybackState.LOADING: "正在加载…",
            PlaybackState.READY: "已暂停",
            PlaybackState.PAUSED: "已暂停",
            PlaybackState.PLAYING: "播放中",
            PlaybackState.SEEKING: "定位中…",
            PlaybackState.ENDED: "播放结束",
            PlaybackState.ERROR: "播放失败",
        }.get(state, "未加载视频"))
        self._update_page6_actions()
        if self._sam_locked:
            for widget in (
                self.frame_jump_start_btn,
                self.frame_play_btn,
                self.frame_prev_btn,
                self.frame_next_btn,
                self.frame_jump_end_btn,
                self.frame_index_spin,
                self.frame_rate_combo,
                self.frame_timeline,
            ):
                widget.setEnabled(False)
        if state is PlaybackState.ERROR:
            self._set_frame_editing_enabled(False)

    def set_editor_state(self, state: Any) -> None:
        state_name = getattr(state, "value", str(state))
        self._editor_state_name = state_name
        if state_name not in {"SAM_EDITING", "SEGMENTING"}:
            self._set_new_frame_aoi_active(False)
            if getattr(self, "_active_definition_mode", None) == "frame":
                self._set_definition_editor_mode("video")
        sam_editing = state_name in {"SAM_EDITING", "SEGMENTING"}
        self._sam_editing = sam_editing
        if not sam_editing:
            self.sam_mode_btn.setChecked(False)
            if self._sam_runtime_ready:
                self.frame_sam_status_lbl.setText("SAM2 ready · click the paused frame to segment")
            else:
                self.frame_sam_status_lbl.setText("SAM2 未初始化 · 进入页面时后台加载")
        self.frame_status_badge.setText("SAM editing" if sam_editing else self.frame_status_badge.text())
        # Existing reference/override edits retain explicit prompt activation;
        # NEW_AOI emits activate_sam_prompt() from the controller after this
        # state transition.
        self.sam_mode_btn.setEnabled(sam_editing and state_name != "SEGMENTING")
        self.undo_point_btn.setEnabled(sam_editing and state_name != "SEGMENTING")
        self.clear_points_btn.setEnabled(sam_editing and state_name != "SEGMENTING")
        self._set_frame_editing_enabled(
            sam_editing and self._analysis_source_supports_aoi_editing()
        )
        if state_name == "SEGMENTING":
            self._sam_progress_active = True
            self.frame_status_badge.setText("Segmenting…")
            self.frame_sam_status_lbl.setText("SAM2 running on the paused frame…")
            # A non-modal dialog must never steal focus from the rest of the
            # application.  It is only shown while this page is visible;
            # ``showEvent`` restores it when the user returns to AOI editing.
            if self.isVisible():
                self.sam_progress_dialog.show()
                self.sam_progress_dialog.raise_()
            else:
                self.sam_progress_dialog.hide()
        else:
            self._sam_progress_active = False
            self.sam_progress_dialog.hide()
            if state_name == "SAM_EDITING" and self.sam_mode_btn.isChecked():
                self.frame_sam_status_lbl.setText("SAM2 ready · click the paused frame to segment")
        self.new_frame_aoi_btn.setEnabled(
            self._current_playback_state is PlaybackState.PAUSED
            and not sam_editing
            and self._analysis_source_supports_aoi_editing()
        )
        self.save_aoi_btn.setEnabled(
            state_name == "SAM_EDITING"
            and self._tracking_anchor_target is None
            and self._analysis_source_supports_aoi_editing()
        )
        self._update_tracking_anchor_button()
        self._update_page6_actions()

    def set_sam_progress(self, percent: int, message: str) -> None:
        """Display SAM segmentation stage progress in its own dialog only.

        The background SAM2 preload reports through
        :meth:`set_sam_preload_status`; this channel is segmentation-only,
        so a hidden segmentation popup must never surface for a
        non-segmentation update.
        """
        if not self._sam_progress_active:
            return
        value = max(0, min(100, int(percent)))
        self.sam_progress_dialog.setValue(value)
        self.sam_progress_dialog.setLabelText(
            "SAM2 is segmenting the paused frame.\n" + str(message)
        )
        # QProgressDialog.setValue auto-shows the dialog (minimum duration 0).
        # Keep it hidden while the page is not visible; showEvent restores it.
        if not self.isVisible():
            self.sam_progress_dialog.hide()

    def set_sam_preload_status(self, state: str, message: str) -> None:
        """Reflect the background SAM2 warm-up tri-state.

        Only the real runtime readiness and the status label are updated;
        the segmentation progress dialog is never touched, so a preload
        event can never pop the hidden segmentation dialog or park it at
        0%.
        """
        normalized = str(state or "").strip().lower()
        self._sam_runtime_ready = normalized == "ready"
        text = str(message or "").strip()
        if not text or self._sam_progress_active:
            # An active segmentation owns the status label via
            # ``set_editor_state``; only the readiness flag updates here.
            return
        self.frame_sam_status_lbl.setText(text)

    def _schedule_page6_viewport_metrics(self) -> None:
        self._resize_update_scheduler.request()

    def _update_page6_horizontal_scroll_policy(self) -> None:
        """Keep the fixed three-column workspace reachable on narrow pages."""
        body = getattr(self, "_page6_workspace", None)
        scroll = getattr(self, "page6_scroll", None)
        if body is None or scroll is None:
            return
        margins = self.page6_content_layout.contentsMargins()
        required_width = body.minimumWidth() + margins.left() + margins.right()
        policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if self.width() < required_width
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if scroll.horizontalScrollBarPolicy() != policy:
            scroll.setHorizontalScrollBarPolicy(policy)

    def _update_page6_viewport_metrics(self) -> None:
        """Keep the Golden workspace while reserving room for the AOI mode pill."""
        try:
            scroll = self.page6_scroll
        except RuntimeError:
            # Deferred metrics can fire after the page was torn down.
            return
        if scroll is None or not hasattr(self, "library"):
            return
        viewport_height = int(scroll.viewport().height())
        if viewport_height <= 0:
            return
        base_geometry = golden_workspace_geometry(viewport_height)
        header_height = max(
            base_geometry.header_height,
            self.page6_mode_toggle.height(),
        )
        header_extra_height = header_height - base_geometry.header_height
        geometry = replace(
            base_geometry,
            header_height=header_height,
            video_height=base_geometry.video_height - header_extra_height,
            canvas_height=max(
                200,
                base_geometry.video_height
                - header_extra_height
                - PAGE5_VIDEO_CARD_OVERHEAD,
            ),
        )
        metrics = (
            geometry.workspace_height,
            geometry.shadowed_workspace_height,
            geometry.content_height,
            geometry.top_row_height,
            geometry.header_height,
            geometry.header_gap,
            geometry.video_height,
            geometry.canvas_height,
            geometry.timeline_height,
            geometry.timeline_gap,
        )
        # The inspector may be created after an earlier, identical viewport
        # metrics pass, so apply its outer envelope before the cache guard.
        inspector = getattr(self, "page6_inspector_scroll", None)
        if (
            inspector is not None
            and inspector.height() != geometry.shadowed_workspace_height
        ):
            inspector.setFixedHeight(geometry.shadowed_workspace_height)
        if metrics == self._last_page6_viewport_metrics:
            self._update_page6_timecode_layout()
            return
        self._last_page6_viewport_metrics = metrics

        body = getattr(self, "_page6_workspace", None)
        if body is not None and body.height() != geometry.shadowed_workspace_height:
            body.setFixedHeight(geometry.shadowed_workspace_height)

        vertical_policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if geometry.content_height > viewport_height
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if scroll.verticalScrollBarPolicy() != vertical_policy:
            scroll.setVerticalScrollBarPolicy(vertical_policy)

        if hasattr(self, "recording_browser"):
            self.recording_browser.resize_to_height(geometry.top_row_height)
        center_column = getattr(self, "page6_main_column", None)
        if center_column is not None and center_column.height() != geometry.top_row_height:
            center_column.setFixedHeight(geometry.top_row_height)
        if hasattr(self, "page6_header"):
            if self.page6_header.height() != geometry.header_height:
                self.page6_header.setFixedHeight(geometry.header_height)
        main_column_layout = getattr(self, "page6_main_column_layout", None)
        if main_column_layout is not None and main_column_layout.spacing() != geometry.header_gap:
            main_column_layout.setSpacing(geometry.header_gap)
        if hasattr(self, "page6_video_card") and self.page6_video_card.height() != geometry.video_height:
            self.page6_video_card.setFixedHeight(geometry.video_height)
        if hasattr(self, "page6_frame_canvas") and self.page6_frame_canvas.height() != geometry.canvas_height:
            self.page6_frame_canvas.setFixedHeight(geometry.canvas_height)
        if hasattr(self, "page6_timeline_card") and self.page6_timeline_card.height() != geometry.timeline_height:
            self.page6_timeline_card.setFixedHeight(geometry.timeline_height)
        body_grid = getattr(self, "page6_body_grid", None)
        if body_grid is not None and body_grid.verticalSpacing() != geometry.timeline_gap:
            body_grid.setVerticalSpacing(geometry.timeline_gap)
        self._update_page6_timecode_layout()

    def _update_page6_timecode_layout(self) -> None:
        """Use one stacked timecode slot when the Golden-width rail is narrow."""
        card = getattr(self, "page6_video_card", None)
        layout = getattr(self, "page6_transport_row", None)
        if card is None or layout is None or layout.layout() is None:
            return
        grid = layout.layout()
        if not isinstance(grid, QGridLayout):
            return
        stacked = card.width() <= 640
        if stacked == self._page6_timecodes_stacked:
            return

        for widget in (
            self.page6_current_time_lbl,
            self.page6_seek_slider,
            self.page6_duration_lbl,
            self.page6_transport_divider,
            self.page6_transport_controls,
        ):
            grid.removeWidget(widget)
        if stacked:
            grid.addWidget(
                self.page6_current_time_lbl,
                0,
                0,
                alignment=Qt.AlignmentFlag.AlignVCenter,
            )
            grid.addWidget(
                self.page6_duration_lbl,
                1,
                0,
                alignment=Qt.AlignmentFlag.AlignVCenter,
            )
            grid.addWidget(self.page6_seek_slider, 0, 1, 2, 1)
            grid.addWidget(self.page6_transport_divider, 0, 2, 2, 1)
            grid.addWidget(self.page6_transport_controls, 0, 3, 2, 1)
            grid.setRowStretch(0, 1)
            grid.setRowStretch(1, 1)
            grid.setColumnStretch(1, 1)
        else:
            grid.addWidget(self.page6_current_time_lbl, 0, 0)
            grid.addWidget(self.page6_seek_slider, 0, 1)
            grid.addWidget(self.page6_duration_lbl, 0, 2)
            grid.addWidget(self.page6_transport_divider, 0, 3)
            grid.addWidget(self.page6_transport_controls, 0, 4)
            grid.setRowStretch(0, 1)
            grid.setRowStretch(1, 0)
            grid.setColumnStretch(1, 1)
        grid.invalidate()
        grid.activate()
        self._page6_timecodes_stacked = stacked

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.flush_deferred_projection()
        self._update_page6_horizontal_scroll_policy()
        self._update_page6_viewport_metrics()
        if hasattr(self, "sam_progress_dialog"):
            # A SEGMENTING page that regains visibility gets its transient
            # SAM dialog back (see set_editor_state); every other state
            # keeps it suppressed so startup never surfaces a stale popup.
            if getattr(self, "_sam_progress_active", False):
                self.sam_progress_dialog.show()
            else:
                self.sam_progress_dialog.hide()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if not hasattr(self, "page6_repoint_btn"):
            return
        self._sync_page6_timeline_toolbar_spacing()
        QTimer.singleShot(0, self._sync_page6_timeline_toolbar_spacing)
        self._update_page6_horizontal_scroll_policy()
        # The first resize can arrive before the parent stacked layout has
        # assigned the page's final viewport height.  Defer the metrics pass so
        # the workspace/footers are not sized from a transient value.
        self._schedule_page6_viewport_metrics()
        for widget in (
            self.page6_snapshot_btn,
            self.page6_fullscreen_btn,
            self.page6_volume_slider,
        ):
            if widget.isVisible():
                widget.hide()

    def _sync_page6_timeline_toolbar_spacing(self) -> None:
        """Compact Page6 toolbar gaps only when the center rail is narrow."""
        toolbar = getattr(self, "page6_timeline_toolbar", None)
        layout = toolbar.layout() if toolbar is not None else None
        if layout is None:
            return
        layout.setSpacing(6 if toolbar.width() <= 760 else 8)

    def _set_page6_video_status(self, text: str) -> None:
        """Keep the compact toolbar status readable through its full tooltip."""
        value = str(text or "")
        self.page6_video_state_lbl.setText(value)
        self.page6_video_state_lbl.setToolTip(value)

    def hideEvent(self, event) -> None:
        # The AOI page can remain in SEGMENTING while the user navigates to
        # Welcome or another analysis sub-page.  Hiding the transient dialog
        # with its owner prevents a stale SAM message from blocking that page.
        self.sam_progress_dialog.hide()
        super().hideEvent(event)

    def set_candidate(self, candidate: AoiCandidateView | None) -> None:
        self._candidate = candidate
        if candidate is None:
            self.frame_canvas.clear_overlay()
            self.page6_frame_canvas.clear_overlay()
            self._update_tracking_anchor_button()
            self._update_page6_actions()
            return
        self.frame_canvas.set_points(candidate.points)
        self.frame_canvas.set_mask(
            candidate.mask_rle,
            candidate.mask_width or 0,
            candidate.mask_height or 0,
        )
        self.page6_frame_canvas.set_points(candidate.points)
        self.page6_frame_canvas.set_mask(
            candidate.mask_rle,
            candidate.mask_width or 0,
            candidate.mask_height or 0,
        )
        if candidate.is_fallback:
            self.frame_sam_status_lbl.setText("Fallback development mask · not valid for production AOI")
        else:
            backend = candidate.backend or candidate.model_name or "SAM2"
            self.frame_sam_status_lbl.setText(f"{backend} ready · real mask on frame {candidate.frame_idx}")
        self._update_tracking_anchor_button()
        self._update_page6_actions()

    def set_resolution(self, resolution: Any) -> None:
        self.library.set_resolution(resolution)
        self._legacy_library.set_resolution(resolution)

    def _recording_changed(self, index: int) -> None:
        recording_id = self.recording_combo.itemData(index, Qt.ItemDataRole.UserRole)
        if recording_id:
            self._set_page6_recording_selection(str(recording_id))
            self.recording_selected.emit(str(recording_id))

    def _schedule_timeline_seek(self, _frame_index: int) -> None:
        self._timeline_seek_timer.start()

    def _emit_timeline_seek(self) -> None:
        self._timeline_seek_timer.stop()
        self.seek_frame_requested.emit(self.frame_timeline.value())

    def _set_mode(self, mode: str) -> None:
        is_reference = mode == "reference"
        self.reference_mode_btn.setChecked(is_reference)
        self.frame_mode_btn.setChecked(not is_reference)
        self.reference_workspace.setVisible(is_reference)
        self.frame_editor_card.setVisible(not is_reference)
        if hasattr(self, "page6_aoi_tab_btn"):
            self.page6_aoi_tab_btn.setChecked(is_reference)
            self.page6_mapping_tab_btn.setChecked(not is_reference)
        self.mode_changed.emit(mode)

    def _emit_tracking_anchor(self) -> None:
        target = self._tracking_anchor_target
        candidate = self._candidate
        if (
            not target
            or candidate is None
            or not candidate.mask_rle
            or candidate.is_fallback
            or self._editor_state_name != AoiEditorState.SAM_EDITING.value
        ):
            return
        self.tracking_anchor_requested.emit(
            target,
            int(candidate.frame_idx),
            str(candidate.mask_rle),
        )

    def _emit_define_tracking_anchor(self) -> None:
        recording_id = self.recording_combo.currentData()
        aoi_id = self.tracking_anchor_aoi_combo.currentData()
        if not recording_id or not aoi_id:
            return
        self.set_tracking_anchor_target(str(aoi_id))
        self.define_tracking_anchor_requested.emit(str(recording_id), str(aoi_id))

    def _select_tracking_anchor_aoi(self, aoi_id: str) -> None:
        index = self.tracking_anchor_aoi_combo.findData(aoi_id)
        if index >= 0:
            self.tracking_anchor_aoi_combo.setCurrentIndex(index)

    def _update_tracking_anchor_definition_action(self) -> None:
        self.define_tracking_anchor_button.setEnabled(
            bool(
                self.recording_combo.currentData()
                and self.tracking_anchor_aoi_combo.currentData()
                and self._tracking_anchor_target is None
                and self._analysis_source_supports_aoi_editing()
            )
        )

    def _update_tracking_anchor_button(self) -> None:
        candidate = self._candidate
        enabled = bool(
            self._tracking_anchor_target
            and candidate is not None
            and candidate.mask_rle
            and not candidate.is_fallback
            and self._editor_state_name == AoiEditorState.SAM_EDITING.value
            and self._analysis_source_supports_aoi_editing()
        )
        self.save_tracking_anchor_button.setEnabled(enabled)

    def _sam_mode_toggled(self, enabled: bool) -> None:
        if not self._sam_editing:
            self.sam_mode_btn.setChecked(False)
            self.frame_canvas.set_prompt_enabled(False)
            self.page6_frame_canvas.set_prompt_enabled(False)
            return
        prompt_active = bool(
            enabled
            and self._editor_state_name
            in {AoiEditorState.SAM_EDITING.value, AoiEditorState.SEGMENTING.value}
        )
        self.frame_canvas.set_prompt_enabled(prompt_active)
        self.page6_frame_canvas.set_prompt_enabled(prompt_active)
        self._set_frame_editing_enabled(True)
        if enabled:
            self.frame_sam_status_lbl.setText("SAM2 ready · click the paused frame to segment")

    def _set_frame_editing_enabled(self, enabled: bool) -> None:
        editing_enabled = bool(enabled) and self._analysis_source_supports_aoi_editing()
        self._sam_locked = editing_enabled
        for widget in (
            self.frame_play_btn,
            self.frame_pause_btn,
            self.frame_jump_start_btn,
            self.frame_prev_btn,
            self.frame_next_btn,
            self.frame_jump_end_btn,
            self.frame_index_spin,
            self.frame_rate_combo,
            self.frame_timeline,
        ):
            widget.setEnabled(self._video_available and not self._sam_locked)
        prompt_active = bool(
            editing_enabled
            and self.sam_mode_btn.isChecked()
            and self._editor_state_name
            in {AoiEditorState.SAM_EDITING.value, AoiEditorState.SEGMENTING.value}
        )
        self.frame_canvas.set_prompt_enabled(prompt_active)
        if hasattr(self, "page6_frame_canvas"):
            self.page6_frame_canvas.set_prompt_enabled(prompt_active)

    def _update_page6_actions(self) -> None:
        """Keep the visible Page6 actions in sync with playback/editor state."""
        ready = self._current_playback_state in {
            PlaybackState.READY,
            PlaybackState.PAUSED,
            PlaybackState.PLAYING,
            PlaybackState.SEEKING,
            PlaybackState.ENDED,
        }
        paused = self._current_playback_state in {
            PlaybackState.READY,
            PlaybackState.PAUSED,
            PlaybackState.ENDED,
        }
        editor_busy = self._editor_state_name in {
            AoiEditorState.SAM_EDITING.value,
            AoiEditorState.SEGMENTING.value,
            AoiEditorState.SAVING.value,
        }
        source_supports_editing = self._analysis_source_supports_aoi_editing()
        can_start = bool(
            ready and self._video_available and not editor_busy and source_supports_editing
        )
        can_reset_sam_draft = bool(
            paused
            and self._video_available
            and source_supports_editing
            and self._editor_state_name
            in {AoiEditorState.SAM_EDITING.value, AoiEditorState.SEGMENTING.value}
        )
        can_toggle_playback = bool(
            ready and self._video_available and not editor_busy and not self._sam_locked
        )
        self.library.add_frame_btn.setEnabled(can_start)
        self.library.add_semantic_btn.setEnabled(bool(can_start or getattr(self, '_project_id', None)))
        self.page6_repoint_btn.setEnabled(can_start or can_reset_sam_draft)
        self.page6_play_btn.setEnabled(can_toggle_playback)
        for widget in (
            self.page6_jump_start_btn,
            self.page6_step_back_btn,
            self.page6_step_forward_btn,
            self.page6_jump_end_btn,
        ):
            widget.setEnabled(can_toggle_playback)
        self.page6_seek_slider.setEnabled(bool(ready and self._video_available and not editor_busy))
        self.page6_rate_combo.setEnabled(bool(ready and self._video_available and not editor_busy))
        timeline_enabled = bool(
            ready
            and not editor_busy
            and self._current_playback_state is not PlaybackState.SEEKING
        )
        if not timeline_enabled and self.page6_timeline.hasFocus():
            # Disabling the focused canvas makes Qt move focus to the next
            # widget.  Because the canvas is wider than this horizontal
            # scroll area, that focus ejection recenters the viewport before
            # the decoded frame can follow the requested playhead.  Move
            # focus to the visible scroll-area shell first; Review restores
            # canvas focus after the seek completes.
            timeline_scroll = getattr(self, "page6_timeline_scroll", None)
            if timeline_scroll is not None and timeline_scroll.isEnabled():
                timeline_scroll.setFocus(Qt.FocusReason.OtherFocusReason)
        self.page6_timeline.setEnabled(timeline_enabled)
        self.page6_save_aoi_btn.setEnabled(
            bool(
                self._candidate is not None
                and bool(self._candidate.mask_rle)
                and self._sam_editing
                and self._editor_state_name == AoiEditorState.SAM_EDITING.value
                and paused
                and source_supports_editing
            )
        )
        self._update_run_gating()

    def _analysis_source_supports_aoi_editing(self) -> bool:
        """Return whether the active recording source can own AOI artifacts."""
        source_id = self.analysis_source_id_for_recording()
        if source_id == "original_scene":
            return True
        recording_id = self._page6_current_recording_id
        sources = self._analysis_sources_by_recording.get(recording_id, ())
        selected = next(
            (
                item
                for item in sources
                if str(getattr(item, "source_id", "")) == source_id
            ),
            None,
        )
        return bool(
            selected is not None
            and getattr(selected, "available", False)
            and getattr(selected, "kind", "") == "synced_external"
        )

    @staticmethod
    def _format_time(time_us: int) -> str:
        return format_time_us(time_us, hours="always", subsecond="milliseconds")

    @staticmethod
    def _prime_canvas_image_rect(canvas: AoiFrameCanvas) -> None:
        """Keep compatibility canvases measurable even outside the viewport."""
        frame = canvas.current_frame
        if frame is None or canvas.width() <= 0 or canvas.height() <= 0:
            return
        target = canvas.rect().adjusted(8, 8, -8, -8)
        scaled = QSize(frame.width_px, frame.height_px).scaled(
            target.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        x = target.x() + (target.width() - scaled.width()) / 2
        y = target.y() + (target.height() - scaled.height()) / 2
        # AoiFrameCanvas updates this cache during paint; priming it here
        # preserves the existing widget-level contract for offscreen legacy
        # controls while the Page6 canvas remains the visible renderer.
        canvas._image_rect = target.__class__(int(x), int(y), scaled.width(), scaled.height())


    @staticmethod
    def _card(object_name: str) -> QFrame:
        card = QFrame()
        card.setObjectName(object_name)
        return card

    @staticmethod
    def _card_title(title: str, description: str) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(QLabel(title, objectName="aoiCardTitle"))
        layout.addWidget(QLabel(description, objectName="aoiCardDescription"))
        return wrapper

    @staticmethod
    def _center_label(text: str, object_name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(object_name)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return label

    @staticmethod
    def _field_label(text: str) -> QLabel:
        return QLabel(text, objectName="aoiFieldLabel")

    def _request_new_semantic_aoi(self) -> None:
        if self._current_playback_state is PlaybackState.PLAYING:
            self.pause_requested.emit()
        if self._sam_editing:
            self.cancel_new_frame_aoi_requested.emit()
        self._saved_playback_frame = self.page6_seek_slider.value()
        source_display = ""
        if hasattr(self, "page6_source_combo") and self.page6_source_combo.currentIndex() >= 0:
            source_display = self.page6_source_combo.currentText()
        if not source_display:
            source_display = analysis_source_display_name(
                source_id=getattr(self, "_analysis_source_id", "original_scene"),
                source_kind=getattr(self, "_analysis_source_kind", "original_scene"),
                original_label="原厂视频 + 原厂 Event",
            )
        self.semantic_editor.set_recordings(
            self._recording_choices, self._page6_current_recording_id
        )
        self.semantic_editor.set_context({
            "project_id": getattr(self, "_project_id", None),
            "current_recording_id": self._page6_current_recording_id,
            "analysis_source_id": getattr(self, "_analysis_source_id", "original_scene"),
            "analysis_source_kind": getattr(self, "_analysis_source_kind", "original_scene"),
            "analysis_source_display": source_display,
        })
        self._set_definition_editor_mode("semantic")
        self.semantic_editor.begin_create()
        self.semantic_editor.open()

    def _edit_semantic_aoi(self, definition: Any) -> None:
        if self._current_playback_state is PlaybackState.PLAYING:
            self.pause_requested.emit()
        if self._sam_editing:
            self.cancel_new_frame_aoi_requested.emit()
        self._saved_playback_frame = self.page6_seek_slider.value()
        source_display = ""
        if hasattr(self, "page6_source_combo") and self.page6_source_combo.currentIndex() >= 0:
            source_display = self.page6_source_combo.currentText()
        if not source_display:
            source_display = analysis_source_display_name(
                source_id=getattr(self, "_analysis_source_id", "original_scene"),
                source_kind=getattr(self, "_analysis_source_kind", "original_scene"),
                original_label="原厂视频 + 原厂 Event",
            )
        self.semantic_editor.set_recordings(
            self._recording_choices, self._page6_current_recording_id
        )
        self.semantic_editor.set_context({
            "project_id": getattr(self, "_project_id", None),
            "current_recording_id": self._page6_current_recording_id,
            "analysis_source_id": getattr(self, "_analysis_source_id", "original_scene"),
            "analysis_source_kind": getattr(self, "_analysis_source_kind", "original_scene"),
            "analysis_source_display": source_display,
        })
        self._set_definition_editor_mode("semantic")
        self.semantic_editor.begin_edit(definition)
        self.semantic_editor.open()

    def _request_new_photo_aoi(self) -> None:
        if hasattr(self, "semantic_editor") and self.semantic_editor.isVisible():
            self.semantic_editor.reject()
        if self._sam_editing:
            self.cancel_new_frame_aoi_requested.emit()
        self._set_definition_editor_mode("photo")
        self.new_photo_aoi_requested.emit()

    def _on_page6_aoi_selected(self, aoi_id: str) -> None:
        if hasattr(self, "semantic_editor") and self.semantic_editor.isVisible():
            self.semantic_editor.reject()
        self._set_definition_editor_mode("video")

    def _set_definition_editor_mode(self, mode: str) -> None:
        self._active_definition_mode = mode
        if (
            hasattr(self, "semantic_editor")
            and self.semantic_editor.isVisible()
            and mode != "semantic"
            and not getattr(self.semantic_editor, "_rejecting", False)
        ):
            self.semantic_editor.reject()
        if hasattr(self, "page6_center_stack"):
            self.page6_center_stack.setCurrentIndex(0)
        if hasattr(self, "library") and hasattr(self.library, "set_active_editor_mode"):
            self.library.set_active_editor_mode(mode)

    def _on_semantic_editor_save_requested(self, payload: Any) -> None:
        self.semantic_save_requested.emit(payload)
        controller = getattr(self, "_controller", None)
        if controller is not None and hasattr(controller, "save_semantic_aoi"):
            controller.save_semantic_aoi(payload)
        self._set_definition_editor_mode("video")
        self._update_page6_actions()

    def _on_semantic_editor_cancel_requested(self) -> None:
        self._set_definition_editor_mode("video")
        self._update_page6_actions()

    def enabled_mapping_aoi_ids(self, recording_id: str | None = None) -> tuple[str, ...]:
        return self.library.enabled_mapping_aoi_ids(recording_id)

    def mapping_plan_settings(self) -> AoiCompositeMappingSettingsView:
        return self.library.mapping_plan_settings()

    def set_mapping_plan_preflight(self, preflight: Any) -> None:
        self.library.set_mapping_plan_preflight(preflight)

    def set_composite_matching_result(self, result: Any) -> None:
        self.library.set_composite_matching_result(result)

    set_matching_result = set_composite_matching_result

