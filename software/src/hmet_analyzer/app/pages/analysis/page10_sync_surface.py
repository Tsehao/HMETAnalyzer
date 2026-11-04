"""Penpot Page10 presentation surface for camera sync and spatial mapping.

The widget is deliberately presentation-only.  It exposes the existing
sync-preview intent signals and accepts the existing sync-preview DTOs, but it
does not create a new synchronization backend contract.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from math import gcd, isfinite
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionComboBox,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QGridLayout,
    QWidget,
)

from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    ANALYSIS_LIGHT_MUTED,
    ANALYSIS_LIGHT_SECONDARY,
    AnalysisLightGridContent,
    install_analysis_light_card_shadow,
    is_analysis_light_widget,
    paint_analysis_empty_hatch,
)
from hmet_analyzer.app.widgets.analysis_icons import AnalysisLineIcon
from hmet_analyzer.app.widgets.chevron_combo_box import ChevronComboBox
from hmet_analyzer.app.widgets.recording_batch_run_button import (
    RecordingBatchRunButton,
    RecordingSelectionItem,
)
from hmet_analyzer.app.widgets.recording_list import RecordingListPanel
from hmet_analyzer.app.widgets.resize_scheduler import (
    ResizeUpdateScheduler,
    is_interactive_resize_active,
    register_resize_sensitive_widget,
)
from hmet_analyzer.app.widgets.time_format import format_time_us
from hmet_analyzer.app.widgets.toggle_switch import ToggleSwitch
from hmet_analyzer.app.widgets.transport_row import SPEED_STEP_RATE_ITEMS
from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon
from hmet_analyzer.application.dto.common import ProgressView
from hmet_analyzer.application.dto.sync_preview import (
    AlignmentResultView,
    DecodedVideoFrame,
    EventSourceOptionView,
    ExternalSyncStateView,
    FramePresentationView,
    GazeTransferResultView,
    PlaybackState,
    RecordingVideoChoiceView,
    SceneVideoDescriptorView,
    SyncAlignmentRequestView,
    SyncPreviewSettingsView,
    SyncVideoPairView,
)

# Gap between the workspace's bottom card edge and the bottom of the page,
# matching the Golden (Event) page at its default size.
_PAGE10_BOTTOM_INSET = 16
# Top inset so the header bar and records card start at y=76 like the Golden page.
_PAGE10_TOP_INSET = 20
# Golden event-page recording row height (host widget) at the Golden card size.
_PAGE10_RECORDING_ROW_HEIGHT = 47


def _format_time_us(value_us: int | None) -> str:
    """Format a nullable duration to seconds (HH:MM:SS) without milliseconds."""
    return format_time_us(
        value_us,
        hours="always",
        subsecond="none",
        none_text="待接入",
        negative_as_none=True,
    )


def _format_aspect_ratio(width_px: int, height_px: int) -> str:
    """Return the source aspect ratio without assuming a camera preset.

    Page10 deliberately keeps a shared, fixed-size media viewport so the two
    panes can be compared side by side.  The decoded image is still drawn
    with ``KeepAspectRatio`` inside that viewport; this label reports the
    actual source ratio rather than calling every source ``16:9``.
    """
    width = int(width_px)
    height = int(height_px)
    if width <= 0 or height <= 0:
        return "—"
    divisor = gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


class _Page10VideoCanvas(QWidget):
    """Fixed media viewport with source-ratio-preserving frame rendering.

    Both Page10 panes receive the same allocated canvas geometry.  A source
    frame may be 4:3, 16:9, portrait, or another aspect ratio; it is fitted
    into the viewport with ``KeepAspectRatio`` and centered instead of being
    stretched or cropped.
    """

    _VALID_GAZE_COLOR = "#22C55E"
    _INVALID_GAZE_COLOR = "#EF4444"
    _GAZE_OUTER_RADIUS = 10
    _GAZE_CENTER_RADIUS = 3

    def __init__(
        self,
        title: str,
        *,
        external: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page10ExternalVideoCanvas" if external else "page10SceneVideoCanvas")
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._title = title
        self._external = external
        self._frame_index: int | None = None
        self._backend_connected = False
        self._external_available = False
        self._external_reason = ""
        self._frame_image: QImage | None = None
        self._scaled_frame_image: QImage | None = None
        self._scaled_frame_cache_key: tuple[int, int, int, int] | None = None
        self._frame_size: tuple[int, int] = (0, 0)
        self._source_size: tuple[int, int] = (0, 0)
        self._gaze_source_size: tuple[int, int] = (0, 0)
        self._image_rect: QRectF | None = None
        self._gaze_position: QPointF | None = None
        self._gaze_valid = True
        self._gaze_candidate_available = False
        self._gaze_manual_review_required = False
        self._gaze_mapping_valid: bool | None = None
        self._gaze_evidence_backed: bool | None = None
        self._gaze_mapping_reason: str | None = None
        self._gaze_trail: tuple[tuple[float, float, bool], ...] = ()
        self._gaze_enabled = True
        self._gaze_trail_enabled = True
        self._gaze_available = not external
        self._gaze_reason = ""
        register_resize_sensitive_widget(self)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return max(150, int(width * 9 / 16))

    def sizeHint(self) -> QSize:
        return QSize(480, 270)

    @property
    def image_rect(self) -> QRectF | None:
        """The last fitted source-image rect, excluding title/badge chrome."""
        return self._image_rect

    @property
    def media_rect(self) -> QRectF:
        """The fixed content rect used by both panes for media fitting."""
        return self._media_rect()

    def set_source_size(self, width_px: int, height_px: int) -> None:
        """Set source metadata used before the first decoded frame arrives."""
        self._source_size = (max(0, int(width_px)), max(0, int(height_px)))
        self._gaze_source_size = self._source_size
        self.update()

    def set_frame(
        self,
        frame: DecodedVideoFrame,
        gaze_position: QPointF | None = None,
        *,
        gaze_valid: bool = True,
        gaze_trail: Iterable[tuple[float, float, bool]] = (),
        candidate_available: bool | None = None,
        mapping_valid: bool | None = None,
        manual_review_required: bool = False,
        evidence_backed: bool | None = None,
        mapping_reason: str | None = None,
    ) -> None:
        """Paint the actual decoder frame; never synthesize a video image."""
        try:
            image = QImage(
                frame.bgra_bytes,
                frame.width_px,
                frame.height_px,
                frame.bytes_per_line,
                QImage.Format.Format_ARGB32,
            )
            self._frame_image = image.copy()
            self._scaled_frame_image = None
            self._scaled_frame_cache_key = None
            self._frame_size = (int(frame.width_px), int(frame.height_px))
            source_width = int(getattr(frame, "source_width_px", 0) or 0)
            source_height = int(getattr(frame, "source_height_px", 0) or 0)
            if source_width > 0 and source_height > 0:
                self._source_size = (source_width, source_height)
                self._gaze_source_size = self._source_size
            else:
                self._source_size = self._frame_size
                self._gaze_source_size = self._frame_size
        except (TypeError, ValueError):
            self._frame_image = None
            self._scaled_frame_image = None
            self._scaled_frame_cache_key = None
            self._frame_size = (0, 0)
        has_position = bool(
            gaze_position is not None
            and isfinite(float(gaze_position.x()))
            and isfinite(float(gaze_position.y()))
        )
        self._gaze_position = gaze_position if has_position else None
        self._gaze_valid = bool(gaze_valid)
        self._gaze_candidate_available = (
            has_position if candidate_available is None else bool(candidate_available) and has_position
        )
        self._gaze_manual_review_required = bool(manual_review_required)
        self._gaze_mapping_valid = mapping_valid
        self._gaze_evidence_backed = evidence_backed
        self._gaze_mapping_reason = str(mapping_reason) if mapping_reason else None
        provenance = []
        if self._gaze_candidate_available:
            provenance.append("注视映射候选")
            if self._gaze_manual_review_required:
                provenance.append("需人工复核")
            if mapping_valid is False:
                provenance.append("映射有效性：未通过")
            if evidence_backed is False:
                provenance.append("证据支持：否")
            if self._gaze_mapping_reason:
                provenance.append(self._gaze_mapping_reason)
        self.setToolTip(" · ".join(provenance))
        self._gaze_trail = tuple(gaze_trail)[-120:]
        self._frame_index = frame.frame_index
        self.update()

    def set_gaze_trail(
        self,
        points: Iterable[tuple[float, float, bool]],
    ) -> None:
        self._gaze_trail = tuple(points)[-120:]
        self.update()

    def set_backend_connected(self, connected: bool) -> None:
        self._backend_connected = bool(connected)
        self.update()

    def set_external_availability(self, available: bool, reason: str = "") -> None:
        self._external_available = bool(available)
        self._external_reason = reason
        self.update()

    def set_gaze_overlay(
        self,
        enabled: bool,
        *,
        available: bool | None = None,
        reason: str = "",
    ) -> None:
        self._gaze_enabled = bool(enabled)
        if available is not None:
            self._gaze_available = bool(available)
        self._gaze_reason = reason
        self.update()

    def set_gaze_trail_enabled(self, enabled: bool) -> None:
        self._gaze_trail_enabled = bool(enabled)
        self.update()

    def _media_rect(self) -> QRectF:
        return QRectF(0, 0, max(1.0, float(self.width())), max(1.0, float(self.height())))

    @staticmethod
    def _normalized_gaze(
        x: float,
        y: float,
        width_px: int,
        height_px: int,
    ) -> tuple[float, float] | None:
        """Normalize source-pixel or normalized gaze coordinates safely."""
        if width_px <= 0 or height_px <= 0:
            return None
        if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
            norm_x, norm_y = x, y
        else:
            norm_x, norm_y = x / width_px, y / height_px
        if not 0.0 <= norm_x <= 1.0 or not 0.0 <= norm_y <= 1.0:
            return None
        return norm_x, norm_y

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        resizing = is_interactive_resize_active()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, not resizing)
        light_theme = is_analysis_light_widget(self)
        if light_theme and self._frame_image is None:
            painter.fillRect(self.rect(), QColor(ANALYSIS_LIGHT_SECONDARY))
            paint_analysis_empty_hatch(painter, self.rect().adjusted(1, 1, -1, -1))
        else:
            painter.fillRect(self.rect(), QColor("#18181B"))

        inner = self._media_rect()
        self._image_rect = None

        if self._frame_image is not None:
            image_width = self._frame_image.width()
            image_height = self._frame_image.height()
            scaled_size = QSize(image_width, image_height).scaled(
                inner.size().toSize(),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            draw_width = max(1, scaled_size.width())
            draw_height = max(1, scaled_size.height())
            image_rect = QRectF(
                inner.left() + (inner.width() - draw_width) / 2.0,
                inner.top() + (inner.height() - draw_height) / 2.0,
                draw_width,
                draw_height,
            )
            self._image_rect = image_rect
            if resizing:
                # Let Qt sample the source image directly with fast filtering
                # during the drag; this avoids allocating a new scaled QImage
                # for every intermediate widget size.
                painter.drawImage(image_rect, self._frame_image)
            else:
                cache_key = (
                    int(self._frame_image.cacheKey()),
                    draw_width,
                    draw_height,
                    round(self.devicePixelRatioF() * 1000),
                )
                if self._scaled_frame_cache_key != cache_key:
                    self._scaled_frame_image = self._frame_image.scaled(
                        QSize(draw_width, draw_height),
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self._scaled_frame_cache_key = cache_key
                if self._scaled_frame_image is not None:
                    painter.drawImage(image_rect, self._scaled_frame_image)
            if self._gaze_enabled and self._gaze_available:
                width_px, height_px = self._gaze_source_size
                if self._gaze_trail_enabled and self._gaze_trail:
                    self._draw_gaze_trail(
                        painter,
                        image_rect,
                        width_px,
                        height_px,
                    )
                if self._gaze_position is not None and self._gaze_candidate_available:
                    normalized = self._normalized_gaze(
                        self._gaze_position.x(),
                        self._gaze_position.y(),
                        width_px,
                        height_px,
                    )
                    if normalized is not None:
                        norm_x, norm_y = normalized
                        center = QPointF(
                            image_rect.left() + norm_x * image_rect.width(),
                            image_rect.top() + norm_y * image_rect.height(),
                        )
                        self._draw_gaze_marker(
                            painter,
                            center,
                            self._gaze_valid,
                            manual_review_required=self._gaze_manual_review_required,
                        )
        elif self._external:
            if self._frame_image is None:
                painter.setPen(
                    QColor(ANALYSIS_LIGHT_MUTED if light_theme else "#8390A6")
                )
                message = "外部视频已发现\n等待首帧预览"
                if not self._external_available:
                    message = "外部视频不可用"
                    if self._external_reason:
                        message += f"\n{self._external_reason}"
                painter.drawText(inner, Qt.AlignmentFlag.AlignCenter, message)
        elif self._frame_image is None:
            painter.setPen(
                QColor(ANALYSIS_LIGHT_MUTED if light_theme else "#8390A6")
            )
            if self._frame_index is not None and self._backend_connected:
                painter.drawText(inner, Qt.AlignmentFlag.AlignCenter, "视频帧待接入")
            else:
                painter.drawText(inner, Qt.AlignmentFlag.AlignCenter, "视频预览待接入")
        painter.end()

    @staticmethod
    def _draw_gaze_marker(
        painter: QPainter,
        center: QPointF,
        valid: bool,
        *,
        manual_review_required: bool = False,
    ) -> None:
        """Use the same valid/invalid marker semantics as AoiFrameCanvas."""
        color = QColor(
            "#F59E0B"
            if manual_review_required
            else _Page10VideoCanvas._VALID_GAZE_COLOR
            if valid
            else _Page10VideoCanvas._INVALID_GAZE_COLOR
        )
        painter.setPen(QPen(color, 2))
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 90))
        painter.drawEllipse(
            center,
            _Page10VideoCanvas._GAZE_OUTER_RADIUS,
            _Page10VideoCanvas._GAZE_OUTER_RADIUS,
        )
        painter.setBrush(color)
        painter.drawEllipse(
            center,
            _Page10VideoCanvas._GAZE_CENTER_RADIUS,
            _Page10VideoCanvas._GAZE_CENTER_RADIUS,
        )
        if manual_review_required:
            painter.setPen(QPen(QColor("#1F1F1F"), 1))
            painter.drawText(center + QPointF(8, -8), "!")

    def _draw_gaze_trail(
        self,
        painter: QPainter,
        image_rect: QRectF,
        width_px: int,
        height_px: int,
    ) -> None:
        """Draw the shared AOI/EVT green-valid/red-invalid trail style."""
        if len(self._gaze_trail) < 2:
            return
        points: list[tuple[QPointF, bool]] = []
        for x, y, valid in self._gaze_trail:
            normalized = self._normalized_gaze(float(x), float(y), width_px, height_px)
            if normalized is None:
                continue
            norm_x, norm_y = normalized
            points.append((QPointF(
                image_rect.left() + norm_x * image_rect.width(),
                image_rect.top() + norm_y * image_rect.height(),
            ), bool(valid)))
        if len(points) < 2:
            return
        for index in range(1, len(points)):
            point0, valid0 = points[index - 1]
            point1, valid1 = points[index]
            alpha = max(24, min(150, round(150 * index / len(points))))
            color = QColor(
                _Page10VideoCanvas._VALID_GAZE_COLOR
                if valid0 and valid1
                else _Page10VideoCanvas._INVALID_GAZE_COLOR
            )
            color.setAlpha(alpha)
            painter.setPen(QPen(color, 2))

class _Page10EventItemDelegate(QStyledItemDelegate):
    """Paint Page10 dropdown rows matching the Page5 Golden Page popup style."""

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
            else "#3D3B35"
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


class _Page10ComboBox(ChevronComboBox):
    """Page10 dropdown matching the Page5 Golden Page popup and chevron style."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(28)
        self.setMinimumWidth(0)
        self.setMinimumContentsLength(0)
        popup_view = self.view()
        popup_view.setObjectName("page10DropdownPopupView")
        popup_view.setFrameShape(QFrame.Shape.NoFrame)
        popup_view.setProperty("analysisLightTheme", True)
        popup_view.setSpacing(2)
        self.setItemDelegate(_Page10EventItemDelegate(self))

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName("page10DropdownPopup")
            popup.setProperty("analysisLightTheme", True)
        super().showPopup()
        popup = self.view().window()
        if popup is None:
            return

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

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(ANALYSIS_LIGHT_MUTED), 1.5))
        x = self.width() - 16
        y = self.height() // 2 - 2
        painter.drawLine(x, y, x + 4, y + 4)
        painter.drawLine(x + 4, y + 4, x + 8, y)


class _Page10AdvancedPopup(QFrame):
    """Translucent floating shell for the alignment advanced settings card."""

    dismissed = Signal()
    SHADOW_MARGIN = 12

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint,
        )
        self.setObjectName("page10AdvancedPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet(
            "QFrame#page10AdvancedPopup { background: transparent; border: none; }"
        )
        self.last_hide_time = 0.0

        root = QVBoxLayout(self)
        margin = self.SHADOW_MARGIN
        root.setContentsMargins(margin, margin, margin, margin)
        root.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("page10AdvancedCard")
        self.card.setProperty("analysisLightTheme", True)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(52, 45, 31, 62))
        self.card.setGraphicsEffect(shadow)
        root.addWidget(self.card)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.last_hide_time = time.monotonic()
        super().hideEvent(event)
        self.dismissed.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)


