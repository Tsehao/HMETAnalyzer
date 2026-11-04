from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from hmet_analyzer.app.widgets.resize_scheduler import (
    is_interactive_resize_active,
    register_resize_sensitive_widget,
)
from hmet_analyzer.application.dto.sync_preview import (
    FramePresentationView,
    SyncPreviewSettingsView,
)


class VideoSurface(QWidget):
    """Custom canvas for rendering 16:9 letterboxed video frames and gaze/event overlays."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("syncVideoSurface")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 180)

        self._current_image: Optional[QImage] = None
        self._current_frame_bytes: Optional[bytes] = None
        self._current_presentation: Optional[FramePresentationView] = None
        self._settings = SyncPreviewSettingsView()
        self._placeholder_text = "Scene video preview is unavailable\nuntil the player backend is connected."
        register_resize_sensitive_widget(self)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return max(180, round(width * 9 / 16))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(960, 540)

    def set_placeholder_text(self, text: str) -> None:
        self._placeholder_text = text
        self.update()

    def update_settings(self, settings: SyncPreviewSettingsView) -> None:
        self._settings = settings
        self.update()

    def present_frame(self, presentation: FramePresentationView) -> None:
        self._current_presentation = presentation
        df = presentation.frame
        self._current_frame_bytes = df.bgra_bytes
        # Construct QImage backed directly by the immutable bgra_bytes buffer
        img = QImage(
            self._current_frame_bytes,
            df.width_px,
            df.height_px,
            df.bytes_per_line,
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        self._current_image = img
        self.update()

    def clear(self) -> None:
        self._current_image = None
        self._current_frame_bytes = None
        self._current_presentation = None
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            not is_interactive_resize_active(),
        )

        rect = self.rect()
        painter.fillRect(rect, QColor("#0B0F17"))

        if self._current_image is None or self._current_image.isNull():
            # Draw placeholder
            painter.setPen(QColor("#64748B"))
            font = painter.font()
            font.setPointSize(14)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._placeholder_text)
            return

        # Compute 16:9 / video aspect ratio fit
        img_w = self._current_image.width()
        img_h = self._current_image.height()
        target_aspect = img_w / max(1, img_h)
        widget_aspect = rect.width() / max(1, rect.height())

        if widget_aspect > target_aspect:
            draw_h = rect.height()
            draw_w = round(draw_h * target_aspect)
            draw_x = round((rect.width() - draw_w) / 2)
            draw_y = 0
        else:
            draw_w = rect.width()
            draw_h = round(draw_w / target_aspect)
            draw_x = 0
            draw_y = round((rect.height() - draw_h) / 2)

        target_rect = QRectF(draw_x, draw_y, draw_w, draw_h)
        painter.drawImage(target_rect, self._current_image)

        # Draw overlays if present
        if self._current_presentation:
            self._draw_overlays(painter, target_rect, img_w, img_h)

    def _draw_overlays(self, painter: QPainter, target_rect: QRectF, img_w: int, img_h: int) -> None:
        pres = self._current_presentation
        if not pres:
            return

        scale_x = target_rect.width() / max(1, img_w)
        scale_y = target_rect.height() / max(1, img_h)

        def map_coords(gx: float, gy: float) -> QPointF:
            return QPointF(
                target_rect.left() + gx * scale_x,
                target_rect.top() + gy * scale_y,
            )

        # 1. Gaze Trail
        trail = getattr(pres, "trail_samples", None)
        if self._settings.gaze_trail_enabled and trail:
            trail_poly = QPolygonF()
            for s in trail:
                if getattr(s, "gaze_x", None) is not None and getattr(s, "gaze_y", None) is not None:
                    trail_poly.append(map_coords(s.gaze_x, s.gaze_y))
            if len(trail_poly) > 1:
                pen = QPen(QColor(59, 130, 246, 160), 3)
                painter.setPen(pen)
                painter.drawPolyline(trail_poly)

        # 2. Primary Gaze Point
        prim = getattr(pres, "primary_sample", None)
        if self._settings.gaze_overlay_enabled and prim:
            if prim.gaze_valid and prim.gaze_x is not None and prim.gaze_y is not None:
                pt = map_coords(prim.gaze_x, prim.gaze_y)
                # Outer ring
                painter.setPen(QPen(QColor(34, 197, 94, 220), 2))
                painter.setBrush(QColor(34, 197, 94, 100))
                painter.drawEllipse(pt, 12, 12)
                # Inner dot
                painter.setBrush(QColor(34, 197, 94, 255))
                painter.drawEllipse(pt, 4, 4)

                # Event overlay label
                if self._settings.event_overlay_enabled and prim.event_type:
                    tag_text = f"{prim.event_type.upper()} #{prim.event_index or 0}"
                    painter.setPen(QColor("#FFFFFF"))
                    font = painter.font()
                    font.setPointSize(10)
                    font.setBold(True)
                    painter.setFont(font)
                    painter.drawText(QPointF(pt.x() + 16, pt.y() + 4), tag_text)
            elif not prim.gaze_valid and self._settings.invalid_samples_enabled and prim.gaze_x is not None and prim.gaze_y is not None:
                # Invalid sample X mark
                pt = map_coords(prim.gaze_x, prim.gaze_y)
                painter.setPen(QPen(QColor(239, 68, 68, 200), 2))
                painter.drawLine(QPointF(pt.x() - 6, pt.y() - 6), QPointF(pt.x() + 6, pt.y() + 6))
                painter.drawLine(QPointF(pt.x() - 6, pt.y() + 6), QPointF(pt.x() + 6, pt.y() - 6))