class _Page10StatusLabel(QLabel):
    """Wrap operator status text and keep the full current message accessible."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)
        policy = QSizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        policy.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setToolTip(str(text))

    def setText(self, text: str) -> None:  # noqa: N802 - QLabel API
        raw_text = str(text)
        display_text = re.sub(
            r"\S{37,}",
            lambda match: "\u200b".join(
                match.group(0)[index : index + 36]
                for index in range(0, len(match.group(0)), 36)
            ),
            raw_text,
        )
        super().setText(display_text)
        self.setToolTip(raw_text)
        self.updateGeometry()


class Page10SyncSurface(QWidget):
    """Visible Page10 layout with the existing sync-preview data contract."""

    # Keep a transport slot above both media canvases.  The scene transport
    # controls live in the card toolbar, while the external controls live in
    # its pane; reserving the same slot prevents the latter from shifting its
    # canvas below the scene canvas.
    _TRANSPORT_ROW_HEIGHT = 29

    recording_selected = Signal(str)
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    external_play_requested = Signal()
    external_pause_requested = Signal()
    external_seek_frame_requested = Signal(int)
    external_step_frames_requested = Signal(int)
    speed_changed = Signal(float)
    gaze_overlay_changed = Signal(bool)
    settings_changed = Signal(object)  # SyncPreviewSettingsView
    mapping_requested = Signal()
    batch_mapping_requested = Signal(object)  # tuple[str, ...]
    event_source_selected = Signal(object)  # EventSourceOptionView
    mapping_cancel_requested = Signal()
    alignment_requested = Signal(object)  # SyncAlignmentRequestView
    batch_alignment_requested = Signal(object, object)  # SyncAlignmentRequestView, tuple[str, ...]
    alignment_confirmed = Signal(object)  # AlignmentResultView
    save_dataset_requested = Signal()
    source_identity_verification_requested = Signal()
    source_identity_verification_cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page10SyncSurface")
        from hmet_analyzer.app.widgets.recording_batch_run_button import (
            RecordingBatchRunButton as _RecordingBatchRunButton,
        )
        self._batch_button_cls = _RecordingBatchRunButton
        self._last_page10_viewport_metrics: tuple[int, ...] | None = None
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._update_after_resize_batch,
        )
        self._recording_choices: tuple[RecordingVideoChoiceView, ...] = ()
        self._active_recording_id: str | None = None
        self._selection_project_id: str | None = None
        self._selected_recording_ids: tuple[str, ...] = ()
        self._selection_initialized: bool = False
        self._user_cleared_selection: bool = False
        self._syncing_batch_buttons: bool = False
        self._external_videos_by_recording: dict[str, bool] = {}
        self._mapping_runs_by_recording: dict[str, Sequence[Any]] = {}
        self._sync_statuses_by_recording: dict[str, dict[str, bool]] = {}
        self._confirmed_alignments_by_recording: dict[str, AlignmentResultView] = {}
        self._calculated_alignments_by_recording: dict[str, AlignmentResultView] = {}
        self._source: SceneVideoDescriptorView | None = None
        self._sync_pair: SyncVideoPairView | None = None
        self._settings = SyncPreviewSettingsView()
        self._event_sources: tuple[EventSourceOptionView, ...] | None = None
        self._event_sources_recording_id: str | None = None
        self._current_alignment: AlignmentResultView | None = None
        self._calculated_alignment: AlignmentResultView | None = None
        self._gaze_transfer_state: GazeTransferResultView | None = None
        self._scene_playback_state = PlaybackState.EMPTY
        self._external_playback_state = PlaybackState.EMPTY
        self._sync_lock_active = False
        self._backend_connected = False
        self._mapping_available = False
        self._mapping_running = False
        self._has_mapping = False
        self._has_analysis_source = False
        self._dataset_saving = False
        self._source_identity_verification_running = False
        self._alignment_running = False
        self._alignment_confirmation_running = False
        self._scene_time_display_mode = "time"
        self._scene_current_timestamp_us = 0
        self._scene_current_frame_index = 0
        self._external_time_display_mode = "time"
        self._external_current_timestamp_us = 0
        self._external_current_frame_index = 0
        # A sync click may need to seek the action video before playback can
        # start.  Keep this state machine in the presentation layer so the
        # existing independent scene/external controller contracts remain
        # unchanged: both streams start only after their target frames have
        # actually been presented.
        self._sync_start_pending = False
        self._sync_target_scene_frame: int | None = None
        self._sync_target_external_frame: int | None = None
        self._sync_scene_seek_pending = False
        self._sync_external_seek_pending = False
        self._sync_seek_timeout = QTimer(self)
        self._sync_seek_timeout.setSingleShot(True)
        self._sync_seek_timeout.setInterval(5_000)
        self._sync_seek_timeout.timeout.connect(self._on_sync_seek_timeout)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("page10Scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.viewport().setObjectName("page10Viewport")
        self.scroll.viewport().setAutoFillBackground(False)
        # The viewport can change size without this page resizing (e.g. a
        # transient horizontal scrollbar during first layout); refit then too.
        self.scroll.viewport().installEventFilter(self)

        content = AnalysisLightGridContent()
        content.setObjectName("page10Content")
        content.setAutoFillBackground(False)
        self._analysis_light_grid_content = content
        content_layout = QVBoxLayout(content)
        # The Gemma4 strip is no longer part of the visible shell; only the
        # 12 px outer breathing margin remains on the right.
        # Bottom: the Golden (Event) page ends its cards 16 px above the
        # activity bar; this page's viewport reaches the bar directly.
        content_layout.setContentsMargins(0, _PAGE10_TOP_INSET, 12, _PAGE10_BOTTOM_INSET)
        content_layout.setSpacing(0)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Keep the Page 5 shell density: the recording rail begins at the
        # workspace top, while the Page 6 title and controls belong to the
        # wider synchronization workspace rather than floating above both.
        body = QWidget()
        body.setObjectName("page10Workspace")
        body.setMinimumWidth(1168)
        body.setMaximumWidth(16777215)
        body.setMinimumHeight(740)
        self._page10_workspace = body
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(12)
        body_layout.addWidget(self._build_recordings_card(), 0)

        main = QWidget()
        main.setObjectName("page10MainWorkspace")
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(8)
        main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._page10_main_layout = main_layout
        self._page10_header = self._build_header()
        self._page10_sync_control_bar = self._build_sync_control_bar()
        self._page10_sync_control_bar.hide()
        self._page10_player_card = self._build_player_card()
        self._page10_bottom_row = self._build_bottom_row()

        main_layout.addWidget(self._page10_header)
        main_layout.addWidget(self._page10_player_card)
        main_layout.addWidget(self._page10_bottom_row)
        body_layout.addWidget(main, 1)
        content_layout.addWidget(body, 0)

        self.scroll.setWidget(content)
        root.addWidget(self.scroll)

    @staticmethod
    def _apply_page10_shadow(widget: QWidget) -> None:
        install_analysis_light_card_shadow(widget)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._resize_update_scheduler.request()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        scroll = getattr(self, "scroll", None)
        if (
            scroll is not None
            and watched is scroll.viewport()
            and event.type() == QEvent.Type.Resize
            and hasattr(self, "_resize_update_scheduler")
        ):
            self._resize_update_scheduler.request()
        return super().eventFilter(watched, event)

    def hideEvent(self, event) -> None:  # noqa: N802
        popup = getattr(self, "page10AdvancedPopup", None)
        if popup is not None and popup.isVisible():
            popup.hide()
        super().hideEvent(event)

    def _update_after_resize_batch(self) -> None:
        self._update_page10_viewport_metrics()
        # QHBoxLayout distributes an odd remaining pixel to one side.  Apply
        # a one-pixel trailing gutter when needed so the two media panes keep
        # identical allocated canvas geometry at every window width.
        self._equalize_video_canvas_geometry()
        popup = getattr(self, "page10AdvancedPopup", None)
        if popup is not None and popup.isVisible():
            self._position_advanced_popup()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._update_page10_viewport_metrics()
        if hasattr(self, "scroll") and self.scroll.widget() is not None:
            self.scroll.widget().adjustSize()
        # A first show can lay out the scroll-area contents after the parent
        # resize event.  Re-run the one-pixel equalisation once the viewport
        # has a real geometry so the two panes never differ by a pixel.
        if getattr(self, "page10_video_layout", None) is not None:
            self.page10_video_layout.activate()
        self._equalize_video_canvas_geometry()
        QTimer.singleShot(0, self._equalize_video_canvas_geometry)

    def _update_page10_viewport_metrics(self) -> None:
        """Apply the real viewport height matching the Page5 Golden Page grid."""
        if not hasattr(self, "scroll") or not hasattr(self, "_page10_workspace"):
            return
        viewport_height = self.scroll.viewport().height()
        if viewport_height <= 0:
            return

        # Content has a 20 px top inset (header/records at y=76) and a 16 px
        # bottom inset so the card bottoms line up with the Golden page.
        workspace_height = max(740, viewport_height - _PAGE10_TOP_INSET - _PAGE10_BOTTOM_INSET)
        metrics = (workspace_height,)
        if metrics == self._last_page10_viewport_metrics:
            return
        self._last_page10_viewport_metrics = metrics
        compact = workspace_height < 770

        # Golden header bar is 32 px tall in both density modes.
        header_height = 32
        gap = 6 if compact else 8
        if hasattr(self, "_page10_main_layout"):
            self._page10_main_layout.setSpacing(gap)

        # Allocate secondary bottom controls to their natural form height (260–275 px),
        # then let the remaining elastic height expand the video canvases, matching Page 5.
        available_content = workspace_height - header_height - (gap * 2)
        bottom_height = min(275, max(260, round(workspace_height * 0.26)))
        video_height = max(390, available_content - bottom_height)
        # The external-view display row moved into the transport row, so the
        # canvas gets back its 36 px (32 px row + 4 px spacing) of chrome.
        canvas_height = max(200, video_height - 108)

        self._page10_workspace.setFixedHeight(workspace_height)
        if hasattr(self, "recording_browser"):
            self.recording_browser.resize_to_height(workspace_height)

        if hasattr(self, "_page10_header"):
            self._page10_header.setFixedHeight(header_height)
        if hasattr(self, "_page10_player_card"):
            self._page10_player_card.setFixedHeight(video_height)
        if hasattr(self, "page10_scene_video_panel"):
            self.page10_scene_video_panel.setFixedHeight(video_height)
        if hasattr(self, "page10_external_video_panel"):
            self.page10_external_video_panel.setFixedHeight(video_height)
        if hasattr(self, "page10_scene_video_canvas"):
            self.page10_scene_video_canvas.setFixedHeight(canvas_height)
        if hasattr(self, "page10_external_video_canvas"):
            self.page10_external_video_canvas.setFixedHeight(canvas_height)
        if hasattr(self, "_page10_bottom_row"):
            self._page10_bottom_row.setFixedHeight(bottom_height)
        if hasattr(self, "_page10_transform_card"):
            self._page10_transform_card.setFixedHeight(bottom_height)
        if hasattr(self, "_page10_alignment_card"):
            self._page10_alignment_card.setFixedHeight(bottom_height)
        if hasattr(self, "_page10_action_card"):
            self._page10_action_card.setFixedHeight(bottom_height)

    def _equalize_video_canvas_geometry(self) -> None:
        layout = getattr(self, "page10_video_layout", None)
        if layout is None:
            return
        layout.activate()
        layout_width = layout.geometry().width()
        if layout_width <= 0:
            return
        trailing_gutter = (layout_width - layout.spacing()) % 2
        margins = layout.contentsMargins()
        if margins.right() != trailing_gutter:
            layout.setContentsMargins(
                margins.left(),
                margins.top(),
                trailing_gutter,
                margins.bottom(),
            )
        headers = (
            getattr(self, "page10_scene_video_header", None),
            getattr(self, "page10_external_video_header", None),
        )
        title_labels = (
            getattr(self, "page10_scene_video_title_label", None),
            getattr(self, "page10_external_video_title_label", None),
        )
        if all(headers) and all(title_labels):
            natural_heights = []
            for header, title_label in zip(headers, title_labels):
                panel_layout = header.parentWidget().layout()
                if panel_layout is not None:
                    panel_layout.activate()
                header.layout().activate()
                width = max(1, title_label.width())
                height = title_label.heightForWidth(width)
                if height < 0:
                    height = title_label.sizeHint().height()
                natural_heights.append(
                    max(int(height), int(header.minimumSizeHint().height()))
                )
            common_height = max(natural_heights)
            for header in headers:
                if header.height() != common_height:
                    header.setFixedHeight(common_height)
            for header in headers:
                header.parentWidget().layout().activate()
            layout.activate()
        panels = (
            getattr(self, "page10_scene_video_panel", None),
            getattr(self, "page10_external_video_panel", None),
        )
        canvases = (
            getattr(self, "page10_scene_video_canvas", None),
            getattr(self, "page10_external_video_canvas", None),
        )
        if all(panels) and all(canvases) and panels[0].height() == panels[1].height():
            reserves = []
            for panel, canvas in zip(panels, canvases):
                panel.layout().activate()
                reserves.append(
                    max(0, panel.layout().sizeHint().height() - canvas.height())
                )
            available_canvas_height = min(panel.height() for panel in panels) - max(reserves)
            common_canvas_height = max(
                200,
                min(canvases[0].height(), available_canvas_height),
            )
            if common_canvas_height < canvases[0].height():
                for canvas in canvases:
                    canvas.setFixedHeight(common_canvas_height)
                for panel in panels:
                    panel.layout().activate()
                layout.activate()
        self._fit_page10_speed_combo_edit_fields()

    def _fit_page10_speed_combo_edit_fields(self) -> None:
        """Size both speed controls from their styled edit-field geometry."""

        for combo in (
            getattr(self, "page10_speed_combo", None),
            getattr(self, "page10_external_speed_combo", None),
        ):
            if combo is None or combo.count() == 0:
                continue
            combo.ensurePolished()
            option = QStyleOptionComboBox()
            combo.initStyleOption(option)
            option.rect = combo.rect()
            edit_field = combo.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox,
                option,
                QStyle.SubControl.SC_ComboBoxEditField,
                combo,
            )
            current_width = max(1, combo.width())
            chrome_width = max(0, current_width - edit_field.width())
            metrics = QFontMetrics(combo.font())
            longest_item = max(
                metrics.horizontalAdvance(combo.itemText(index))
                for index in range(combo.count())
            )
            required_width = max(64, longest_item + chrome_width + 4)
            if combo.width() != required_width:
                combo.setFixedWidth(required_width)

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setObjectName("page10Header")
        header.setFixedHeight(32)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        title = QLabel("摄像机同步与空间映射")
        title.setObjectName("page10Title")
        title.setWordWrap(False)
        title.setMinimumWidth(0)
        layout.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)

        subtitle = QLabel("通过时间轴对齐与空间特征映射实现双视角同步")
        subtitle.setObjectName("page10Subtitle")
        subtitle.setWordWrap(False)
        subtitle.setMinimumWidth(0)
        layout.addWidget(subtitle, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)

        self.page10_pending_badge = QLabel("待执行空间转移")
        self.page10_pending_badge.setObjectName("page10PendingBadge")
        layout.addWidget(self.page10_pending_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        self.page10_scene_chip = self._context_chip("场景 — / —")
        self.page10_trial_chip = self._context_chip("试次 — / —")
        self.page10_scene_chip.hide()
        self.page10_trial_chip.hide()
        return header

    @staticmethod
    def _context_chip(text: str) -> QLabel:
        chip = QLabel(text)
        chip.setObjectName("page10ContextChip")
        chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip.setMinimumHeight(32)
        return chip

    def _build_recordings_card(self) -> QWidget:
        self.recording_browser = RecordingListPanel(
            self,
            show_analysis_source_selector=False,
            panel_mode="sync",
            enable_shadow=False,
            golden_geometry=True,
            event_style=True,
        )
        self.recording_browser.setObjectName("page10RecordingsCard")
        # The Golden row height is derived from a 566 px card (47 px rows).
        # This card is taller, so the shared height formula would clamp rows
        # to 48 px; pin the Golden 47 px row height for this panel.
        self.recording_browser._recording_row_height = (
            lambda card_height=None: _PAGE10_RECORDING_ROW_HEIGHT
        )
        self._apply_page10_shadow(self.recording_browser)
        self.recording_browser.recording_selected.connect(self._on_browser_recording_selected)
        self.page10_recordings_list = self.recording_browser.list_widget
        self.page10_recordings_search = self.recording_browser.search
        self.page10_page_label = self.recording_browser.page_label
        return self.recording_browser

    def set_external_videos_by_recording(
        self, external_videos: Mapping[str, bool] | None
    ) -> None:
        self._external_videos_by_recording = dict(external_videos or {})
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_external_videos_by_recording(external_videos)
        self._refresh_batch_buttons()

    def set_mapping_runs_by_recording(
        self, mapping_runs: Mapping[str, Sequence[Any]] | None
    ) -> None:
        self._mapping_runs_by_recording = dict(mapping_runs or {})
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_mapping_runs_by_recording(mapping_runs)
        self._refresh_batch_buttons()

    def set_sync_statuses(
        self, statuses: Mapping[str, Mapping[str, bool]] | None
    ) -> None:
        self._sync_statuses_by_recording = {
            str(k): dict(v or {}) for k, v in (statuses or {}).items()
        }
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_sync_statuses(statuses)
        self._refresh_batch_buttons()

    def select_recording(self, recording_id: str) -> None:
        target = str(recording_id or "").strip()
        if not target:
            return
        self._active_recording_id = target
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_current_recording(target)
        if not self._selection_initialized and not self._user_cleared_selection:
            self._selected_recording_ids = [target]
            self._selection_initialized = True
        self._refresh_batch_buttons()

    def selected_recording_ids(self) -> list[str]:
        """Return the shared recording selection for Sync alignment and mapping."""
        if self._selected_recording_ids:
            return list(self._selected_recording_ids)
        if (
            not self._user_cleared_selection
            and self._active_recording_id
        ):
            return [self._active_recording_id]
        return []

    def set_selected_recording_ids(
        self,
        recording_ids: Sequence[str],
        *,
        emit_signal: bool = False,
    ) -> None:
        """Set the shared recording selection for both Sync batch buttons."""
        target_ids = [str(rid).strip() for rid in recording_ids if str(rid).strip()]
        choices = self._effective_recording_choices()
        if choices:
            valid_ids = {choice.recording_id for choice in choices}
            self._selected_recording_ids = [
                choice.recording_id
                for choice in choices
                if choice.recording_id in target_ids and choice.recording_id in valid_ids
            ]
        else:
            self._selected_recording_ids = list(dict.fromkeys(target_ids))
        self._selection_initialized = True
        self._user_cleared_selection = len(self._selected_recording_ids) == 0
        self._refresh_batch_buttons()
        if emit_signal and hasattr(self, "page10_auto_align_button"):
            self.page10_auto_align_button.selectionChanged.emit(
                list(self._selected_recording_ids)
            )

    def set_confirmed_alignment_for_recording(
        self, recording_id: str, alignment: AlignmentResultView | None
    ) -> None:
        """Record or clear confirmed alignment state for a specific recording."""
        rid = str(recording_id or "").strip()
        if not rid:
            return
        if (
            alignment is not None
            and str(getattr(alignment, "status", "")).casefold() == "ok"
        ):
            self._confirmed_alignments_by_recording[rid] = alignment
        else:
            self._confirmed_alignments_by_recording.pop(rid, None)
        self._refresh_batch_buttons()

    def _on_batch_selection_changed(self, selected_ids: list[str]) -> None:
        if self._syncing_batch_buttons:
            return
        self._selected_recording_ids = [
            str(rid).strip() for rid in selected_ids if str(rid).strip()
        ]
        self._selection_initialized = True
        self._user_cleared_selection = len(self._selected_recording_ids) == 0
        self._refresh_batch_buttons()

    def _effective_recording_choices(self) -> tuple[RecordingVideoChoiceView, ...]:
        if self._recording_choices:
            return self._recording_choices
        rec_id = (
            (self._source.recording_id if self._source is not None else "")
            or (self._sync_pair.recording_id if self._sync_pair is not None else "")
            or (self._active_recording_id or "")
        ).strip()
        if not rec_id:
            return ()
        project_id = (
            (self._source.project_id if self._source is not None else "")
            or (self._sync_pair.project_id if self._sync_pair is not None else "")
            or "prj_default"
        )
        display_label = (
            (self._source.display_label if self._source is not None else "")
            or rec_id
        )
        video_available = (
            bool(self._source.video_available) if self._source is not None else True
        )
        has_ext = bool(
            self._sync_pair is not None
            and self._sync_pair.action is not None
            and self._sync_pair.availability == "available"
        )
        return (
            RecordingVideoChoiceView(
                project_id=project_id,
                recording_id=rec_id,
                display_label=display_label,
                video_available=video_available,
                event_run_available=bool(self._event_sources),
                has_external_video=has_ext,
                mapping_available=bool(self._has_mapping),
            ),
        )

    def _refresh_batch_buttons(self) -> None:
        if self._syncing_batch_buttons:
            return
        if not hasattr(self, "page10_auto_align_button") or not hasattr(
            self, "page10_run_mapping_button"
        ):
            return
        self._syncing_batch_buttons = True
        try:
            choices = self._effective_recording_choices()
            if not choices:
                self.page10_auto_align_button.set_recordings(
                    (),
                    selected_recording_ids=(),
                    preserve_ineligible_selected=True,
                )
                self.page10_auto_align_button.setRunEnabled(
                    False, "等待场景视频与外部视频配对。"
                )
                self.page10_auto_align_button.setBusy(self._alignment_running)
                self.page10_run_mapping_button.set_recordings(
                    (),
                    selected_recording_ids=(),
                    preserve_ineligible_selected=True,
                )
                self.page10_run_mapping_button.setRunEnabled(
                    False, "同步页映射后端未在当前 AOI 任务中启用。"
                )
                self.page10_run_mapping_button.setBusy(self._mapping_running)
                return

            project_id = str(getattr(choices[0], "project_id", "") or "")
            if (
                project_id
                and self._selection_project_id
                and project_id != self._selection_project_id
            ):
                self._selected_recording_ids = []
                self._selection_initialized = False
                self._user_cleared_selection = False
                self._confirmed_alignments_by_recording.clear()
                self._calculated_alignments_by_recording.clear()
            if project_id:
                self._selection_project_id = project_id

            valid_ids = {choice.recording_id for choice in choices}
            if self._selected_recording_ids:
                self._selected_recording_ids = [
                    choice.recording_id
                    for choice in choices
                    if choice.recording_id in set(self._selected_recording_ids)
                ]
            if not self._selected_recording_ids and not self._user_cleared_selection:
                default_id = (
                    self._active_recording_id
                    if self._active_recording_id in valid_ids
                    else choices[0].recording_id
                )
                self._selected_recording_ids = [default_id]
                self._selection_initialized = True

            align_items: list[RecordingSelectionItem] = []
            mapping_items: list[RecordingSelectionItem] = []
            for choice in choices:
                rec_id = str(choice.recording_id)
                label = str(getattr(choice, "display_label", "") or rec_id)
                scene_ok = bool(getattr(choice, "video_available", True))
                if (
                    rec_id == self._active_recording_id
                    and self._source is not None
                    and self._source.recording_id == rec_id
                ):
                    scene_ok = bool(self._source.video_available)

                ext_ok = bool(
                    self._external_videos_by_recording.get(
                        rec_id, getattr(choice, "has_external_video", False)
                    )
                )
                if (
                    rec_id == self._active_recording_id
                    and self._sync_pair is not None
                    and self._sync_pair.recording_id == rec_id
                ):
                    ext_ok = bool(
                        self._sync_pair.action is not None
                        and self._sync_pair.availability == "available"
                    )

                align_eligible = bool(scene_ok and ext_ok)
                if align_eligible:
                    align_reason = ""
                elif not scene_ok:
                    align_reason = "场景视频不可用"
                elif (
                    rec_id == self._active_recording_id
                    and self._sync_pair is not None
                    and self._sync_pair.recording_id == rec_id
                    and self._sync_pair.unavailable_reason
                ):
                    align_reason = str(self._sync_pair.unavailable_reason)
                else:
                    align_reason = "未发现外部摄像机视频"

                align_items.append(
                    RecordingSelectionItem(
                        recording_id=rec_id,
                        display_name=label,
                        subtitle=rec_id if label != rec_id else "",
                        eligible=align_eligible,
                        disabled_reason=align_reason,
                    )
                )

                has_confirmed_alignment = bool(
                    rec_id in self._confirmed_alignments_by_recording
                    or (rec_id == self._active_recording_id and self._mapping_available)
                )
                ext_ok_for_mapping = bool(
                    ext_ok
                    or (
                        rec_id == self._active_recording_id
                        and self._mapping_available
                        and self._sync_pair is None
                    )
                )
                if rec_id == self._active_recording_id:
                    if (
                        self._event_sources is not None
                        and self._event_sources_recording_id == rec_id
                    ):
                        event_ok = self._selected_event_source() is not None
                    else:
                        event_ok = False
                else:
                    event_ok = bool(
                        getattr(choice, "event_run_available", False)
                        or getattr(choice, "gaze_available", True)
                    )

                map_eligible = bool(
                    scene_ok
                    and ext_ok_for_mapping
                    and has_confirmed_alignment
                    and event_ok
                )
                if map_eligible:
                    map_reason = ""
                elif not scene_ok:
                    map_reason = "场景视频不可用"
                elif not ext_ok_for_mapping:
                    map_reason = "未发现外部摄像机视频"
                elif not has_confirmed_alignment:
                    map_reason = self._unconfirmed_alignment_reason(rec_id)
                elif not event_ok:
                    map_reason = "请先选择当前 recording 可用的原厂 Event 或 Event Run"
                else:
                    map_reason = "不满足映射条件"

                mapping_items.append(
                    RecordingSelectionItem(
                        recording_id=rec_id,
                        display_name=label,
                        subtitle=rec_id if label != rec_id else "",
                        eligible=map_eligible,
                        disabled_reason=map_reason,
                    )
                )

            self.page10_auto_align_button.set_selection_items(
                align_items,
                selected_recording_ids=self._selected_recording_ids,
                active_recording_id=self._active_recording_id,
                preserve_ineligible_selected=True,
            )
            self.page10_auto_align_button.setRunEnabled(
                not self._alignment_running and not self._alignment_confirmation_running and not self._dataset_saving,
                "正在执行对齐计算…" if self._alignment_running else "",
            )
            self.page10_auto_align_button.setBusy(self._alignment_running)

            self.page10_run_mapping_button.set_selection_items(
                mapping_items,
                selected_recording_ids=self._selected_recording_ids,
                active_recording_id=self._active_recording_id,
                preserve_ineligible_selected=True,
            )
            self.page10_run_mapping_button.setRunEnabled(
                not self._mapping_running and not self._dataset_saving,
                "正在执行映射运算…"
                if self._mapping_running
                else ("正在构建外部分析源…" if self._dataset_saving else ""),
            )
            self.page10_run_mapping_button.setBusy(self._mapping_running)
        finally:
            self._syncing_batch_buttons = False

    def _unconfirmed_alignment_reason(self, recording_id: str) -> str:
        calculated = self._calculated_alignments_by_recording.get(recording_id)
        if calculated is None:
            return "请先完成起始帧对齐与校准"
        if getattr(calculated, "frame_sync_map_error", None):
            return f"逐帧对应表不可用：{calculated.frame_sync_map_error}"
        ambiguity = str(getattr(calculated, "ambiguity_reason", "") or "").strip()
        if ambiguity:
            return f"对齐结果需人工核对（{ambiguity}），请核对后点击确认应用"
        status = str(getattr(calculated, "status", "") or "").strip().casefold()
        if status not in {"ok", "accepted", "completed"}:
            return "对齐未成功，请重新运行起始帧对齐"
        return "对齐已完成，正在保存逐帧对应表…"

    def _on_browser_recording_selected(self, recording_id: str) -> None:
        if not recording_id:
            return
        self._active_recording_id = str(recording_id)
        if len(self._selected_recording_ids) <= 1:
            self._selected_recording_ids = [self._active_recording_id]
            self._selection_initialized = True
            self._user_cleared_selection = False
        self.recording_selected.emit(self._active_recording_id)

    def _build_sync_control_bar(self) -> QFrame:
        """Build the subject, display, and shared-sync control row."""
        card = QFrame()
        card.setObjectName("page10SyncControlBar")
        card.setFixedHeight(44)
        self._apply_page10_shadow(card)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(6)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.page10_current_subject_label = QLabel("当前被试：待接入")
        self.page10_current_subject_label.setObjectName("page10CurrentSubject")
        self.page10_current_subject_label.hide()
        self.page10_linked_badge = QLabel("双路时间轴联动 · 待接入")
        self.page10_linked_badge.setObjectName("page10LinkedBadge")
        self.page10_linked_badge.hide()

        self.page10_display_gaze_button = QPushButton("显示注视")
        self.page10_display_gaze_button.setObjectName("page10DisplayToggle")
        self.page10_display_gaze_button.setCheckable(True)
        self.page10_display_gaze_button.setChecked(True)
        toolbar.addWidget(self.page10_display_gaze_button)

        self.page10_display_trail_button = QPushButton("显示拖尾")
        self.page10_display_trail_button.setObjectName("page10DisplayToggle")
        self.page10_display_trail_button.setCheckable(True)
        self.page10_display_trail_button.setChecked(True)
        self.page10_display_trail_button.setAccessibleName("显示拖尾")
        toolbar.addWidget(self.page10_display_trail_button)
        toolbar.addStretch(1)

        self.page10_sync_lock_button = QPushButton("锁定同步")
        self.page10_sync_lock_button.setObjectName("page10SyncLockButton")
        self.page10_sync_lock_button.setCheckable(True)
        self.page10_sync_lock_button.setChecked(True)
        self.page10_sync_lock_button.setEnabled(False)
        self.page10_sync_lock_button.hide()

        # The existing switch remains the source of truth for the controller
        # contract.  The labelled Page 6 display pill above drives it.
        self.page10_gaze_overlay_toggle = ToggleSwitch(show_state_text=True)
        self.page10_gaze_overlay_toggle.setObjectName("page10GazeOverlayToggle")
        self.page10_gaze_overlay_toggle.setAccessibleName("显示注视叠加")
        self.page10_gaze_overlay_toggle.setChecked(True)
        self.page10_gaze_overlay_toggle.toggled.connect(self._handle_gaze_overlay_changed)
        self.page10_gaze_overlay_toggle.hide()
        self.page10_gaze_overlay_status = QLabel("场景可用 · 外部待转移")
        self.page10_gaze_overlay_status.setObjectName("page10GazeOverlayStatus")
        self.page10_gaze_overlay_status.hide()
        self.page10_display_gaze_button.toggled.connect(self._handle_gaze_overlay_changed)
        self.page10_display_trail_button.toggled.connect(self._handle_gaze_trail_changed)
        layout.addLayout(toolbar)
        return card

    def _build_player_card(self) -> QWidget:
        card = QWidget()
        card.setObjectName("page10PlayerCard")
        card.setFixedHeight(390)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        videos = QHBoxLayout()
        videos.setContentsMargins(0, 0, 0, 0)
        videos.setSpacing(12)
        self.page10_video_layout = videos
        scene_panel = self._build_video_panel(
            "眼动仪视角", external=False,
        )
        external_panel = self._build_video_panel(
            "外部摄像机视角", external=True,
        )
        self.page10_scene_video_panel = scene_panel
        self.page10_external_video_panel = external_panel
        videos.addWidget(scene_panel, 1)
        videos.addWidget(external_panel, 1)
        layout.addLayout(videos, 1)
        self.page10_player_card = card
        return card

    def _build_video_panel(self, title: str, *, external: bool) -> QFrame:
        panel = QFrame()
        panel.setObjectName("page10VideoCard")
        panel.setFixedHeight(390)
        self._apply_page10_shadow(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(4)

        header_widget = QWidget(panel)
        header_widget.setObjectName("page10VideoHeader")
        header = QHBoxLayout(header_widget)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("page10VideoTitle")
        title_label.setWordWrap(False)
        title_label.setMinimumWidth(0)
        header.addWidget(title_label)
        aspect = QLabel("—")
        aspect.setObjectName("page10AspectBadge")
        aspect.hide()
        header.addWidget(aspect)
        header.addStretch(1)
        status = QLabel("● 已就绪")
        status.setObjectName("page10VideoStatus")
        header.addWidget(status)
        layout.addWidget(header_widget)

        canvas = _Page10VideoCanvas(title, external=external)
        canvas.setFixedHeight(240)
        layout.addWidget(canvas)

        if not external:
            # Retain public handles for compatibility with older controller
            # signals; synchronization reports its state only in the action card.
            # This hidden row is not laid out, so both video panels share the
            # same chrome height.
            display_row = QWidget(panel)
            display_row.setObjectName("page10SceneDisplayRow")
            self.page10_source_identity_status = QLabel("", display_row)
            self.page10_source_identity_status.setObjectName("page10SourceIdentityStatus")
            self.page10_source_identity_button = QPushButton("", display_row)
            self.page10_source_identity_button.setObjectName("page10SourceIdentityButton")
            self.page10_source_identity_button.setEnabled(False)
            self.page10_source_identity_button.hide()
            self.page10_source_identity_status.hide()
            display_row.hide()
            self.page10_scene_display_row = display_row

        progress_row = QWidget()
        progress_row.setObjectName(
            "page10ExternalProgressRow" if external else "page10SceneProgressRow"
        )
        progress_row.setMinimumHeight(22)
        progress = QHBoxLayout(progress_row)
        progress.setContentsMargins(0, 0, 0, 0)
        progress.setSpacing(8)

        current_time = QLabel("00:00:00" if not external else "待接入")
        current_time.setObjectName("page10ExternalTime" if external else "page10SceneTime")
        current_time.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._set_page10_measured_label(current_time, current_time.text())
        progress.addWidget(current_time)

        timeline = QSlider(Qt.Orientation.Horizontal)
        timeline.setObjectName("page10ExternalTimeline" if external else "page10SceneTimeline")
        timeline.setRange(0, 0)
        timeline.setEnabled(False)
        progress.addWidget(timeline, 1)

        end_time = QLabel("00:00:00" if not external else "待接入")
        end_time.setObjectName("page10ExternalEndTime" if external else "page10SceneEndTime")
        end_time.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._set_page10_measured_label(end_time, end_time.text())
        progress.addWidget(end_time)

        layout.addWidget(progress_row)

        transport_row = QWidget()
        transport_row.setObjectName(
            "page10ExternalTransportRow" if external else "page10SceneTransportRow"
        )
        transport_row.setFixedHeight(30)
        controls = QHBoxLayout(transport_row)
        controls.setContentsMargins(0, 0, 0, 0)
        # Tighter gaps keep the external row (which also holds the gaze and
        # trail toggles) no wider than half the workspace, so both panels
        # stay the same size.
        controls.setSpacing(4)

        jump_start = QToolButton()
        jump_start.setObjectName(
            "page10ExternalPlaybackToolButton" if external else "page10PlaybackToolButton"
        )
        set_playback_icon(jump_start, "first_frame")
        jump_start.setFixedSize(30, 28)
        jump_start.setToolTip("跳到开头")
        jump_start.setAccessibleName("跳到开头")

        step_back = QToolButton()
        step_back.setObjectName(
            "page10ExternalPlaybackToolButton" if external else "page10PlaybackToolButton"
        )
        set_playback_icon(step_back, "previous_frame")
        step_back.setFixedSize(30, 28)
        step_back.setAccessibleName("上一帧")

        play = QToolButton()
        play.setObjectName("page10ExternalPlayButton" if external else "page10PlayButton")
        set_playback_icon(play, "play", primary=True)
        play.setProperty("playbackRole", "play")
        play.setFixedSize(30, 28)
        play.setAccessibleName("播放或暂停")

        step_forward = QToolButton()
        step_forward.setObjectName(
            "page10ExternalPlaybackToolButton" if external else "page10PlaybackToolButton"
        )
        set_playback_icon(step_forward, "next_frame")
        step_forward.setFixedSize(30, 28)
        step_forward.setAccessibleName("下一帧")

        jump_end = QToolButton()
        jump_end.setObjectName(
            "page10ExternalPlaybackToolButton" if external else "page10PlaybackToolButton"
        )
        set_playback_icon(jump_end, "last_frame")
        jump_end.setFixedSize(30, 28)
        jump_end.setToolTip("跳到结尾")
        jump_end.setAccessibleName("跳到结尾")

        # Reuse the Page10/Golden Page combo implementation so the speed
        # selector has the same separated popup, row delegate, and single
        # painted chevron as the other workspace dropdowns.
        speed_combo = _Page10ComboBox()
        speed_combo.setObjectName("page10SpeedCombo")
        speed_combo.setAccessibleName("播放速度")
        speed_combo.addItems(SPEED_STEP_RATE_ITEMS)
        speed_combo.setCurrentText("1.0×")
        speed_combo.setFixedHeight(28)
        speed_combo.setFixedWidth(64)

        time_frame_btn = QPushButton("时间")
        time_frame_btn.setObjectName("page10TimeFrameToggle")
        # Fixed width (the Golden 54 px) keeps the transport row's minimum
        # width independent of whether the stylesheet is applied.
        time_frame_btn.setFixedSize(54, 28)
        time_frame_btn.setCheckable(True)
        time_frame_btn.setToolTip("切换时间或帧数显示")

        controls.addWidget(jump_start)
        controls.addWidget(step_back)
        controls.addWidget(play)
        controls.addWidget(step_forward)
        controls.addWidget(jump_end)
        controls.addWidget(speed_combo)
        controls.addWidget(time_frame_btn)
        if external:
            # Gaze/trail display toggles share the transport row with the
            # external playback controls (buttons are created in the hidden
            # sync control bar and only re-parented here).
            self.page10_display_gaze_button.setFixedSize(64, 28)
            self.page10_display_trail_button.setFixedSize(64, 28)
            controls.addWidget(self.page10_display_gaze_button)
            controls.addWidget(self.page10_display_trail_button)
        controls.addStretch(1)

        if not external:
            sync_btn = QPushButton("同步播放")
            sync_btn.setObjectName("page10SyncPlayButton")
            sync_btn.setFixedHeight(28)
            sync_btn.setAccessibleName("双路同步播放")
            sync_btn.clicked.connect(self._handle_sync_play_pause)
            controls.addWidget(sync_btn)
            self.page10_sync_play_button = sync_btn

        layout.addWidget(transport_row)

        frame = QLabel()
        frame.hide()

        if external:
            self.page10_external_video_header = header_widget
            self.page10_external_video_title_label = title_label
            jump_start.clicked.connect(self._jump_external_to_start)
            step_back.clicked.connect(lambda: self._handle_external_step(-1))
            play.clicked.connect(self._handle_external_play_pause)
            step_forward.clicked.connect(lambda: self._handle_external_step(1))
            jump_end.clicked.connect(self._jump_external_to_end)
            time_frame_btn.toggled.connect(self._on_external_time_frame_toggled)
            timeline.sliderReleased.connect(
                lambda slider=timeline: self.external_seek_frame_requested.emit(slider.value())
            )
            self.page10_external_aspect_badge = aspect
            self.page10_external_status_label = status
            self.page10_external_transport_row = transport_row
            self.page10_external_progress_row = progress_row
            self.page10_external_video_canvas = canvas
            self.page10_external_timeline = timeline
            self.page10_external_time_label = current_time
            self.page10_external_frame_label = frame
            self.page10_external_end_time_label = end_time
            self.page10_external_step_back_button = step_back
            self.page10_external_play_button = play
            self.page10_external_step_forward_button = step_forward
            self.page10_external_jump_start_button = jump_start
            self.page10_external_jump_end_button = jump_end
            self.page10_external_time_frame_button = time_frame_btn
            self.page10_external_speed_combo = speed_combo
        else:
            self.page10_scene_video_header = header_widget
            self.page10_scene_video_title_label = title_label
            jump_start.clicked.connect(self._jump_scene_to_start)
            step_back.clicked.connect(lambda: self._handle_scene_step(-1))
            play.clicked.connect(self._handle_play_pause)
            step_forward.clicked.connect(lambda: self._handle_scene_step(1))
            jump_end.clicked.connect(self._jump_scene_to_end)
            speed_combo.currentTextChanged.connect(self._handle_speed_changed)
            time_frame_btn.toggled.connect(self._on_scene_time_frame_toggled)
            timeline.sliderReleased.connect(
                lambda slider=timeline: self.seek_frame_requested.emit(slider.value())
            )
            self.page10_scene_aspect_badge = aspect
            self.page10_scene_status_label = status
            self.page10_scene_transport_row = transport_row
            self.page10_scene_progress_row = progress_row
            self.page10_scene_video_canvas = canvas
            self.page10_scene_timeline = timeline
            self.page10_scene_time_label = current_time
            self.page10_scene_frame_label = frame
            self.page10_scene_end_time_label = end_time
            self.page10_step_back_button = step_back
            self.page10_play_button = play
            self.page10_step_forward_button = step_forward
            self.page10_jump_start_button = jump_start
            self.page10_jump_end_button = jump_end
            self.page10_speed_combo = speed_combo
            self.page10_scene_time_frame_button = time_frame_btn
        return panel

    def _build_bottom_row(self) -> QWidget:
        row = QWidget()
        row.setObjectName("page10BottomRow")
        row.setMinimumHeight(260)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self._page10_transform_card = self._build_transform_card()
        self._page10_alignment_card = self._build_alignment_card()
        self._page10_action_card = self._build_action_card()
        layout.addWidget(self._page10_alignment_card, 1)
        layout.addWidget(self._page10_transform_card, 1)
        layout.addWidget(self._page10_action_card, 1)
        self.page10_bottom_row = row
        return row

    def _card_heading(
        self, title: str, subtitle: str, icon_kind: str, *, show_subtitle: bool = True,
    ) -> QWidget:
        """Card title row; compact cards move the subtitle into a tooltip."""
        heading = QWidget()
        heading.setMinimumHeight(40 if show_subtitle else 0)
        layout = QHBoxLayout(heading)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        icon = AnalysisLineIcon(
            icon_kind,
            18,
            color=ANALYSIS_LIGHT_ACCENT,
            active_color=ANALYSIS_LIGHT_ACCENT,
        )
        icon.setFixedSize(18, 18)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(2)
        copy.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_label = QLabel(title)
        title_label.setObjectName("page10CardTitle")
        title_label.setWordWrap(True)
        copy.addWidget(title_label)

        if show_subtitle:
            subtitle_label = QLabel(subtitle)
            subtitle_label.setObjectName("page10CardSubtitle")
            subtitle_label.setWordWrap(True)
            copy.addWidget(subtitle_label)
        else:
            title_label.setToolTip(subtitle)
        layout.addLayout(copy, 1)
        return heading

    def _build_transform_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("page10TransformCard")
        card.setMinimumHeight(260)
        from PySide6.QtWidgets import QSizePolicy
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.MinimumExpanding)
        self._apply_page10_shadow(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 10, 16, 8)
        layout.setSpacing(3)
        layout.addWidget(self._card_heading(
            "V2 映射参数设置",
            "映射参数进入 provenance；叠加开关只影响预览",
            "target",
            show_subtitle=False,
        ))

        label = QLabel("映射阶段")
        label.setObjectName("page10FieldLabel")
        layout.addWidget(label)
        self.page10_transform_combo = _Page10ComboBox()
        self.page10_transform_combo.setObjectName("page10TransformCombo")
        self.page10_transform_combo.setFixedHeight(28)
        self.page10_transform_combo.addItem("V2 P0 · 标准证据链", "p0")
        self.page10_transform_combo.addItem("V2 P2 · 受限修复（高级）", "p2")
        self.page10_transform_combo.setAccessibleName("V2 映射阶段")
        self.page10_transform_combo.setToolTip(
            "P0 使用 fixation-centric V2 标准门控；P2 允许受限边界修复，"
            "仅建议在 QA/人工复核流程中使用。"
        )
        self.page10_transform_combo.currentIndexChanged.connect(
            self._on_mapping_phase_changed
        )
        layout.addWidget(self.page10_transform_combo)

        profile_header = QHBoxLayout()
        profile_header.setContentsMargins(0, 0, 0, 0)
        profile_header.setSpacing(8)
        profile_label = QLabel("运行输出策略")
        profile_label.setObjectName("page10FieldLabel")
        profile_header.addWidget(profile_label)
        profile_header.addStretch(1)
        self.page10_output_profile_hint = QLabel()
        self.page10_output_profile_hint.setObjectName("page10OutputProfileHint")
        self.page10_output_profile_hint.setWordWrap(True)
        self.page10_output_profile_hint.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        profile_header.addWidget(self.page10_output_profile_hint)
        layout.addLayout(profile_header)

        output_profiles = (
            (
                "标准 QA",
                "标准 QA（视频 + 调试帧）",
                "生成叠加视频与 QA 调试帧。",
            ),
            (
                "结果表",
                "结果表（无叠加视频）",
                "保留映射结果表，不生成叠加视频。",
            ),
            (
                "快速预览",
                "快速预览（无视频/调试帧）",
                "不生成视频或调试帧产物。",
            ),
        )
        self._page10_output_profile_hints = (
            "视频 + QA 调试帧",
            "无叠加视频",
            "无视频 / 调试帧",
        )
        segment = QHBoxLayout()
        segment.setContentsMargins(0, 0, 0, 0)
        segment.setSpacing(4)
        self.page10_sampling_group = QButtonGroup(self)
        for index, (text, accessible_name, description) in enumerate(output_profiles):
            button = QPushButton(text)
            button.setObjectName("page10SegmentButton")
            button.setCheckable(True)
            button.setChecked(index == 0)
            button.setFixedHeight(28)
            button.setMinimumWidth(0)
            button.setAccessibleName(accessible_name)
            button.setAccessibleDescription(description)
            button.setToolTip(f"{accessible_name}\n{description}")
            self.page10_sampling_group.addButton(button, index)
            segment.addWidget(button, 1)
        self.page10_sampling_group.setExclusive(True)
        self.page10_sampling_group.idClicked.connect(
            self._on_mapping_output_profile_changed
        )
        layout.addLayout(segment)
        self._update_mapping_output_profile_hint(0)

        mapping_mode_label = QLabel("空间映射模式")
        mapping_mode_label.setObjectName("page10FieldLabel")
        layout.addWidget(mapping_mode_label)
        self.page10_mapping_mode_combo = _Page10ComboBox()
        self.page10_mapping_mode_combo.setObjectName("page10MappingModeCombo")
        self.page10_mapping_mode_combo.setFixedHeight(28)
        self.page10_mapping_mode_combo.addItem(
            "跨注视点关键帧 MASt3R（推荐：复用相邻注视点匹配，最快）",
            "cross_fixation_keyframe_mast3r",
        )
        self.page10_mapping_mode_combo.addItem(
            "关键帧 MASt3R + 局部光流验证",
            "keyframe_mast3r",
        )
        self.page10_mapping_mode_combo.addItem("逐样本 MASt3R（仅注视区间）", "samplewise_mast3r")
        self.page10_mapping_mode_combo.addItem(
            "逐样本 MASt3R + 多视觉控制点 CoTracker",
            "visual_control_cotracker",
        )
        self.page10_mapping_mode_combo.addItem("旧版锚点追踪（兼容）", "legacy_anchor_tracking")
        self.page10_mapping_mode_combo.setAccessibleName("空间注视映射模式")
        self.page10_mapping_mode_combo.setToolTip(
            "跨注视点关键帧（推荐）：相邻注视区间在 1 秒内复用近期 MASt3R 匹配并以双路光流验证，显著减少 MASt3R 次数，速度最快。"
            "关键帧模式保持原有注视计算，在单个注视区间内通过双视图局部光流验证复用控制点，验证失败时刷新 MASt3R。"
            "逐样本模式对每个注视阶段的样本独立运行 MASt3R，最慢但最直接。"
            "多视觉控制点模式仅在两路画面与拟合质量通过检查时复用并更新变换，"
            "否则重新运行 MASt3R。旧版模式用于兼容和复现历史锚点追踪结果。"
        )
        self.page10_mapping_mode_combo.currentIndexChanged.connect(
            self._on_mapping_mode_changed
        )
        layout.addWidget(self.page10_mapping_mode_combo)

        accuracy_row = QHBoxLayout()
        accuracy_row.setContentsMargins(0, 0, 0, 0)
        accuracy_label = QLabel("P2 RANSAC 阈值")
        accuracy_label.setObjectName("page10FieldLabel")
        accuracy_label.setAccessibleName("P2 局部 Homography RANSAC 阈值（归一化）")
        accuracy_label.setToolTip("P2 局部 Homography RANSAC 阈值（归一化）")
        accuracy_row.addWidget(accuracy_label, 1)
        self.page10_ransac_value = QLabel("阈值 0.025")
        self.page10_ransac_value.setObjectName("page10AccentValue")
        accuracy_row.addWidget(self.page10_ransac_value)
        layout.addLayout(accuracy_row)

        self.page10_ransac_slider = QSlider(Qt.Orientation.Horizontal)
        self.page10_ransac_slider.setObjectName("page10RansacSlider")
        # V2 consumes a normalized residual threshold, not a pixel tolerance.
        # Store thousandths in the slider to keep the UI precise.
        self.page10_ransac_slider.setRange(10, 50)
        self.page10_ransac_slider.setValue(25)
        self.page10_ransac_slider.setAccessibleName("P2 局部 RANSAC 归一化阈值")
        self.page10_ransac_slider.setToolTip(
            "仅 P2 使用；调节归一化局部 Homography RANSAC 阈值（0.010 ~ 0.050）。"
            "P0 不使用此参数。"
        )
        self.page10_ransac_slider.setFixedHeight(16)
        self.page10_ransac_slider.valueChanged.connect(self._on_ransac_slider_changed)
        layout.addWidget(self.page10_ransac_slider)

        bounds = QHBoxLayout()
        low = QLabel("0.010（严格）")
        high = QLabel("0.050（宽松）")
        for widget in (low, high):
            widget.setObjectName("page10RangeLabel")
            widget.setFixedHeight(14)
        bounds.addWidget(low)
        bounds.addStretch()
        bounds.addWidget(high)
        layout.addLayout(bounds)
        self._update_mapping_phase_controls()
        return card

    def _on_mapping_phase_changed(self, index: int) -> None:
        phase = str(self.page10_transform_combo.itemData(index) or "p0")
        if phase not in {"p0", "p2"}:
            phase = "p0"
        self._settings = replace(self._settings, mapping_phase=phase)
        self._update_mapping_phase_controls()
        self.settings_changed.emit(self._settings)

    def _on_mapping_output_profile_changed(self, button_id: int) -> None:
        profile = {
            0: "standard",
            1: "results_only",
            2: "preview",
        }.get(int(button_id), "standard")
        self._update_mapping_output_profile_hint(button_id)
        self._settings = replace(self._settings, mapping_output_profile=profile)
        self.settings_changed.emit(self._settings)

    def _update_mapping_output_profile_hint(self, button_id: int) -> None:
        index = int(button_id)
        if index < 0 or index >= len(self._page10_output_profile_hints):
            index = 0
        text = self._page10_output_profile_hints[index]
        self.page10_output_profile_hint.setText(text)
        self.page10_output_profile_hint.setToolTip(text)

    def _on_mapping_mode_changed(self, index: int) -> None:
        mode = str(self.page10_mapping_mode_combo.itemData(index) or "keyframe_mast3r")
        if mode not in {
            "samplewise_mast3r",
            "keyframe_mast3r",
            "cross_fixation_keyframe_mast3r",
            "visual_control_cotracker",
            "legacy_anchor_tracking",
        }:
            mode = "samplewise_mast3r"
        self._settings = replace(
            self._settings,
            mapping_mode=mode,
            enable_cotracker=mode in {"visual_control_cotracker", "legacy_anchor_tracking"},
        )
        self.settings_changed.emit(self._settings)

    def _on_ransac_slider_changed(self, value: int) -> None:
        threshold = value / 1000.0
        self.page10_ransac_value.setText(f"阈值 {threshold:.3f}")
        self._settings = replace(
            self._settings,
            local_homography_ransac_threshold_norm=threshold,
        )
        self.settings_changed.emit(self._settings)

    def _update_mapping_phase_controls(self) -> None:
        is_p2 = self.page10_transform_combo.currentData() == "p2"
        self.page10_ransac_slider.setEnabled(bool(is_p2))
        if is_p2:
            self.page10_ransac_slider.setToolTip(
                "P2 生效：归一化局部 Homography RANSAC 阈值（0.010 ~ 0.050）。"
            )
        else:
            self.page10_ransac_slider.setToolTip(
                "P0 不使用此参数；切换到 P2 后才会进入实际映射请求。"
            )

    def _handle_event_source_changed(self, index: int) -> None:
        source = self.page10_event_source_combo.itemData(index)
        if not isinstance(source, EventSourceOptionView):
            self._update_mapping_action_enabled()
            return
        self._settings = replace(
            self._settings,
            selected_event_run_id=source.event_run_id,
            selected_event_source_kind=source.source_kind,
            selected_event_source_id=source.source_id,
        )
        self._update_mapping_action_enabled()
        self.event_source_selected.emit(source)

    def _build_alignment_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("page10AlignmentCard")
        card.setMinimumHeight(260)
        from PySide6.QtWidgets import QSizePolicy
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.MinimumExpanding)
        self._apply_page10_shadow(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(4)
        
        layout.addWidget(self._card_heading(
            "视频起始帧对齐与校准",
            "支持手动指定或通过特征点自动计算起始帧",
            "document",
            show_subtitle=False,
        ))
        
        # 1. Side-by-side starting-frame inputs
        frames_layout = QHBoxLayout()
        frames_layout.setContentsMargins(0, 0, 0, 0)
        frames_layout.setSpacing(8)
        frames_layout.addWidget(self._frame_input_row(
            "眼动仪视频起始帧", "page10SceneFrameEdit", "page10SceneFrameTime",
        ))
        frames_layout.addWidget(self._frame_input_row(
            "外部摄像机起始帧", "page10ExternalFrameEdit", "page10ExternalFrameTime",
        ))
        layout.addLayout(frames_layout)
        
        # Keep the matching range on its own row so it remains readable at the
        # narrower width of the first card.
        match_range_layout = QHBoxLayout()
        match_range_layout.setContentsMargins(0, 0, 0, 0)
        match_range_layout.setSpacing(8)
        match_range_label = QLabel("匹配范围")
        match_range_label.setObjectName("page10FieldLabel")
        match_range_layout.addWidget(match_range_label)
        self.page10InitialWindowCombo = _Page10ComboBox()
        self.page10InitialWindowCombo.setObjectName("page10InitialWindowCombo")
        self.page10InitialWindowCombo.addItem("前 30 秒 (推荐快速)", 30.0)
        self.page10InitialWindowCombo.addItem("前 60 秒", 60.0)
        self.page10InitialWindowCombo.addItem("前 120 秒", 120.0)
        self.page10InitialWindowCombo.addItem("全视频", -1.0)
        match_range_layout.addWidget(self.page10InitialWindowCombo, 1)
        layout.addLayout(match_range_layout)

        # Drift behavior retains its existing enabled value. Its advanced
        # settings remain independently collapsible, with the Golden chevron
        # treatment applied by the Page10-scoped stylesheet.
        core_params_layout = QHBoxLayout()
        core_params_layout.setContentsMargins(0, 0, 0, 0)
        core_params_layout.setSpacing(8)
        self.page10EnableCheckpointsCheck = QCheckBox("长视频漂移补偿")
        self.page10EnableCheckpointsCheck.setChecked(True)
        core_params_layout.addWidget(self.page10EnableCheckpointsCheck)
        self.page10AdvancedToggle = QPushButton("高级参数 ▸")
        self.page10AdvancedToggle.setObjectName("page10AdvancedToggle")
        self.page10AdvancedToggle.setFlat(True)
        self.page10AdvancedToggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page10AdvancedToggle.setAccessibleName("高级参数")
        core_params_layout.addStretch(1)
        core_params_layout.addWidget(self.page10AdvancedToggle)
        layout.addLayout(core_params_layout)
        
        # The advanced settings live in a separate popup so opening them never
        # changes the alignment card, workspace, or scroll-area geometry.
        self.page10AdvancedPopup = _Page10AdvancedPopup(self)
        self.page10AdvancedCard = self.page10AdvancedPopup.card
        self._page10_advanced_expanded = False
        advanced_card_layout = QVBoxLayout(self.page10AdvancedCard)
        advanced_card_layout.setContentsMargins(12, 8, 12, 10)
        advanced_card_layout.setSpacing(8)

        advanced_heading = QHBoxLayout()
        advanced_heading.setContentsMargins(0, 0, 0, 0)
        advanced_heading.setSpacing(8)
        advanced_title = QLabel("高级参数")
        advanced_title.setObjectName("page10AdvancedTitle")
        advanced_heading.addWidget(advanced_title)
        advanced_heading.addStretch(1)
        self.page10AdvancedCloseButton = QToolButton()
        self.page10AdvancedCloseButton.setObjectName("page10AdvancedCloseButton")
        self.page10AdvancedCloseButton.setText("×")
        self.page10AdvancedCloseButton.setFixedSize(24, 24)
        self.page10AdvancedCloseButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page10AdvancedCloseButton.setAccessibleName("关闭高级参数")
        self.page10AdvancedCloseButton.setToolTip("关闭高级参数")
        self.page10AdvancedCloseButton.clicked.connect(self.page10AdvancedPopup.hide)
        advanced_heading.addWidget(self.page10AdvancedCloseButton)
        advanced_card_layout.addLayout(advanced_heading)

        advanced_fields = QWidget(self.page10AdvancedCard)
        advanced_fields.setObjectName("page10AdvancedFields")
        adv_layout = QGridLayout(advanced_fields)
        adv_layout.setContentsMargins(0, 0, 0, 0)
        adv_layout.setHorizontalSpacing(12)
        adv_layout.setVerticalSpacing(8)
        advanced_card_layout.addWidget(advanced_fields)

        advanced_parameters = (
            ("抽样间隔", "page10CheckpointIntervalCombo", "2分钟", 120.0,
             (("5分钟", 300.0), ("10分钟", 600.0))),
            ("检测时长", "page10CheckpointWindowCombo", "15秒", 15.0,
             (("10秒", 10.0), ("25秒", 25.0))),
            ("静止灵敏度", "page10MotionSigmaCombo", "标准 2.0σ", 2.0,
             (("敏感 1.5σ", 1.5), ("宽松 2.5σ", 2.5))),
            ("最大时差", "page10MaxOffsetCombo", "30秒", 30.0,
             (("60秒", 60.0), ("120秒", 120.0))),
        )
        self.page10_alignment_advanced_combos: list[_Page10ComboBox] = []
        for index, (label_text, object_name, first_text, first_data, rest) in enumerate(
            advanced_parameters
        ):
            field = QWidget(advanced_fields)
            field_layout = QVBoxLayout(field)
            field_layout.setContentsMargins(0, 0, 0, 0)
            field_layout.setSpacing(2)
            label = QLabel(label_text, field)
            label.setObjectName("page10FieldLabel")
            combo = _Page10ComboBox(field)
            combo.setObjectName(object_name)
            combo.addItem(first_text, first_data)
            for option_text, option_data in rest:
                combo.addItem(option_text, option_data)
            field_layout.addWidget(label)
            field_layout.addWidget(combo)
            self.page10_alignment_advanced_combos.append(combo)
            adv_layout.addWidget(field, index // 2, index % 2)

        self.page10CheckpointIntervalCombo = self.page10_alignment_advanced_combos[0]
        self.page10CheckpointWindowCombo = self.page10_alignment_advanced_combos[1]
        self.page10MotionSigmaCombo = self.page10_alignment_advanced_combos[2]
        self.page10MaxOffsetCombo = self.page10_alignment_advanced_combos[3]

        # Keep these public controls explicit for the existing request builder.
        self.page10AdvancedToggle.setText("高级参数 ▸")

        # The prior four-column label/control grid left each combo too narrow
        # to show its options. The two-column field grid above keeps every
        # label and trigger at a useful width in the floating card.
        
        # Toggle logic
        self.page10AdvancedToggle.clicked.connect(self._toggle_advanced_parameters)
        self.page10AdvancedPopup.dismissed.connect(self._on_advanced_popup_dismissed)
        
        # 5. Keep Action Buttons at the Bottom
        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(8)

        self.page10_auto_align_button = RecordingBatchRunButton(
            "自动特征匹配对齐起始帧",
            fixed_height=32,
            border_radius=6,
            object_name="page10AutoAlignButton",
            parent=self,
        )
        self.page10_auto_align_button.setAccessibleName("批量运行自动对齐")
        self.page10_auto_align_button.right_button.setToolTip("批量运行自动对齐")
        self.page10_auto_align_button.setRunEnabled(False, "等待场景视频与外部视频配对。")
        self.page10_auto_align_button.setToolTip("等待场景视频与外部视频配对。")
        self.page10_auto_align_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.page10_auto_align_button.selectionChanged.connect(
            self._on_batch_selection_changed
        )

        self.page10_confirm_align_button = QPushButton("确认")
        self.page10_confirm_align_button.setObjectName("page10ConfirmAlignButton")
        self.page10_confirm_align_button.setEnabled(False)
        self.page10_confirm_align_button.setToolTip("确认起始帧对齐并应用到双路播放器。")
        self.page10_confirm_align_button.setFixedHeight(32)
        self.page10_confirm_align_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        button_row.addWidget(self.page10_auto_align_button, 2)
        button_row.addWidget(self.page10_confirm_align_button, 1)
        layout.addLayout(button_row)

        self.page10_match_confidence_label = QLabel("时间对齐置信度：待计算")
        self.page10_match_confidence_label.setObjectName("page10MatchConfidenceLabel")
        self.page10_match_confidence_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page10_match_confidence_label.setWordWrap(True)
        layout.addWidget(self.page10_match_confidence_label)
        self.page10_alignment_result_label = QLabel("尚未计算时间对齐")
        self.page10_alignment_result_label.setObjectName("page10AlignmentResultLabel")
        self.page10_alignment_result_label.setWordWrap(True)
        self.page10_alignment_result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.page10_alignment_result_label)
        # Keep the compact fields attached to the heading; any minimum-height
        # slack belongs below the action and status controls.
        layout.addStretch(1)

        self.page10_auto_align_button.clicked.connect(self._handle_alignment_requested)
        self.page10_confirm_align_button.clicked.connect(self._handle_confirm_alignment)
        return card

    def _toggle_advanced_parameters(self) -> None:
        popup = self.page10AdvancedPopup
        if popup.isVisible():
            popup.hide()
            return
        if time.monotonic() - popup.last_hide_time < 0.15:
            return

        self._page10_advanced_expanded = True
        self.page10AdvancedToggle.setText("高级参数 ▾")
        self._position_advanced_popup()
        popup.show()
        popup.raise_()

    def _on_advanced_popup_dismissed(self) -> None:
        self._page10_advanced_expanded = False
        if hasattr(self, "page10AdvancedToggle"):
            self.page10AdvancedToggle.setText("高级参数 ▸")

    def _position_advanced_popup(self) -> None:
        """Place the island beside its trigger within the visible app window."""
        popup = self.page10AdvancedPopup
        trigger = self.page10AdvancedToggle
        top_level = self.window()
        bounds = top_level.frameGeometry()
        screen = trigger.screen() or self.screen()
        if screen is not None:
            screen_bounds = screen.availableGeometry()
            if bounds.isValid():
                bounds = bounds.intersected(screen_bounds)
            if bounds.isEmpty():
                bounds = screen_bounds

        margin = 8
        width = max(360, self.page10AdvancedCard.sizeHint().width() + 24)
        width = min(width, max(1, bounds.width() - margin * 2))
        popup.setFixedWidth(width)
        popup.setMaximumHeight(max(1, bounds.height() - margin * 2))
        popup.layout().activate()
        popup.adjustSize()
        popup_height = popup.height()

        trigger_origin = trigger.mapToGlobal(QPoint(0, 0))
        trigger_right = trigger_origin.x() + trigger.width()
        x = trigger_right - popup.width()
        x = max(
            bounds.left() + margin,
            min(x, bounds.right() - popup.width() - margin + 1),
        )

        below_y = trigger_origin.y() + trigger.height() + 6
        above_y = trigger_origin.y() - popup_height - 6
        if below_y + popup_height <= bounds.bottom() - margin + 1:
            y = below_y
        elif above_y >= bounds.top() + margin:
            y = above_y
        else:
            below_space = max(0, bounds.bottom() - margin - below_y + 1)
            above_space = max(0, trigger_origin.y() - 6 - bounds.top() - margin)
            y = below_y if below_space >= above_space else bounds.top() + margin
            popup.setMaximumHeight(max(1, max(below_space, above_space)))
            popup.adjustSize()

        popup.move(x, y)

    def _frame_input_row(self, label_text: str, edit_name: str, time_name: str) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        label = QLabel(label_text)
        label.setObjectName("page10FieldLabel")
        layout.addWidget(label)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        edit = QLineEdit()
        edit.setObjectName(edit_name)
        edit.setFixedHeight(26)
        edit.setPlaceholderText("000000")
        edit.setClearButtonEnabled(True)
        edit.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        time_label = QLabel("(0.000s)")
        time_label.setObjectName(time_name)
        time_label.setStyleSheet(
            "color: #77756D; font-size: 12px;"
            if is_analysis_light_widget(self)
            else "color: #64748B; font-size: 12px;"
        )
        self._set_page10_measured_label(time_label, time_label.text())
        row.addWidget(edit, 1)
        row.addWidget(time_label)
        layout.addLayout(row)
        if edit_name == "page10SceneFrameEdit":
            self.page10_scene_frame_edit = edit
            self.page10_scene_frame_time = time_label
            edit.textChanged.connect(self._on_scene_frame_edit_changed)
        else:
            self.page10_external_frame_edit = edit
            self.page10_external_frame_time = time_label
            edit.textChanged.connect(self._on_external_frame_edit_changed)
        return wrapper

    def _build_action_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("page10ActionCard")
        self._page10_action_card = card
        self.page10_action_card = card
        card.setMinimumHeight(260)
        from PySide6.QtWidgets import QSizePolicy
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.MinimumExpanding)
        self._apply_page10_shadow(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)
        layout.addWidget(self._card_heading(
            "执行外部视频匹配",
            "将眼动事件与注视轨迹投影到外部视角",
            "sync",
        ))

        source_label = QLabel("事件来源")
        source_label.setObjectName("page10FieldLabel")
        source_label.setToolTip("选择本次映射与完整外部分析源要使用的事件身份。")
        layout.addWidget(source_label)

        self.page10_event_source_combo = _Page10ComboBox()
        self.page10_event_source_combo.setObjectName("page10EventSourceCombo")
        self.page10_event_source_combo.setAccessibleName("映射事件来源")
        self.page10_event_source_combo.setFixedHeight(28)
        self.page10_event_source_combo.setToolTip(
            "原厂 Event 使用 canonical gaze_samples.parquet；Event Run 使用已完成的本地事件运行。"
        )
        self.page10_event_source_combo.addItem("等待事件来源…", None)
        self.page10_event_source_combo.currentIndexChanged.connect(
            self._handle_event_source_changed
        )
        layout.addWidget(self.page10_event_source_combo)

        layout.addStretch(1)

        # 1. Mapping operation (Run / Cancel)
        self.page10_run_mapping_button = RecordingBatchRunButton(
            "开始映射运算",
            fixed_height=32,
            border_radius=6,
            object_name="page10RunMappingButton",
            parent=self,
        )
        self.page10_run_mapping_button.setAccessibleName("批量运行映射")
        self.page10_run_mapping_button.right_button.setToolTip("批量运行映射")
        self.page10_run_mapping_button.setRunEnabled(
            False, "同步页映射后端未在当前 AOI 任务中启用。"
        )
        self.page10_run_mapping_button.setToolTip(
            "同步页映射后端未在当前 AOI 任务中启用。"
        )
        self.page10_run_mapping_button.selectionChanged.connect(
            self._on_batch_selection_changed
        )
        self.page10_run_mapping_button.clicked.connect(
            self._on_run_mapping_button_clicked
        )
        layout.addWidget(self.page10_run_mapping_button)

        self.page10_cancel_mapping_button = QPushButton("取消映射")
        self.page10_cancel_mapping_button.setObjectName("page10CancelMappingButton")
        self.page10_cancel_mapping_button.setFixedHeight(32)
        self.page10_cancel_mapping_button.setToolTip(
            "请求停止当前注视转移；未完成结果不会发布。"
        )
        self.page10_cancel_mapping_button.clicked.connect(
            self._handle_mapping_cancel_requested
        )
        self.page10_cancel_mapping_button.hide()
        layout.addWidget(self.page10_cancel_mapping_button)

        # Hidden progress bar retained for API/test compatibility (no visual progress bar per user request)
        self.page10_mapping_progress = QProgressBar()
        self.page10_mapping_progress.setObjectName("page10MappingProgress")
        self.page10_mapping_progress.setRange(0, 100)
        self.page10_mapping_progress.setValue(0)
        self.page10_mapping_progress.setTextVisible(False)
        self.page10_mapping_progress.setFixedHeight(4)
        self.page10_mapping_progress.hide()
        layout.addWidget(self.page10_mapping_progress)

        # 2. Keep a hidden status handle; live task feedback belongs to the workspace footer.
        self.page10_action_status = _Page10StatusLabel("请选择包含双路视频的录制", card)
        self.page10_action_status.setObjectName("page10ActionStatus")
        self.page10_action_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page10_action_status.hide()
        # Do not add this compatibility label to the card layout.

        # 3. Create / Rebuild external analysis source button
        self.page10_save_dataset_button = QPushButton("创建完整外部分析源")
        self.page10_save_dataset_button.setObjectName("page10SaveDatasetButton")
        self.page10_save_dataset_button.setEnabled(False)
        self.page10_save_dataset_button.setFixedHeight(32)
        self.page10_save_dataset_button.setToolTip(
            "将同步后的 gaze、frame/ts、fixation、saccade、blink、事件投影和 action.mp4 "
            "固化为当前 recording 下独立的 READY 分析源；原始源保持不变。"
        )
        self.page10_save_dataset_button.clicked.connect(self._handle_save_dataset_clicked)
        self.page10_save_dataset_button.hide()
        layout.addWidget(self.page10_save_dataset_button)

        return card

    def _on_run_mapping_button_clicked(self) -> None:
        selected = tuple(self.selected_recording_ids())
        self.batch_mapping_requested.emit(selected)
        self.mapping_requested.emit()

    def _update_action_card_state(self) -> None:
        """Keep action card buttons and prompts strictly synced without deformation."""
        if not hasattr(self, "page10_run_mapping_button"):
            return

        # 1. Run / Re-run mapping text and running state
        if self._has_mapping or (
            self._gaze_transfer_state is not None
            and self._gaze_transfer_state.status == "completed"
        ):
            self.page10_run_mapping_button.setText("重新映射运算")
        else:
            self.page10_run_mapping_button.setText("开始映射运算")

        self.page10_run_mapping_button.show()
        if self._mapping_running:
            self.page10_cancel_mapping_button.setText("取消映射")
            self.page10_cancel_mapping_button.show()
            self.page10_cancel_mapping_button.setEnabled(True)
        else:
            self.page10_cancel_mapping_button.hide()
            self.page10_cancel_mapping_button.setText("取消映射")
            source_ready = bool(
                self._event_sources is not None
                and self._event_sources_recording_id == self._active_recording_id
                and self._selected_event_source() is not None
            )
            enabled = bool(
                self._mapping_available
                and source_ready
                and not self._dataset_saving
            )
            if not enabled and self._mapping_available and not source_ready:
                self.page10_run_mapping_button.setToolTip(
                    "请先选择当前 recording 可用的原厂 Event 或 Event Run。"
                )
            elif enabled:
                self.page10_run_mapping_button.setToolTip(
                    "重新运行特征匹配与注视投影"
                    if self._has_mapping
                    else "基于特征匹配与时空映射算法，生成外部摄像机视角下的注视特征。"
                )
        self._refresh_batch_buttons()

        # 2. Keep inline progress bar hidden (no progress bar inside card)
        self.page10_mapping_progress.hide()

        # 3. Save / rebuild dataset button
        mapping_done = bool(
            self._has_mapping
            or (
                self._gaze_transfer_state is not None
                and self._gaze_transfer_state.status == "completed"
                and self._gaze_transfer_state.external_gaze_available
            )
        )
        if mapping_done:
            self.page10_save_dataset_button.show()
            if self._dataset_saving:
                self.page10_save_dataset_button.setEnabled(False)
                self.page10_save_dataset_button.setText("正在构建外部分析源…")
            elif self._has_analysis_source:
                self.page10_save_dataset_button.setEnabled(True)
                self.page10_save_dataset_button.setText("重新构建外部分析源")
            else:
                self.page10_save_dataset_button.setEnabled(True)
                self.page10_save_dataset_button.setText("创建完整外部分析源")
        else:
            self.page10_save_dataset_button.hide()

    def _handle_save_dataset_clicked(self) -> None:
        self._dataset_saving = True
        self.page10_save_dataset_button.setEnabled(False)
        self.page10_save_dataset_button.setText("正在构建外部分析源…")
        self.page10_action_status.setText("正在准备构建外部完整分析源…")
        self.save_dataset_requested.emit()

    def set_dataset_save_progress(self, view: ProgressView) -> None:
        """Update Page10 action status during dataset save without layout jump."""
        self._dataset_saving = True
        msg = str(view.message or "").strip()
        stage = str(view.stage or "").strip()
        text = f"{stage} · {msg}" if (stage and msg and stage != msg) else (msg or stage or "正在构建外部分析源…")
        if hasattr(self, "page10_action_status"):
            self.page10_action_status.setText(text)
            self.page10_action_status.setToolTip(text)
        self._update_action_card_state()

    def set_dataset_materialized(self, result: dict[str, Any] | None) -> None:
        self._dataset_saving = False
        if hasattr(self, "page10_save_dataset_button"):
            if isinstance(result, dict) and result.get("status") == "success":
                self._has_analysis_source = True
                self._has_mapping = True
                source_id = str(result.get("source_id") or "未知 source_id")
                source_dir = str(result.get("source_dir") or "")
                mapped = result.get("mapped_samples", result.get("mapped_gaze_samples", "?"))
                unmapped = result.get("unmapped_samples", result.get("unmapped_gaze_samples", "?"))
                event_source_kind = str(
                    result.get("event_source")
                    or result.get("event_source_kind")
                    or ""
                ).strip()
                event_source_id = str(result.get("event_source_id") or "").strip()
                if event_source_kind == "vendor_native_fallback":
                    event_source_label = "原厂 Event · gaze_samples.parquet"
                elif event_source_kind == "event_run":
                    event_source_label = f"Event Run · {event_source_id or '未声明'}"
                else:
                    event_source_label = event_source_id or event_source_kind or "未声明"
                tooltip_text = (
                    (source_dir + "\n" if source_dir else "")
                    + f"READY source_id={source_id}; event_source={event_source_label}; "
                    f"mapped={mapped}; unmapped={unmapped}"
                )
                self.page10_save_dataset_button.setToolTip(tooltip_text)
                self.page10_action_status.setText("外部完整分析源已就绪")
                self.page10_action_status.setToolTip(tooltip_text)
            else:
                self.page10_action_status.setText("外部完整分析源未就绪")
        self._update_action_card_state()

    def set_dataset_save_error(self, error: object) -> None:
        """Expose Save failures in the same visible status surface as progress."""
        self._dataset_saving = False
        message = str(getattr(error, "message", error) or "未知错误")
        if hasattr(self, "page10_save_dataset_button"):
            self.page10_save_dataset_button.setToolTip(message)
        if hasattr(self, "page10_action_status"):
            self.page10_action_status.setText(f"创建失败：{message}")
            self.page10_action_status.setToolTip(f"失败原因：{message}")
        self._update_action_card_state()


    def _handle_play_pause(self) -> None:
        if self._sync_lock_active:
            self._handle_sync_play_pause()
            return
        if self._scene_playback_state == PlaybackState.PLAYING:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    def _prepare_manual_transport(self) -> None:
        """Break an explicit dual-play lock before an independent seek/step."""
        if not self._sync_lock_active:
            return
        self._sync_lock_active = False
        self._clear_sync_pending()
        self.pause_requested.emit()
        self.external_pause_requested.emit()

    def _handle_scene_step(self, delta: int) -> None:
        self._prepare_manual_transport()
        self.step_frames_requested.emit(int(delta))

    def _handle_external_step(self, delta: int) -> None:
        self._prepare_manual_transport()
        self.external_step_frames_requested.emit(int(delta))

    def _jump_scene_to_start(self) -> None:
        self._prepare_manual_transport()
        self.seek_frame_requested.emit(0)

    def _jump_scene_to_end(self) -> None:
        self._prepare_manual_transport()
        self.seek_frame_requested.emit(max(0, self.page10_scene_timeline.maximum()))

    def _jump_external_to_start(self) -> None:
        self._prepare_manual_transport()
        self.external_seek_frame_requested.emit(0)

    def _jump_external_to_end(self) -> None:
        self._prepare_manual_transport()
        self.external_seek_frame_requested.emit(
            max(0, self.page10_external_timeline.maximum())
        )

    def _begin_sync_playback(self) -> None:
        """Align the action stream to the current scene frame, then play both.

        The scene/eye-tracker frame is the operator's reference.  A completed
        alignment provides the signed ``action_frame_at_scene_zero`` shift
        (or its equivalent affine time map), so an action video that was
        started independently is first sought to the corresponding frame.
        Playback intents are held until the seek presentation arrives; an
        immediate play signal would otherwise restart the old action frame
        while the asynchronous seek is still running.
        """
        if self._source is None or self._sync_pair is None or self._sync_pair.action is None:
            return
        if self._scene_playback_state in {
            PlaybackState.EMPTY,
            PlaybackState.LOADING,
            PlaybackState.ERROR,
        } or self._external_playback_state in {
            PlaybackState.EMPTY,
            PlaybackState.LOADING,
            PlaybackState.ERROR,
        }:
            return

        scene_total = max(0, int(self._source.total_frames or 0))
        scene_frame = max(0, int(self._scene_current_frame_index))
        if scene_total:
            scene_frame = min(scene_frame, scene_total - 1)
        action = self._sync_pair.action
        action_total = max(0, int(action.total_frames or 0))
        action_frame = self._aligned_external_frame(scene_frame)
        if action_frame is None:
            # No usable alignment is available, so no external start frame can
            # be derived.  Free-running both streams from mismatched positions
            # read as a fast catch-up; keep the scene (the operator's
            # reference) playing and hold the external in place instead.
            self._sync_lock_active = False
            self._clear_sync_pending()
            self.page10_action_status.setText(
                "未找到可用的对齐结果，无法推算外部起始帧；请先运行同步与校准。"
            )
            self.play_requested.emit()
            return
        if action_total:
            action_frame = min(max(0, action_frame), action_total - 1)
        else:
            action_frame = max(0, action_frame)

        self._clear_sync_pending()
        self._sync_start_pending = True
        self._sync_target_scene_frame = scene_frame
        self._sync_target_external_frame = action_frame

        # Freeze both clocks before seeking.  In particular, seeking an
        # already-playing controller would otherwise auto-resume that stream
        # before the other stream has reached its aligned frame.
        scene_was_playing = self._scene_playback_state == PlaybackState.PLAYING
        external_was_playing = self._external_playback_state == PlaybackState.PLAYING
        if scene_was_playing:
            self.pause_requested.emit()
        if external_was_playing:
            self.external_pause_requested.emit()

        if scene_was_playing:
            self._sync_scene_seek_pending = True
            self.seek_frame_requested.emit(scene_frame)

        # Always seek the action stream when an alignment is available.  This
        # corrects the common case where the operator viewed it independently
        # and left it on a different frame, even if it is currently paused.
        self._sync_external_seek_pending = (
            self._external_current_frame_index != action_frame
        )
        if self._sync_external_seek_pending:
            self.external_seek_frame_requested.emit(action_frame)

        self.page10_action_status.setText(
            f"正在按场景第 {scene_frame:06d} 帧对齐外部第 {action_frame:06d} 帧…"
        )
        # A test double or a very fast decoder may deliver the target frame
        # synchronously while the seek signal is being emitted.  Start the
        # timeout only if the state machine is still waiting; otherwise a
        # stale timer would fire after playback has already begun.
        self._maybe_start_sync_playback()
        if self._sync_start_pending:
            self._sync_seek_timeout.start()

    def _aligned_external_frame(self, scene_frame: int) -> int | None:
        """Map a scene frame to the signed action-frame offset from alignment."""
        alignment = self._current_alignment or self._calculated_alignment
        action = self._sync_pair.action if self._sync_pair is not None else None
        if alignment is None or action is None:
            return None
        # Relaxed status check: allow completed, ok, ambiguous, accepted, etc.
        status = str(getattr(alignment, "status", "")).strip().casefold()
        if status in {"failed", "cancelled"}:
            return None
        if alignment.recording_id:
            if self._sync_pair and alignment.recording_id != self._sync_pair.recording_id:
                return None
            if self._source and alignment.recording_id != self._source.recording_id:
                return None

        # 1. Preferred representation: 1-to-1 frame sync map (from CSV or piecewise DTW)
        map_declared = bool(getattr(alignment, "frame_sync_map_declared", False))
        frame_map = getattr(alignment, "frame_sync_map", None)
        if map_declared:
            if getattr(alignment, "frame_sync_map_error", None):
                return None
            if frame_map is None:
                return None
            mapped = frame_map.get(int(scene_frame))
            if mapped is None:
                # The operator may seek beyond the calibrated segment; clamp
                # to the nearest mapped scene frame so sync playback still
                # jumps to the aligned position instead of free-running.
                mapped = self._nearest_frame_map_entry(frame_map, int(scene_frame))
            if mapped is None:
                return None
            try:
                if hasattr(mapped, "action_frame"):
                    return int(mapped.action_frame)
                return int(mapped[0])
            except (IndexError, TypeError, ValueError, OverflowError):
                return None

        if frame_map:
            mapped = frame_map.get(int(scene_frame))
            if mapped is not None:
                try:
                    if hasattr(mapped, "action_frame"):
                        return int(mapped.action_frame)
                    return int(mapped[0])
                except (IndexError, TypeError, ValueError, OverflowError):
                    pass

        scene_fps = self._finite_positive(getattr(alignment, "scene_fps", None))
        action_fps = self._finite_positive(getattr(alignment, "action_fps", None))
        alpha = self._finite_positive(
            getattr(alignment, "action_time_per_scene_time", None)
        )
        beta = self._finite(getattr(alignment, "action_time_at_scene_zero_sec", None))
        if scene_fps is None:
            scene_fps = self._finite_positive(getattr(self._source, "fps", None))
        if action_fps is None:
            action_fps = self._finite_positive(getattr(action, "fps", None))

        # 2. Preferred affine representation: action_time = alpha * scene_time + beta.
        if (
            scene_fps is not None
            and action_fps is not None
            and alpha is not None
            and beta is not None
        ):
            action_time = alpha * (float(scene_frame) / scene_fps) + beta
            if isfinite(action_time):
                return int(round(action_time * action_fps))

        shift = self._finite(getattr(alignment, "action_frame_at_scene_zero", None))
        if shift is not None:
            ratio = (action_fps / scene_fps) if scene_fps and action_fps else 1.0
            return int(round(float(scene_frame) * ratio + shift))

        # Backward-compatible fallback for results that only expose the
        # inverse start frame.  ``scene_frame_at_action_zero`` is the scene
        # frame corresponding to action frame 0, so subtract it from the
        # scene reference before applying the FPS ratio.
        inverse_shift = self._finite(
            getattr(alignment, "scene_frame_at_action_zero", None)
        )
        if inverse_shift is not None:
            ratio = (action_fps / scene_fps) if scene_fps and action_fps else 1.0
            return int(round((float(scene_frame) - inverse_shift) * ratio))
        return None

    @staticmethod
    def _nearest_frame_map_entry(frame_map, scene_frame: int):
        """Clamp an out-of-range scene frame to the nearest mapped key."""
        try:
            keys = sorted(int(key) for key in frame_map.keys())
        except (TypeError, ValueError):
            return None
        if not keys:
            return None
        nearest = min(keys, key=lambda key: (abs(key - scene_frame), key))
        try:
            return frame_map[nearest]
        except (KeyError, TypeError):
            return None

    @staticmethod
    def _finite(value: object) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if isfinite(number) else None

    @classmethod
    def _finite_positive(cls, value: object) -> float | None:
        number = cls._finite(value)
        return number if number is not None and number > 0.0 else None

    def _maybe_start_sync_playback(self) -> None:
        if not self._sync_start_pending:
            return
        scene_target = self._sync_target_scene_frame
        external_target = self._sync_target_external_frame
        if scene_target is None or external_target is None:
            self._clear_sync_pending()
            return
        if self._scene_playback_state in {
            PlaybackState.EMPTY,
            PlaybackState.LOADING,
            PlaybackState.ERROR,
            PlaybackState.SEEKING,
        } or self._external_playback_state in {
            PlaybackState.EMPTY,
            PlaybackState.LOADING,
            PlaybackState.ERROR,
            PlaybackState.SEEKING,
        }:
            return
        if self._sync_scene_seek_pending and abs(self._scene_current_frame_index - scene_target) > 1:
            return
        if (
            self._sync_external_seek_pending
            and abs(self._external_current_frame_index - external_target) > 1
        ):
            return

        self._clear_sync_pending()
        self.page10_action_status.setText("已按眼动仪视角完成起始帧对齐，开始同步播放。")
        self.play_requested.emit()
        self.external_play_requested.emit()

    def _clear_sync_pending(self) -> None:
        self._sync_start_pending = False
        self._sync_correcting = False
        self._sync_target_scene_frame = None
        self._sync_target_external_frame = None
        self._sync_scene_seek_pending = False
        self._sync_external_seek_pending = False
        self._sync_seek_timeout.stop()

    def _on_sync_seek_timeout(self) -> None:
        if not self._sync_start_pending:
            return
        self._clear_sync_pending()
        self.page10_action_status.setText("同步定位超时，请检查两路视频是否仍可读取。")

    def _update_sync_play_button(self) -> None:
        """Keep the shared button label in sync with either playback state."""
        if not hasattr(self, "page10_sync_play_button"):
            return
        both_playing = (
            self._scene_playback_state == PlaybackState.PLAYING
            and self._external_playback_state == PlaybackState.PLAYING
        )
        self.page10_sync_play_button.setText("暂停同步" if both_playing else "同步播放")
        self.page10_sync_play_button.setToolTip(
            "暂停两路视频" if both_playing else "同时播放两路视频"
        )

    def _handle_sync_play_pause(self) -> None:
        both_playing = (
            self._scene_playback_state == PlaybackState.PLAYING
            and self._external_playback_state == PlaybackState.PLAYING
        )
        if both_playing:
            self._sync_lock_active = False
            self.pause_requested.emit()
            self.external_pause_requested.emit()
        else:
            self._sync_lock_active = True
            self._begin_sync_playback()

    def _handle_external_play_pause(self) -> None:
        if self._sync_lock_active:
            self._handle_sync_play_pause()
            return
        self._sync_lock_active = False
        if self._external_playback_state == PlaybackState.PLAYING:
            self.external_pause_requested.emit()
        else:
            self.external_play_requested.emit()

    def _on_scene_time_frame_toggled(self, show_frames: bool) -> None:
        self._scene_time_display_mode = "frame" if show_frames else "time"
        if hasattr(self, "page10_scene_time_frame_button"):
            self.page10_scene_time_frame_button.setText("帧数" if show_frames else "时间")
        self._update_scene_progress_labels()

    def _on_external_time_frame_toggled(self, show_frames: bool) -> None:
        self._external_time_display_mode = "frame" if show_frames else "time"
        if hasattr(self, "page10_external_time_frame_button"):
            self.page10_external_time_frame_button.setText("帧数" if show_frames else "时间")
        self._update_external_progress_labels()

    def _update_scene_progress_labels(
        self,
        frame_time_us: int | None = None,
        frame_index: int | None = None,
    ) -> None:
        if frame_time_us is not None:
            self._scene_current_timestamp_us = int(frame_time_us)
        if frame_index is not None:
            self._scene_current_frame_index = int(frame_index)
        source = self._source
        total_frames = max(0, int(getattr(source, "total_frames", 0) or 0)) if source else 0
        if getattr(self, "_scene_time_display_mode", "time") == "frame":
            current = min(self._scene_current_frame_index + 1, total_frames) if total_frames else 0
            self._set_page10_measured_label(self.page10_scene_time_label, str(current))
            self._set_page10_measured_label(self.page10_scene_end_time_label, str(total_frames))
        else:
            self._set_page10_measured_label(
                self.page10_scene_time_label,
                _format_time_us(self._scene_current_timestamp_us) if (source and source.video_available) else "00:00:00"
            )
            duration_us = int(getattr(source, "duration_us", 0) or 0) if source else 0
            self._set_page10_measured_label(
                self.page10_scene_end_time_label,
                _format_time_us(duration_us) if duration_us else "00:00:00",
            )
        if hasattr(self, "page10_scene_frame_label"):
            self.page10_scene_frame_label.setText(
                f"当前帧：{self._scene_current_frame_index:06d} / {max(0, total_frames):06d}"
            )

    def _update_external_progress_labels(
        self,
        frame_time_us: int | None = None,
        frame_index: int | None = None,
    ) -> None:
        if frame_time_us is not None:
            self._external_current_timestamp_us = int(frame_time_us)
        if frame_index is not None:
            self._external_current_frame_index = int(frame_index)
        action = self._sync_pair.action if self._sync_pair else None
        total_frames = max(0, int(getattr(action, "total_frames", 0) or 0)) if action else 0
        if getattr(self, "_external_time_display_mode", "time") == "frame":
            current = min(self._external_current_frame_index + 1, total_frames) if total_frames else 0
            self._set_page10_measured_label(self.page10_external_time_label, str(current))
            self._set_page10_measured_label(self.page10_external_end_time_label, str(total_frames))
        else:
            self._set_page10_measured_label(
                self.page10_external_time_label,
                _format_time_us(self._external_current_timestamp_us) if action else "待接入"
            )
            duration_us = int(getattr(action, "duration_us", 0) or 0) if action else 0
            self._set_page10_measured_label(
                self.page10_external_end_time_label,
                _format_time_us(duration_us) if duration_us else "待接入",
            )
        if hasattr(self, "page10_external_frame_label"):
            self.page10_external_frame_label.setText(
                f"当前帧：{self._external_current_frame_index:06d} / {max(0, total_frames):06d}"
            )

    @staticmethod
    def _set_page10_measured_label(label: QLabel, text: str) -> None:
        """Keep the complete current time/frame text inside its natural slot."""

        value = str(text)
        label.setText(value)
        metrics = QFontMetrics(label.font())
        width = metrics.horizontalAdvance(value) + 6
        height = metrics.height() + 4
        if label.minimumWidth() != width:
            label.setMinimumWidth(width)
        if label.minimumHeight() != height:
            label.setMinimumHeight(height)
        label.setToolTip(value)

    def _handle_gaze_overlay_changed(self, enabled: bool) -> None:
        self._settings = replace(self._settings, gaze_overlay_enabled=bool(enabled))
        self._apply_gaze_overlay()
        self.gaze_overlay_changed.emit(bool(enabled))
        self.settings_changed.emit(self._settings)

    def _handle_gaze_trail_changed(self, enabled: bool) -> None:
        self._settings = replace(self._settings, gaze_trail_enabled=bool(enabled))
        self._apply_gaze_overlay()
        self.settings_changed.emit(self._settings)

    def _handle_speed_changed(self, speed_text: str) -> None:
        try:
            factor = float(speed_text.replace("×", "").replace("x", "").strip())
        except ValueError:
            factor = 1.0
        self.speed_changed.emit(factor)

    def _handle_mapping_cancel_requested(self) -> None:
        pair = self._sync_pair
        if pair is None:
            return
        self.page10_cancel_mapping_button.setEnabled(False)
        self.page10_action_status.setText("正在取消外部视频匹配…")
        self.mapping_cancel_requested.emit(pair.recording_id)

    def _update_playback_enabled(self, enabled: bool) -> None:
        # ``_backend_connected`` is set as soon as the controller starts a
        # load, so it is not sufficient for enabling transport controls.  A
        # newly selected source can therefore briefly have a connected
        # backend while its playback state is still EMPTY/LOADING.  Gate the
        # controls on the state machine as well; otherwise the sync button
        # accepts a click before either stream can service the play intent.
        scene_ready = self._scene_playback_state in {
            PlaybackState.READY,
            PlaybackState.PLAYING,
            PlaybackState.PAUSED,
            PlaybackState.SEEKING,
            PlaybackState.ENDED,
        }
        scene_enabled = bool(enabled and scene_ready)
        for widget in (
            self.page10_play_button,
            self.page10_jump_start_button,
            self.page10_step_back_button,
            self.page10_step_forward_button,
            self.page10_jump_end_button,
            self.page10_scene_timeline,
        ):
            widget.setEnabled(scene_enabled)
        external_ready = bool(
            self._backend_connected
            and self._sync_pair is not None
            and self._sync_pair.action is not None
            and self._sync_pair.availability == "available"
            and self._external_playback_state not in {PlaybackState.EMPTY, PlaybackState.ERROR, PlaybackState.LOADING}
        )
        for widget in (
            self.page10_external_play_button,
            self.page10_external_jump_start_button,
            self.page10_external_step_back_button,
            self.page10_external_step_forward_button,
            self.page10_external_jump_end_button,
            self.page10_external_timeline,
        ):
            widget.setEnabled(external_ready)
        self.page10_sync_play_button.setEnabled(bool(scene_enabled and external_ready))
        self.page10_speed_combo.setEnabled(scene_enabled)

    def set_recordings(self, choices: Iterable[RecordingVideoChoiceView]) -> None:
        self._recording_choices = tuple(choices)
        self.recording_browser.set_recordings(self._recording_choices)
        if not self._recording_choices:
            self._selected_recording_ids = []
            self._selection_initialized = False
            self._user_cleared_selection = False
            self._refresh_batch_buttons()
            return
        if self._active_recording_id:
            self.recording_browser.set_current_recording(self._active_recording_id)
        self._refresh_batch_buttons()

    def set_gaze_availability_by_recording(
        self, availability_by_recording: Mapping[str, bool] | None
    ) -> None:
        """Apply source-level gaze availability without changing run capability."""
        self.recording_browser.set_gaze_availability_by_recording(
            availability_by_recording
        )
        self._refresh_batch_buttons()

    def set_source(self, source: SceneVideoDescriptorView) -> None:
        self._clear_sync_pending()
        self._sync_lock_active = False
        self._source = source
        self._active_recording_id = source.recording_id
        self.set_source_identity_state(
            source.recording_id,
            storage_mode=source.storage_mode,
            identity_status=source.source_identity_status,
        )
        if self._event_sources_recording_id == source.recording_id:
            # Metadata and video loading run independently. Preserve a source
            # list that arrived first for this same recording instead of
            # replacing it with the loading placeholder.
            self._render_event_sources()
        else:
            self._event_sources = None
            self._event_sources_recording_id = None
            self._show_event_sources_loading()
        self.page10_scene_video_canvas.set_source_size(source.width_px, source.height_px)
        self._scene_playback_state = PlaybackState.EMPTY
        self._mapping_running = False
        self._mapping_available = False
        self._has_mapping = False
        self._has_analysis_source = False
        self._dataset_saving = False
        self._current_alignment = self._confirmed_alignments_by_recording.get(
            source.recording_id
        )
        self._calculated_alignment = self._calculated_alignments_by_recording.get(source.recording_id)
        if self._current_alignment is not None:
            self.page10_pending_badge.setText("时间对齐完成")
            self.page10_pending_badge.setToolTip("")
            self.page10_action_status.setText("起始帧与逐帧对应已确认，可执行外部注视转移。")
            self.set_mapping_available(True, "已确认逐帧对应表，可执行外部视频匹配。")
            self._render_alignment_result(self._current_alignment)
            scene_frame = self._current_alignment.scene_frame_at_action_zero or 0
            action_frame = self._current_alignment.action_frame_at_scene_zero or 0
            self._calculated_display_frames = (max(0, int(round(scene_frame))), max(0, int(round(action_frame))))
            self.page10_scene_frame_edit.setText(f"{self._calculated_display_frames[0]:06d}")
            self.page10_scene_frame_time.setText(f"({scene_frame / max(self._current_alignment.scene_fps, 1e-9):.3f}s)")
            self.page10_external_frame_edit.setText(f"{max(0, int(round(action_frame))):06d}")
            self.page10_external_frame_time.setText(f"({action_frame / max(self._current_alignment.action_fps, 1e-9):.3f}s)")
            self.page10_auto_align_button.setText("重新运行特征匹配")
        else:
            self.page10_alignment_result_label.setText("尚未计算时间对齐")
            self.page10_alignment_result_label.setToolTip("")
        self.page10_mapping_progress.hide()
        self.page10_mapping_progress.setValue(0)
        self._set_alignment_match_quality(
            self._current_alignment.confidence if self._current_alignment else None,
            self._current_alignment,
        )
        self._gaze_transfer_state = None
        self._update_action_card_state()
        self._apply_gaze_overlay()
        self.page10_current_subject_label.setText(
            f"当前被试：{source.recording_id} ({source.display_label})"
        )
        self.page10_scene_timeline.setRange(0, max(0, source.total_frames - 1))
        self.page10_scene_timeline.setValue(0)
        self._update_scene_progress_labels(0, 0)
        if hasattr(self, "page10_scene_aspect_badge"):
            self.page10_scene_aspect_badge.setText(_format_aspect_ratio(source.width_px, source.height_px))
        self._update_playback_enabled(self._backend_connected and source.video_available)
        self._select_active_recording(source.recording_id)
        if self._sync_pair is not None and self._sync_pair.recording_id == source.recording_id:
            self._apply_sync_pair(self._sync_pair)

    def set_source_identity_state(
        self,
        recording_id: str,
        *,
        storage_mode: str,
        identity_status: str,
    ) -> None:
        """Accept legacy identity updates without creating a synchronization gate."""
        self._hide_source_identity_controls()

    def _hide_source_identity_controls(self) -> None:
        self._source_identity_verification_running = False
        self.page10_source_identity_status.hide()
        self.page10_source_identity_button.hide()
        self.page10_source_identity_button.setEnabled(False)

    def set_source_identity_verification_started(self, recording_id: str) -> None:
        self._hide_source_identity_controls()

    def set_source_identity_verification_progress(
        self, recording_id: str, progress: ProgressView
    ) -> None:
        self._hide_source_identity_controls()

    def set_source_identity_verification_finished(self, result: object) -> None:
        self._hide_source_identity_controls()

    def set_source_identity_verification_error(
        self, recording_id: str, error: object
    ) -> None:
        self._hide_source_identity_controls()

    def set_source_identity_verification_cancelled(self, recording_id: str) -> None:
        self._hide_source_identity_controls()

    def set_event_sources(
        self,
        sources: Iterable[EventSourceOptionView],
        *,
        recording_id: str | None = None,
    ) -> None:
        """Populate the source selector, retaining its recording identity."""
        self._event_sources = tuple(sources or ())
        self._event_sources_recording_id = (
            str(recording_id or self._active_recording_id or "").strip() or None
        )
        if (
            self._event_sources_recording_id
            and self._active_recording_id
            and self._event_sources_recording_id != self._active_recording_id
        ):
            # Keep the future recording's result pending until its video source
            # arrives. This avoids briefly displaying/using the prior
            # recording's event identity during rapid recording switches.
            self._show_event_sources_loading()
            self._update_mapping_action_enabled()
            return
        self._render_event_sources()

    def _show_event_sources_loading(self) -> None:
        combo = self.page10_event_source_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("等待事件来源…", None)
        combo.blockSignals(False)

    def _render_event_sources(self) -> None:
        """Render sources only after their recording matches the active one."""
        combo = self.page10_event_source_combo
        combo.blockSignals(True)
        combo.clear()
        if not self._event_sources:
            combo.addItem("当前 recording 没有可用事件来源", None)
            combo.setToolTip("需要原厂 Event 或已完成 Event Run 才能执行映射。")
            self.page10_action_status.setText("未发现可用事件来源，无法执行映射。")
        else:
            for source in self._event_sources:
                label = source.display_label or source.source_id
                combo.addItem(label, source)
            selected_index = next(
                (
                    index
                    for index, source in enumerate(self._event_sources)
                    if source.source_kind == self._settings.selected_event_source_kind
                    and source.source_id == self._settings.selected_event_source_id
                ),
                -1,
            )
            if selected_index < 0 and self._settings.selected_event_run_id:
                selected_index = next(
                    (
                        index
                        for index, source in enumerate(self._event_sources)
                        if source.event_run_id == self._settings.selected_event_run_id
                    ),
                    -1,
                )
            combo.setCurrentIndex(selected_index if selected_index >= 0 else 0)
            combo.setToolTip(
                "原厂 Event 使用 canonical gaze_samples.parquet；Event Run 使用已完成的本地事件运行。"
            )
        combo.blockSignals(False)
        self._update_mapping_action_enabled()

    def _selected_event_source(self) -> EventSourceOptionView | None:
        source = self.page10_event_source_combo.currentData()
        return source if isinstance(source, EventSourceOptionView) else None

    def _update_mapping_action_enabled(self) -> None:
        self._update_action_card_state()

    def set_sync_pair(self, pair: SyncVideoPairView) -> None:
        """Render read-only scene/action discovery state from the backend."""
        self._clear_sync_pending()
        self._sync_lock_active = False
        self._sync_pair = pair
        self._apply_sync_pair(pair)

    def _apply_sync_pair(self, pair: SyncVideoPairView) -> None:
        action = pair.action
        available = bool(action is not None and pair.availability == "available")
        reason = pair.unavailable_reason or "外部视频未找到"
        if pair.recording_id:
            self._external_videos_by_recording[pair.recording_id] = available
        if hasattr(self, "recording_browser") and pair.recording_id:
            self.recording_browser.set_external_video_available(pair.recording_id, available)
            if hasattr(pair, "has_mapping"):
                self.recording_browser.set_mapping_available(pair.recording_id, bool(pair.has_mapping))
        if hasattr(pair, "has_mapping"):
            self._has_mapping = bool(pair.has_mapping)
        if hasattr(pair, "has_analysis_source"):
            self._has_analysis_source = bool(pair.has_analysis_source)
        if hasattr(self, "page10_external_aspect_badge"):
            self.page10_external_aspect_badge.setText(
                _format_aspect_ratio(action.width_px, action.height_px) if action is not None else "—"
            )
        self.page10_external_video_canvas.set_source_size(
            action.width_px if action is not None else 0,
            action.height_px if action is not None else 0,
        )
        self.page10_external_video_canvas.set_external_availability(available, reason)
        self.page10_external_timeline.setEnabled(False)
        if available and action is not None:
            self.page10_external_timeline.setRange(0, max(0, action.total_frames - 1))
            self.page10_external_timeline.setValue(0)
            self._update_external_progress_labels(0, 0)
            self.page10_linked_badge.setText("双路视频已发现 · 可同步播放")
            self.page10_auto_align_button.setToolTip("使用 motion-DTW 对两路视频进行时间对齐。")
            if self._has_analysis_source:
                self.page10_action_status.setText("外部完整分析源已就绪")
            elif self._has_mapping:
                self.page10_action_status.setText("外部注视转移完成")
            else:
                self.page10_action_status.setText("双路视频已就绪，可开始起始帧对齐与区域校准")
        else:
            self.page10_external_timeline.setRange(0, 0)
            self._set_page10_measured_label(self.page10_external_time_label, "待接入")
            self._set_page10_measured_label(self.page10_external_end_time_label, "待发现")
            self.page10_linked_badge.setText("双路视频 · 外部视频不可用")
            self.page10_auto_align_button.setToolTip(reason)
            if not self._alignment_running:
                self.page10_action_status.setText(reason)
        self._update_confirm_button_state()
        self._apply_gaze_overlay()
        self._update_playback_enabled(
            bool(self._backend_connected and self._source and self._source.video_available)
        )
        self._select_active_recording(pair.recording_id)
        self._update_action_card_state()
        cached = (
            self._confirmed_alignments_by_recording.get(pair.recording_id)
            or self._calculated_alignments_by_recording.get(pair.recording_id)
        )
        if cached is not None and not self._alignment_running:
            self.set_alignment_finished(cached)

    def _on_scene_frame_edit_changed(self, text: str) -> None:
        fps = self._source.fps if self._source and self._source.fps else 30.0
        try:
            val = int(text.strip())
            time_text = f"({val / max(fps, 1e-9):.3f}s)"
        except Exception:
            time_text = "(0.000s)"
        self._set_page10_measured_label(self.page10_scene_frame_time, time_text)
        self._update_confirm_button_state()

    def _on_external_frame_edit_changed(self, text: str) -> None:
        action = self._sync_pair.action if self._sync_pair and self._sync_pair.action else None
        fps = action.fps if action and action.fps else 30.0
        try:
            val = int(text.strip())
            time_text = f"({val / max(fps, 1e-9):.3f}s)"
        except Exception:
            time_text = "(0.000s)"
        self._set_page10_measured_label(self.page10_external_frame_time, time_text)
        self._update_confirm_button_state()

    def _update_confirm_button_state(self) -> None:
        if not hasattr(self, "page10_confirm_align_button"):
            return
        pair_ready = bool(
            self._sync_pair
            and self._sync_pair.action is not None
            and self._sync_pair.availability == "available"
        )
        self.page10_confirm_align_button.setEnabled(
            pair_ready and not self._alignment_running
            and not self._alignment_confirmation_running
        )

    def _handle_confirm_alignment(self) -> None:
        if self._sync_pair is None or self._sync_pair.action is None:
            return
        scene_descriptor = self._source or self._sync_pair.scene
        scene_fps = float(scene_descriptor.fps)
        action_fps = float(self._sync_pair.action.fps)
        if (
            not isfinite(scene_fps)
            or scene_fps <= 0.0
            or not isfinite(action_fps)
            or action_fps <= 0.0
        ):
            message = "无法确认时间对齐：未能读取场景视频和外部视频的实际 FPS。"
            self.page10_pending_badge.setText("同步不可用")
            self.page10_action_status.setText(message)
            self.set_mapping_available(False, message)
            return

        try:
            scene_frame = int(self.page10_scene_frame_edit.text().strip())
        except (ValueError, AttributeError):
            scene_frame = 0
        try:
            action_frame = int(self.page10_external_frame_edit.text().strip())
        except (ValueError, AttributeError):
            action_frame = 0

        project_id = self._sync_pair.project_id
        recording_id = self._sync_pair.recording_id
        scene_time_sec = float(scene_frame) / max(scene_fps, 1e-9)
        action_frame_at_scene_zero = float(action_frame) - float(scene_frame) * (action_fps / max(scene_fps, 1e-9))
        action_time_at_scene_zero_sec = action_frame_at_scene_zero / max(action_fps, 1e-9)

        base = getattr(self, "_calculated_alignment", None) or self._current_alignment
        if base is not None and base.recording_id != recording_id:
            base = None
        if base is not None:
            # Preserve the exact floating-point fit and CSV when its displayed
            # starting frames were not edited. Rounding the displayed fields
            # must never silently replace the calculated temporal map.
            if (scene_frame, action_frame) == getattr(self, "_calculated_display_frames", None):
                effective_alignment = replace(base, status="ok")
            else:
                slope = base.action_time_per_scene_time or 1.0
                beta = action_frame / action_fps - slope * scene_frame / scene_fps
                effective_alignment = replace(
                    base, status="ok", project_id=project_id, recording_id=recording_id,
                    action_time_at_scene_zero_sec=beta,
                    action_frame_at_scene_zero=beta * action_fps,
                    scene_time_at_action_zero_sec=-beta / slope,
                    scene_frame_at_action_zero=-beta / slope * scene_fps,
                )
        else:
            # Plan §4.2: label the alignment with the real external-video
            # file that was discovered/bound, never a hardcoded name.
            action_video_name = (
                self._sync_pair.action.file_name
                if self._sync_pair.action
                else ""
            ) or "sceneaction.mp4"
            effective_alignment = AlignmentResultView(
                project_id=project_id,
                recording_id=recording_id,
                method="manual_or_dtw",
                status="ok",
                scene_video="sceneview.mp4",
                action_video=action_video_name,
                scene_fps=scene_fps,
                action_fps=action_fps,
                scene_frame_count=scene_descriptor.total_frames,
                action_frame_count=self._sync_pair.action.total_frames if self._sync_pair.action else 0,
                scene_duration_sec=scene_descriptor.duration_us / 1_000_000.0,
                action_duration_sec=self._sync_pair.action.duration_us / 1_000_000.0 if self._sync_pair.action else 0.0,
                sample_fps=10.0,
                direction="scene_to_action",
                coarse_lag_sec=action_time_at_scene_zero_sec,
                coarse_correlation=1.0,
                coarse_peak_margin=1.0,
                dtw_mean_cost=0.0,
                dtw_path_length=0,
                scene_path_coverage=1.0,
                action_path_coverage=1.0,
                action_time_per_scene_time=1.0,
                action_time_at_scene_zero_sec=float(action_time_at_scene_zero_sec),
                action_frame_at_scene_zero=float(action_frame_at_scene_zero),
                scene_time_at_action_zero_sec=float(scene_time_sec),
                scene_frame_at_action_zero=float(scene_frame),
                start_order="action_first" if action_frame >= scene_frame else "scene_first",
                fit_rmse_sec=0.0,
                fit_mad_sec=0.0,
                confidence=base.confidence if base and base.confidence is not None else 1.0,
            )

        self._alignment_confirmation_running = True
        self.page10_pending_badge.setText("正在确认")
        self.page10_action_status.setText("正在保存已确认的逐帧对应表…")
        self.set_mapping_available(False, "逐帧对应表确认完成后可执行外部视频匹配。")
        self._update_confirm_button_state()
        self.alignment_confirmed.emit(effective_alignment)

    def set_alignment_confirmation_finished(self, result: AlignmentResultView) -> None:
        """Apply only the frame map successfully confirmed by the backend."""
        self._alignment_confirmation_running = False
        self._confirmed_alignments_by_recording[result.recording_id] = result
        self._calculated_alignments_by_recording[result.recording_id] = result
        if result.recording_id != self._active_recording_id:
            self._refresh_batch_buttons()
            return
        self._current_alignment = result
        self._calculated_alignment = result
        self.page10_pending_badge.setText("时间对齐完成")
        self.page10_action_status.setText("已确认并保存逐帧对应表，可执行外部视频匹配。")
        self._render_alignment_result(result)
        self.set_mapping_available(True, "已确认逐帧对应表，可执行外部视频匹配。")
        self._update_confirm_button_state()
        self._refresh_batch_buttons()
        scene_frame = max(0, int(round(result.scene_frame_at_action_zero or 0)))
        action_frame = max(0, int(round(result.action_frame_at_scene_zero or 0)))
        self.seek_frame_requested.emit(scene_frame)
        self.external_seek_frame_requested.emit(action_frame)

    def set_alignment_confirmation_error(self, error: object) -> None:
        self._alignment_confirmation_running = False
        self.page10_pending_badge.setText("确认失败")
        message = str(getattr(error, "message", error) or "无法保存逐帧对应表")
        self.set_mapping_available(False, "请重试确认时间对齐。")
        self.page10_action_status.setText(f"确认失败：{message}")
        self._update_confirm_button_state()
        self._refresh_batch_buttons()

    def _handle_alignment_requested(self) -> None:
        pair = self._sync_pair
        target_ids = tuple(self.selected_recording_ids())
        if not target_ids:
            if pair is None or pair.action is None or pair.availability != "available":
                return
            target_ids = (pair.recording_id,)
        elif len(target_ids) == 1 and pair is not None and pair.recording_id == target_ids[0]:
            if pair.action is None or pair.availability != "available":
                return
        project_id = (
            (pair.project_id if pair is not None else "")
            or (self._source.project_id if self._source is not None else "")
            or (self._recording_choices[0].project_id if self._recording_choices else "")
        )
        if not project_id:
            return
        self._alignment_running = True
        self._alignment_user_triggered = True
        for rid in target_ids:
            self._confirmed_alignments_by_recording.pop(rid, None)
        if self._active_recording_id in target_ids:
            self._current_alignment = None
            self._mapping_available = False
        self.page10_confirm_align_button.setEnabled(False)
        self.page10_pending_badge.setText("同步计算中")
        self.page10_action_status.setText("正在执行视频特征对齐…")
        self._refresh_batch_buttons()
        init_win = float(self.page10InitialWindowCombo.currentData())
        enable_chk = self.page10EnableCheckpointsCheck.isChecked()
        chk_interval = float(self.page10CheckpointIntervalCombo.currentData())
        chk_win = float(self.page10CheckpointWindowCombo.currentData())

        if init_win == -1.0:
            # “全视频”选项：按照切断参数（抽样间隔与检测时长）进行长视频分段切断与局部对齐
            # 初始对齐窗口采用检测时长（前 15 秒），并启用长视频漂移补偿切断
            actual_init_win = chk_win if chk_win > 0 else 15.0
            actual_enable_chk = enable_chk
        else:
            # 除了“全视频”以外的选项（前 30 秒、前 60 秒等）：
            # 视频长度不够 2分钟/5分钟切断跨度，直接使用检测时长参数（前 15 秒），不执行后续切断
            actual_init_win = chk_win if chk_win > 0 else 15.0
            actual_enable_chk = False

        request = SyncAlignmentRequestView(
            project_id=project_id,
            recording_id=target_ids[0],
            recording_ids=target_ids,
            method="motion_dtw",
            initial_window_sec=actual_init_win,
            enable_checkpoints=actual_enable_chk,
            checkpoint_interval_sec=chk_interval,
            checkpoint_window_sec=chk_win,
            min_motion_sigma=float(self.page10MotionSigmaCombo.currentData()),
            max_offset_sec=float(self.page10MaxOffsetCombo.currentData()),
        )
        self.batch_alignment_requested.emit(request, target_ids)
        self.alignment_requested.emit(request)

    def _select_active_recording(self, recording_id: str) -> None:
        self._active_recording_id = str(recording_id)
        if len(self._selected_recording_ids) <= 1:
            self._selected_recording_ids = [self._active_recording_id]
            self._selection_initialized = True
            self._user_cleared_selection = False
        self.recording_browser.set_current_recording(recording_id)
        self._refresh_batch_buttons()

    def set_presentation(
        self,
        presentation: FramePresentationView,
        source: SceneVideoDescriptorView | None = None,
    ) -> None:
        source = source or self._source
        frame_index = presentation.frame.frame_index
        if not self.page10_scene_timeline.isSliderDown():
            self.page10_scene_timeline.blockSignals(True)
            self.page10_scene_timeline.setValue(frame_index)
            self.page10_scene_timeline.blockSignals(False)
        gaze_position = None
        gaze_valid = True
        sample = presentation.primary_sample
        if sample is not None and sample.gaze_x is not None and sample.gaze_y is not None:
            gaze_position = QPointF(float(sample.gaze_x), float(sample.gaze_y))
            gaze_valid = bool(sample.gaze_valid)
        self.page10_scene_video_canvas.set_frame(
            presentation.frame,
            gaze_position,
            gaze_valid=gaze_valid,
            gaze_trail=self._gaze_points(presentation.trail_samples),
        )
        self.page10_scene_video_canvas.set_gaze_overlay(
            self._settings.gaze_overlay_enabled,
            available=True,
        )
        self.page10_scene_video_canvas.set_gaze_trail_enabled(
            self._settings.gaze_trail_enabled,
        )
        self._update_scene_progress_labels(presentation.frame_time_us, frame_index)
        self._maybe_start_sync_playback()

        # Master-Clock Lockstep Correction:
        # When both streams are playing together in synchronized mode,
        # ensure external video does not drift behind due to 4K decode lag.
        both_playing = (
            self._scene_playback_state == PlaybackState.PLAYING
            and self._external_playback_state == PlaybackState.PLAYING
        )
        if both_playing and not self._sync_start_pending and getattr(self, "_sync_lock_active", False):
            expected_external = self._aligned_external_frame(frame_index)
            if expected_external is not None:
                current_external = self._external_current_frame_index
                drift = expected_external - current_external
                # If external video has drifted by 15 or more frames, seek to re-align
                if abs(drift) >= 15 and not getattr(self, "_sync_correcting", False):
                    self._sync_correcting = True
                    self.external_seek_frame_requested.emit(expected_external)
                    self.page10_action_status.setText(
                        f"外部视频已按对齐表跳至第 {max(0, int(expected_external)):06d} 帧（纠偏）。"
                    )
                elif abs(drift) < 5:
                    self._sync_correcting = False

    def set_playback_state(self, state: PlaybackState) -> None:
        self._scene_playback_state = state
        self._backend_connected = state in {
            PlaybackState.LOADING,
            PlaybackState.READY,
            PlaybackState.PLAYING,
            PlaybackState.PAUSED,
            PlaybackState.SEEKING,
            PlaybackState.ENDED,
        }
        if state == PlaybackState.PLAYING:
            set_playback_icon(self.page10_play_button, "pause", primary=True)
            self.page10_play_button.setToolTip("暂停")
        else:
            set_playback_icon(self.page10_play_button, "play", primary=True)
            self.page10_play_button.setToolTip("播放")
        self._update_sync_play_button()
        if hasattr(self, "page10_scene_status_label"):
            if state == PlaybackState.PLAYING:
                self.page10_scene_status_label.setText("● 播放中")
            elif state == PlaybackState.PAUSED:
                self.page10_scene_status_label.setText("● 已暂停")
            elif state in {PlaybackState.READY, PlaybackState.SEEKING}:
                self.page10_scene_status_label.setText("● 已就绪")
            elif state == PlaybackState.LOADING:
                self.page10_scene_status_label.setText("● 加载中")
            else:
                self.page10_scene_status_label.setText("● 未加载")
        enabled = (
            self._source is not None
            and self._source.video_available
            and state not in {
                PlaybackState.EMPTY,
                PlaybackState.LOADING,
                PlaybackState.ERROR,
            }
        )
        self._update_playback_enabled(enabled)
        self.page10_linked_badge.setText(
            "双路时间轴联动" if enabled else "双路时间轴联动 · 待接入"
        )
        self.page10_scene_video_canvas.set_backend_connected(enabled)
        self._maybe_start_sync_playback()

    def set_external_presentation(
        self,
        presentation: FramePresentationView,
        source: SceneVideoDescriptorView | None = None,
    ) -> None:
        source = source or (self._sync_pair.action if self._sync_pair else None)
        frame_index = presentation.frame.frame_index
        if not self.page10_external_timeline.isSliderDown():
            self.page10_external_timeline.blockSignals(True)
            self.page10_external_timeline.setValue(frame_index)
            self.page10_external_timeline.blockSignals(False)
        sample = presentation.primary_sample
        gaze_position = None
        gaze_valid = True
        if sample is not None and sample.gaze_x is not None and sample.gaze_y is not None:
            gaze_position = QPointF(float(sample.gaze_x), float(sample.gaze_y))
            gaze_valid = bool(sample.gaze_valid)
        candidate_available = bool(
            sample is not None
            and (
                sample.candidate_available
                or (
                    sample.gaze_x is not None
                    and sample.gaze_y is not None
                    and isfinite(float(sample.gaze_x))
                    and isfinite(float(sample.gaze_y))
                )
            )
        )
        self.page10_external_video_canvas.set_frame(
            presentation.frame,
            gaze_position,
            gaze_valid=gaze_valid,
            gaze_trail=self._gaze_points(presentation.trail_samples),
            candidate_available=candidate_available,
            mapping_valid=sample.mapping_valid if sample is not None else None,
            manual_review_required=(
                sample.manual_review_required if sample is not None else False
            ),
            evidence_backed=sample.evidence_backed if sample is not None else None,
            mapping_reason=sample.mapping_reason if sample is not None else None,
        )
        self.page10_external_video_canvas.set_gaze_overlay(
            self._settings.gaze_overlay_enabled,
            available=self._external_gaze_available(),
            reason=self._external_gaze_reason(),
        )
        self.page10_external_video_canvas.set_gaze_trail_enabled(
            self._settings.gaze_trail_enabled,
        )
        if sample is not None and sample.manual_review_required:
            self.page10_gaze_overlay_status.setText("外部注视候选 · 需人工复核")
        self._update_external_progress_labels(presentation.frame_time_us, frame_index)
        self._maybe_start_sync_playback()

    def set_external_playback_state(self, state: PlaybackState) -> None:
        self._external_playback_state = state
        if state == PlaybackState.PLAYING:
            set_playback_icon(self.page10_external_play_button, "pause", primary=True)
            self.page10_external_play_button.setToolTip("暂停")
        else:
            set_playback_icon(self.page10_external_play_button, "play", primary=True)
            self.page10_external_play_button.setToolTip("播放")
        if hasattr(self, "page10_external_status_label"):
            if state == PlaybackState.PLAYING:
                self.page10_external_status_label.setText("● 播放中")
            elif state == PlaybackState.PAUSED:
                self.page10_external_status_label.setText("● 已暂停")
            elif state in {PlaybackState.READY, PlaybackState.SEEKING}:
                self.page10_external_status_label.setText("● 已就绪")
            elif state == PlaybackState.LOADING:
                self.page10_external_status_label.setText("● 加载中")
            else:
                self.page10_external_status_label.setText("● 未加载")
        ready = bool(
            self._sync_pair is not None
            and self._sync_pair.action is not None
            and self._sync_pair.availability == "available"
            and state not in {PlaybackState.EMPTY, PlaybackState.ERROR, PlaybackState.LOADING}
        )
        for widget in (
            self.page10_external_play_button,
            self.page10_external_jump_start_button,
            self.page10_external_step_back_button,
            self.page10_external_step_forward_button,
            self.page10_external_jump_end_button,
            self.page10_external_timeline,
        ):
            widget.setEnabled(ready)
        self._update_sync_play_button()
        scene_ready = bool(
            self._backend_connected
            and self._source is not None
            and self._source.video_available
            and self._scene_playback_state not in {
                PlaybackState.EMPTY,
                PlaybackState.LOADING,
                PlaybackState.ERROR,
            }
        )
        self.page10_sync_play_button.setEnabled(bool(scene_ready and ready))
        if state == PlaybackState.ERROR:
            self.page10_external_video_canvas.set_external_availability(
                False, "外部视频解码失败"
            )
        elif state in {PlaybackState.READY, PlaybackState.PAUSED, PlaybackState.PLAYING, PlaybackState.ENDED}:
            if self._sync_pair and self._sync_pair.action:
                self.page10_external_video_canvas.set_external_availability(True, "")
        self._apply_gaze_overlay()
        self._maybe_start_sync_playback()

    def set_backend_connected(self, connected: bool) -> None:
        self._backend_connected = bool(connected)
        enabled = bool(connected and self._source is not None and self._source.video_available)
        self._update_playback_enabled(enabled)
        self.page10_linked_badge.setText(
            "双路时间轴联动" if enabled else "双路时间轴联动 · 待接入"
        )
        self.page10_scene_video_canvas.set_backend_connected(enabled)

    def set_settings(self, settings: SyncPreviewSettingsView) -> None:
        self._settings = settings
        self.page10_gaze_overlay_toggle.blockSignals(True)
        self.page10_gaze_overlay_toggle.setChecked(settings.gaze_overlay_enabled)
        self.page10_gaze_overlay_toggle.blockSignals(False)
        phase_index = self.page10_transform_combo.findData(settings.mapping_phase)
        if phase_index < 0:
            phase_index = self.page10_transform_combo.findData("p0")
        mode_index = self.page10_mapping_mode_combo.findData(settings.mapping_mode)
        if mode_index < 0:
            mode_index = self.page10_mapping_mode_combo.findData("keyframe_mast3r")
        profile_id = {
            "standard": 0,
            "results_only": 1,
            "preview": 2,
        }.get(settings.mapping_output_profile, 0)
        self._update_mapping_output_profile_hint(profile_id)
        slider_value = max(
            self.page10_ransac_slider.minimum(),
            min(
                self.page10_ransac_slider.maximum(),
                round(settings.local_homography_ransac_threshold_norm * 1000),
            ),
        )
        for widget in (
            self.page10_transform_combo,
            self.page10_mapping_mode_combo,
            self.page10_ransac_slider,
        ):
            widget.blockSignals(True)
        self.page10_transform_combo.setCurrentIndex(phase_index)
        self.page10_mapping_mode_combo.setCurrentIndex(mode_index)
        self.page10_sampling_group.button(profile_id).setChecked(True)
        self.page10_ransac_slider.setValue(slider_value)
        for widget in (
            self.page10_transform_combo,
            self.page10_mapping_mode_combo,
            self.page10_ransac_slider,
        ):
            widget.blockSignals(False)
        self._update_mapping_phase_controls()
        if self._event_sources is not None:
            self.set_event_sources(
                self._event_sources,
                recording_id=self._event_sources_recording_id,
            )
        self._apply_gaze_overlay()

    def set_gaze_transfer_state(self, state: GazeTransferResultView | None) -> None:
        self._gaze_transfer_state = state
        available = self._external_gaze_available()
        reason = self._external_gaze_reason()
        self.page10_external_video_canvas.set_gaze_overlay(
            self._settings.gaze_overlay_enabled,
            available=available,
            reason=reason,
        )
        if available:
            self.page10_gaze_overlay_status.setText("场景 + 外部可用")
        else:
            self.page10_gaze_overlay_status.setText("场景可用 · 外部未转移")
        if state is not None:
            if state.status == "completed" and state.external_gaze_available:
                self._has_mapping = True
                self.page10_action_status.setText("外部注视转移完成")
            else:
                self.page10_action_status.setText(
                    f"外部注视不可用：{state.unavailable_reason or state.status}"
                )
        self._update_action_card_state()
        self._apply_gaze_overlay()

    def _external_gaze_available(self) -> bool:
        state = self._gaze_transfer_state
        if (
            state is not None
            and state.alignment_accepted
            and state.external_gaze_available
            and state.status == "completed"
        ):
            return True
        if (
            self._current_alignment is not None
            and str(getattr(self._current_alignment, "status", "")).casefold() == "ok"
        ):
            return True
        return False

    @staticmethod
    def _gaze_points(
        samples: Iterable[object],
    ) -> tuple[tuple[float, float, bool], ...]:
        """Convert shared overlay samples without changing their validity."""
        points: list[tuple[float, float, bool]] = []
        for sample in samples:
            x = getattr(sample, "gaze_x", None)
            y = getattr(sample, "gaze_y", None)
            if x is None or y is None:
                continue
            try:
                points.append((float(x), float(y), bool(getattr(sample, "gaze_valid", True))))
            except (TypeError, ValueError):
                continue
        return tuple(points)

    def _external_gaze_reason(self) -> str:
        state = self._gaze_transfer_state
        if state is None:
            return "完成时间对齐并运行空间注视转移后显示"
        if not state.alignment_accepted:
            return "等待已确认的时间对齐结果"
        return state.unavailable_reason or "空间注视转移尚未完成"

    def _apply_gaze_overlay(self) -> None:
        enabled = self._settings.gaze_overlay_enabled
        self.page10_scene_video_canvas.set_gaze_overlay(enabled, available=True)
        self.page10_scene_video_canvas.set_gaze_trail_enabled(
            self._settings.gaze_trail_enabled,
        )
        self.page10_external_video_canvas.set_gaze_overlay(
            enabled,
            available=self._external_gaze_available(),
            reason=self._external_gaze_reason(),
        )
        self.page10_external_video_canvas.set_gaze_trail_enabled(
            self._settings.gaze_trail_enabled,
        )

    def set_external_sync_state(self, state: ExternalSyncStateView | None) -> None:
        if state is None or state.availability == "unavailable":
            self.page10_linked_badge.setText("双路时间轴联动 · 待接入")
            if not self._mapping_available and not self._mapping_running:
                self.page10_action_status.setText("后端能力待接入")
            return
        self.page10_action_status.setText(f"外部视频：{state.status}")

    def set_alignment_started(self, task_id: str) -> None:
        del task_id
        self._alignment_running = True
        self.page10_auto_align_button.setText("自动对齐计算中…")
        self._set_alignment_match_quality(None)
        self.page10_pending_badge.setText("同步计算中")
        self.page10_pending_badge.setToolTip("")
        self.page10_action_status.setText("正在提取运动特征…")
        self.page10_source_identity_button.setEnabled(False)
        self._update_confirm_button_state()
        self._refresh_batch_buttons()

    def set_alignment_progress(self, view: ProgressView) -> None:
        if not self._alignment_running:
            return
        self.page10_action_status.setText(view.message or view.stage)

    def set_alignment_finished(self, result: AlignmentResultView) -> None:
        if result.recording_id:
            self._calculated_alignments_by_recording[result.recording_id] = result
        self._alignment_running = False
        self.page10_source_identity_button.setEnabled(
            self.page10_source_identity_button.isVisible()
            and not self._source_identity_verification_running
        )
        self.page10_auto_align_button.setText("重新运行特征匹配")
        if (
            self._active_recording_id
            and result.recording_id
            and result.recording_id != self._active_recording_id
        ):
            self._alignment_user_triggered = False
            self._refresh_batch_buttons()
            return
        self._calculated_alignment = result
        self._update_confirm_button_state()
        self._set_alignment_match_quality(result.confidence, result)

        scene_frame = result.scene_frame_at_action_zero or 0
        action_frame = result.action_frame_at_scene_zero or 0
        self._calculated_display_frames = (max(0, int(round(scene_frame))), max(0, int(round(action_frame))))
        self.page10_scene_frame_edit.setText(f"{self._calculated_display_frames[0]:06d}")
        self.page10_scene_frame_time.setText(f"({scene_frame / max(result.scene_fps, 1e-9):.3f}s)")
        self.page10_external_frame_edit.setText(f"{max(0, int(round(action_frame))):06d}")
        self.page10_external_frame_time.setText(f"({action_frame / max(result.action_fps, 1e-9):.3f}s)")

        confidence = result.confidence
        confidence_text = f"{confidence * 100:.1f}%" if confidence is not None else "待确认"
        self._alignment_user_triggered = False
        self._render_alignment_result(result)

        map_error = self._frame_sync_map_unavailable_reason(result)
        if map_error:
            self.page10_pending_badge.setText("待核对")
            self.page10_pending_badge.setToolTip(map_error)
            self.page10_action_status.setText(f"特征匹配完成（提示：{map_error}），请核对后点击确认。")
            self.set_mapping_available(False, map_error)
        elif (
            result.recording_id in self._confirmed_alignments_by_recording
            or getattr(result, "accepted", False)
            or "confirmed_" in (result.output_dir or "")
        ):
            # A confirmed map can be restored without emitting another user confirmation
            self._confirmed_alignments_by_recording[result.recording_id] = result
            self._current_alignment = result
            self.page10_pending_badge.setText("时间对齐完成")
            self.page10_pending_badge.setToolTip("")
            self.page10_action_status.setText("起始帧与逐帧对应已确认，可执行外部注视转移。")
            self.set_mapping_available(True, "已确认逐帧对应表，可执行外部视频匹配。")
        elif not result.ambiguity_reason and str(result.status).casefold() in {
            "ok", "accepted", "completed"
        }:
            # Clean result: the controller saves it automatically and then
            # reports set_alignment_confirmation_finished; no click needed.
            self.page10_pending_badge.setText("正在保存")
            self.page10_action_status.setText(
                f"特征匹配完成（外部 Shift: {action_frame:.0f} 帧 · 置信度 {confidence_text}），"
                "正在保存逐帧对应表；如需微调可修改帧号后点击确认。"
            )
            self.set_mapping_available(False, "对齐已完成，正在保存逐帧对应表…")
        else:
            self.page10_pending_badge.setText("待确认")
            ambiguity = f" · {result.ambiguity_reason}" if result.ambiguity_reason else ""
            self.page10_action_status.setText(
                f"特征匹配完成（外部 Shift: {action_frame:.0f} 帧 · 置信度 {confidence_text}{ambiguity}），请点击确认以生效。"
            )
            self.set_mapping_available(False, "特征对齐已计算，请点击确认应用。")
        self._refresh_batch_buttons()

    def _render_alignment_result(self, result: AlignmentResultView) -> None:
        """Show a calculation receipt independently of live progress feedback."""
        shift = float(result.action_frame_at_scene_zero or 0.0)
        slope = float(result.action_time_per_scene_time or 1.0)
        drift = (slope - 1.0) * float(result.scene_duration_sec) * float(result.action_fps)
        csv_path = str(result.diagnostic_files.get("frame_sync_map", "") or "")
        csv_name = csv_path.replace("\\", "/").rsplit("/", 1)[-1] if csv_path else "未生成"
        count = len(result.frame_sync_map) if result.frame_sync_map is not None else 0
        csv_text = f"CSV：{csv_name} · {count:,} 个有效帧对应" if csv_path else "手动时间对齐 · 确认后生成逐帧 CSV"
        # Two short lines fit the fixed-height card; the long form lives in
        # the tooltip.
        self.page10_alignment_result_label.setText(
            f"起始偏移 {shift:+.2f} 帧 · 漂移 {drift:+.2f} 帧\n{csv_text}"
        )
        detail = (
            f"计算完成 · 起始偏移 {shift:+.2f} 帧\n"
            f"全片线性漂移约 {drift:+.2f} 帧（相对起点）\n"
            + (csv_path or "手动对齐尚未生成逐帧 CSV")
        )
        if result.ambiguity_reason:
            detail += f"\n需人工确认：{result.ambiguity_reason}"
        self.page10_alignment_result_label.setToolTip(detail)

    def set_alignment_error(self, error: object) -> None:
        self._alignment_running = False
        self.page10_source_identity_button.setEnabled(
            self.page10_source_identity_button.isVisible()
            and not self._source_identity_verification_running
        )
        self.page10_auto_align_button.setText("重新运行特征匹配")
        self._set_alignment_match_quality(None)
        self.page10_pending_badge.setText("同步失败")
        message = str(getattr(error, "message", error))
        suggested_action = str(getattr(error, "suggested_action", "") or "").strip()
        if suggested_action:
            message = f"{message} 建议：{suggested_action}"
        self.set_mapping_available(False, "请先完成并确认时间对齐。")
        self.page10_action_status.setText(f"同步失败：{message}")
        self._refresh_batch_buttons()

    def set_alignment_cancelled(self, _task_id: str) -> None:
        self._alignment_running = False
        self.page10_source_identity_button.setEnabled(
            self.page10_source_identity_button.isVisible()
            and not self._source_identity_verification_running
        )
        self.page10_auto_align_button.setText("重新运行特征匹配")
        self._set_alignment_match_quality(None)
        self.page10_pending_badge.setText("待执行空间转移")
        self.page10_action_status.setText("时间对齐已取消")
        self.set_mapping_available(False, "请先完成并确认时间对齐。")
        self._refresh_batch_buttons()

    def set_alignment_batch_finished(self, result: object) -> None:
        """Show a compact batch receipt without changing the active alignment."""
        items = tuple(getattr(result, "items", ()) or ())
        if not items:
            return
        self._alignment_running = False
        for item in items:
            alignment = getattr(item, "alignment", None)
            if alignment is not None and alignment.recording_id:
                self._calculated_alignments_by_recording[alignment.recording_id] = alignment
        self.page10_auto_align_button.setText("重新运行特征匹配")
        self.page10_source_identity_button.setEnabled(
            self.page10_source_identity_button.isVisible()
            and not self._source_identity_verification_running
        )
        counts = (
            int(getattr(result, "success_count", 0)),
            int(getattr(result, "failed_count", 0)),
            int(getattr(result, "cancelled_count", 0)),
            int(getattr(result, "not_run_count", 0)),
        )
        status = str(getattr(getattr(result, "status", ""), "value", getattr(result, "status", "")))
        total = len(items)
        if status == "cancelled":
            summary_text = f"批量已取消 · {counts[0]}/{total} 成功"
        elif status == "partial":
            summary_text = f"部分完成 · {counts[0]}/{total} 成功"
        elif status == "failed":
            summary_text = f"全部失败 · 0/{total} 成功"
        else:
            summary_text = f"批量完成 · {counts[0]}/{total} 成功"
        status_labels = {
            "success": "成功",
            "failed": "失败",
            "cancelled": "已取消",
            "not_run": "未运行",
        }
        details = []
        for item in items:
            item_status = str(
                getattr(getattr(item, "status", ""), "value", getattr(item, "status", ""))
            )
            line = f"{getattr(item, 'recording_id', '未知录制')}：{status_labels.get(item_status, item_status)}"
            error_message = str(getattr(item, "error_message", "") or "").strip()
            suggested_action = str(getattr(item, "suggested_action", "") or "").strip()
            if error_message:
                line = f"{line}；{error_message}"
            if suggested_action:
                line = f"{line} 建议：{suggested_action}"
            details.append(line)
        details.insert(
            0,
            f"结果：成功 {counts[0]}，失败 {counts[1]}，已取消 {counts[2]}，未运行 {counts[3]}。",
        )
        self.page10_pending_badge.setToolTip("\n".join(details))

        current_id = self._active_recording_id
        requested_ids = tuple(getattr(result, "requested_recording_ids", ()) or ())
        if len(items) > 1 and current_id and current_id in requested_ids:
            current_status = self.page10_action_status.text().strip()
            if summary_text not in current_status:
                self.page10_action_status.setText(
                    f"{current_status}  ·  {summary_text}".strip(" ·")
                )
        elif len(items) > 1:
            self.page10_pending_badge.setText(summary_text)
        if current_id and current_id not in requested_ids:
            self.page10_pending_badge.setText(summary_text)
            self.page10_action_status.setText(
                "本次批量对齐已结束；当前选中的录制不在本次范围内。"
            )
            if len(items) == 1 and getattr(items[0], "alignment", None) is not None:
                target = items[0].recording_id
                self.page10_action_status.setText(f"对齐计算完成，正在打开录制 {target} 的结果。")
                self.recording_selected.emit(target)
        self._update_confirm_button_state()
        self._refresh_batch_buttons()

    def _frame_sync_map_unavailable_reason(self, alignment: AlignmentResultView) -> str:
        if not alignment.frame_sync_map_declared:
            return ""
        if alignment.frame_sync_map_error:
            return str(alignment.frame_sync_map_error)
        if alignment.frame_sync_map is None:
            return "所选对齐声明了逐帧对应表，但表不可用。"
        scene = self._source or (self._sync_pair.scene if self._sync_pair else None)
        action = self._sync_pair.action if self._sync_pair else None

        if scene is not None:
            scene_expected_fps = float(alignment.scene_fps or 0.0)
            scene_actual_fps = float(scene.fps or 0.0)
            if (
                scene_expected_fps > 0.0
                and scene_actual_fps > 0.0
                and abs(scene_expected_fps - scene_actual_fps) > max(0.5, scene_expected_fps * 0.02)
            ):
                return "当前场景视频 FPS 与所选逐帧对应表不一致；请重新运行 motion-DTW。"
            scene_fps = scene_actual_fps if scene_actual_fps > 0.0 else (scene_expected_fps or 30.0)
            scene_tol = max(15, int(round(scene_fps * 0.5)))
            if (
                int(alignment.scene_frame_count or 0) > 0
                and int(scene.total_frames or 0) > 0
                and abs(int(scene.total_frames) - int(alignment.scene_frame_count)) > scene_tol
            ):
                return "当前场景视频帧数与所选逐帧对应表不一致；请重新运行 motion-DTW。"

        if action is not None:
            action_expected_fps = float(alignment.action_fps or 0.0)
            action_actual_fps = float(action.fps or 0.0)
            if (
                action_expected_fps > 0.0
                and action_actual_fps > 0.0
                and abs(action_expected_fps - action_actual_fps) > max(0.5, action_expected_fps * 0.02)
            ):
                return "当前外部视频 FPS 与所选逐帧对应表不一致；请重新运行 motion-DTW。"
            action_fps = action_actual_fps if action_actual_fps > 0.0 else (action_expected_fps or 30.0)
            action_tol = max(15, int(round(action_fps * 0.5)))
            if (
                int(alignment.action_frame_count or 0) > 0
                and int(action.total_frames or 0) > 0
                and abs(int(action.total_frames) - int(alignment.action_frame_count)) > action_tol
            ):
                return "当前外部视频帧数与所选逐帧对应表不一致；请重新运行 motion-DTW。"

        return ""

    def _set_alignment_match_quality(
        self,
        confidence: float | None,
        alignment: AlignmentResultView | None = None,
    ) -> None:
        """Render motion-DTW alignment confidence below the alignment buttons."""
        if not hasattr(self, "page10_match_confidence_label"):
            return
        map_error = (
            self._frame_sync_map_unavailable_reason(alignment)
            if alignment is not None
            else ""
        )
        if map_error:
            self.page10_match_confidence_label.setText("时间映射不可用 · 逐帧表校验失败")
            self.page10_match_confidence_label.setToolTip(map_error)
            muted = "#77756D" if is_analysis_light_widget(self) else "#64748B"
            self.page10_match_confidence_label.setStyleSheet(
                f"color: {muted}; font-size: 11px; font-weight: 500;"
            )
            return
        if confidence is None:
            self.page10_match_confidence_label.setText("时间对齐置信度：待计算")
            self.page10_match_confidence_label.setToolTip("")
            muted = "#77756D" if is_analysis_light_widget(self) else "#64748B"
            self.page10_match_confidence_label.setStyleSheet(
                f"color: {muted}; font-size: 11px; font-weight: 500;"
            )
            return
        try:
            score = max(0.0, min(1.0, float(confidence)))
            mapping_label = (
                "motion-DTW · 逐帧对应表"
                if alignment is not None and alignment.frame_sync_map_declared
                else "motion-DTW affine"
            )
            self.page10_match_confidence_label.setText(
                f"时间对齐置信度 {score * 100.0:.1f}% · {mapping_label}"
            )
            self.page10_match_confidence_label.setToolTip("")
            accent = "#3B82F6" if is_analysis_light_widget(self) else "#2563EB"
            self.page10_match_confidence_label.setStyleSheet(
                f"color: {accent}; font-size: 11px; font-weight: 600;"
            )
        except (TypeError, ValueError):
            self.page10_match_confidence_label.setText("时间对齐置信度：待计算")
            muted = "#77756D" if is_analysis_light_widget(self) else "#64748B"
            self.page10_match_confidence_label.setStyleSheet(
                f"color: {muted}; font-size: 11px; font-weight: 500;"
            )

    def set_mapping_available(self, available: bool, message: str = "") -> None:
        """Keep the legacy sync-page action state available to old callers."""
        self._mapping_available = bool(available)
        if self._mapping_running:
            return
        self._update_mapping_action_enabled()
        self.page10_run_mapping_button.setToolTip(
            message or "同步页映射后端未在 AOI Mapping 任务中启用。"
        )
        if message:
            self.page10_action_status.setText(message)

    def set_mapping_started(self, task_id: str) -> None:
        del task_id
        self._mapping_running = True
        self.set_gaze_transfer_state(None)
        self.page10_mapping_progress.setValue(0)
        self.page10_mapping_progress.hide()
        self.page10_action_status.setText("正在执行特征匹配与时空注视投影…")
        self._update_action_card_state()

    def _handle_mapping_cancel_requested(self) -> None:
        """Request cancellation once while retaining an honest pending state."""
        if not self._mapping_running:
            return
        self.page10_cancel_mapping_button.setText("正在请求取消…")
        self.page10_cancel_mapping_button.setEnabled(False)
        self.page10_action_status.setText("正在请求取消映射；当前模型步骤结束后将停止。")
        self.mapping_cancel_requested.emit()

    def set_mapping_progress(self, view: ProgressView) -> None:
        if not self._mapping_running:
            return
        percent = max(0, min(100, int(round(view.percent))))
        self.page10_mapping_progress.setValue(percent)
        self.page10_mapping_progress.hide()
        self.page10_action_status.setText(self._mapping_progress_message(view))

    @staticmethod
    def _mapping_progress_message(view: ProgressView) -> str:
        """Turn backend progress codes into operator-facing status text."""
        labels = {
            "sync.gaze_transfer_preflight": "检查注视转移运行环境…",
            "sync.gaze_transfer_load_inputs": "读取眼动、事件与视频时间戳…",
            "sync.gaze_transfer_temporal_mapping": "应用已确认的时间映射…",
            "sync.gaze_transfer_model_ready": "MASt3R / CoTracker 模型已就绪…",
            "sync.gaze_transfer_transfer": "正在计算注视坐标转移…",
            "sync.gaze_transfer_post_fixation": "正在执行固定控制点后处理…",
            "sync.gaze_transfer_fixation_only": "当前映射模式只生成注视阶段样本…",
            "sync.gaze_transfer_publish": "正在发布同步外部源…",
            "sync.gaze_transfer_result_table": "整理转换坐标结果…",
            "sync.gaze_transfer_render_scene": "正在生成眼动仪叠加视频…",
            "sync.gaze_transfer_render_action": "正在生成外部摄像机叠加视频…",
            "sync.gaze_transfer_qa": "生成注视转移质量报告…",
            "sync.gaze_transfer_completed": "外部注视转移完成",
            "sync.gaze_transfer_unavailable": "映射运行环境不可用。",
        }
        return labels.get(view.message or "", view.message or view.stage)

    def set_mapping_finished(self, result: object) -> None:
        self._mapping_running = False
        self.page10_cancel_mapping_button.hide()
        status = str(getattr(result, "status", "")).lower()
        if isinstance(result, GazeTransferResultView):
            self.set_gaze_transfer_state(result)
        if status == "completed":
            self._has_mapping = True
            if hasattr(self, "recording_browser") and self._sync_pair and self._sync_pair.recording_id:
                self.recording_browser.set_mapping_available(self._sync_pair.recording_id, True)
            completion_note = getattr(result, "unavailable_reason", None)
            self.page10_action_status.setText(
                "外部注视转移完成" + ("；" + str(completion_note) if completion_note else "")
            )
        elif status == "cancelled":
            self.page10_action_status.setText("映射已取消。")
        else:
            reason = getattr(result, "unavailable_reason", None) or status or "未知原因"
            self.page10_action_status.setText(
                "映射运行环境不可用：" + str(reason)
                if status == "unavailable"
                else "映射失败：" + str(reason)
            )
        self._update_action_card_state()

    def set_mapping_error(self, error: object) -> None:
        self._mapping_running = False
        self.page10_cancel_mapping_button.hide()
        self.set_gaze_transfer_state(None)
        self.page10_action_status.setText(f"映射失败：{getattr(error, 'message', error)}")
        self.page10_gaze_overlay_status.setText("场景可用 · 外部转移失败")
        self._update_action_card_state()

    def set_mapping_cancelled(self, _task_id: str) -> None:
        self._mapping_running = False
        self.page10_cancel_mapping_button.hide()
        self.page10_action_status.setText("映射已取消。")
        self._update_action_card_state()

    def set_external_camera_enabled(self, enabled: bool) -> None:
        del enabled


