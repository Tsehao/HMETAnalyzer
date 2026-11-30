"""QQuickPaintedItem displaying DecodedVideoFrame + gaze/AOI/mask overlays."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Property, QRectF, QSizeF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QCursor, QImage, QPainter, QPen, QPixmap
from PySide6.QtQuick import QQuickPaintedItem

from hmet_analyzer.app.theme.palette import AOI_DEFAULT
from hmet_analyzer.app.widgets.frame_overlay_painter import (
    draw_gaze_overlay,
    draw_gaze_trail,
    draw_mapping_result_annotations,
    draw_mask_image,
    draw_semantic_annotations,
)


_PROMPT_CURSOR: QCursor | None = None


def _prompt_cursor() -> QCursor:
    """Bold crosshair for SAM2 prompting; the stock CrossCursor is a 1px hairline."""
    global _PROMPT_CURSOR
    if _PROMPT_CURSOR is None:
        size, mid = 33, 16
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setPen(QPen(QColor(0, 0, 0, 220), 3))
        painter.drawLine(mid, 3, mid, 29)
        painter.drawLine(3, mid, 29, mid)
        painter.setPen(QPen(QColor(255, 255, 255), 1))
        painter.drawLine(mid, 4, mid, 28)
        painter.drawLine(4, mid, 28, mid)
        painter.setPen(QPen(QColor(AOI_DEFAULT), 1))
        painter.drawPoint(mid, mid)
        painter.end()
        _PROMPT_CURSOR = QCursor(pixmap, mid, mid)
    return _PROMPT_CURSOR


class VideoFrameItem(QQuickPaintedItem):
    """Paints live ``DecodedVideoFrame`` buffers and overlays inside QML."""

    frameSizeChanged = Signal()
    contentRectChanged = Signal()
    hasFrameChanged = Signal()
    promptCursorChanged = Signal()
    #: Left click on the picture, in *decoded frame* pixels (``frame.width_px``
    #: space) - the image the AOI controller hands to SAM2.  Not source pixels.
    clicked = Signal(float, float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setRenderTarget(QQuickPaintedItem.RenderTarget.Image)
        self._frame: Any = None
        self._image: QImage | None = None
        self._overlays: dict[str, Any] = {}
        self._frame_size = QSizeF(0.0, 0.0)
        self._content_rect = QRectF(0.0, 0.0, 0.0, 0.0)
        self._prompt_cursor = False

    def _recompute_content_rect(self) -> None:
        w = self.width()
        h = self.height()
        fw = self._frame_size.width()
        fh = self._frame_size.height()
        if w <= 0 or h <= 0 or fw <= 0 or fh <= 0:
            rect = QRectF(0.0, 0.0, max(0.0, w), max(0.0, h))
        else:
            scale = min(w / fw, h / fh)
            rw = fw * scale
            rh = fh * scale
            rect = QRectF((w - rw) / 2.0, (h - rh) / 2.0, rw, rh)
        if rect != self._content_rect:
            self._content_rect = rect
            self.contentRectChanged.emit()

    def geometryChange(self, newGeometry, oldGeometry) -> None:  # noqa: N802
        super().geometryChange(newGeometry, oldGeometry)
        self._recompute_content_rect()

    @Property(QSizeF, notify=frameSizeChanged)
    def frameSize(self) -> QSizeF:
        return self._frame_size

    @Property(QRectF, notify=contentRectChanged)
    def contentRect(self) -> QRectF:
        return self._content_rect

    @Property(bool, notify=hasFrameChanged)
    def hasFrame(self) -> bool:
        return self._image is not None and not self._image.isNull()

    def _get_prompt_cursor(self) -> bool:
        return self._prompt_cursor

    def _set_prompt_cursor(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._prompt_cursor:
            return
        self._prompt_cursor = enabled
        if enabled:
            self.setCursor(_prompt_cursor())
        else:
            self.unsetCursor()
        self.promptCursorChanged.emit()

    #: True while the frame takes SAM2 point prompts; shows a bold crosshair.
    promptCursor = Property(bool, _get_prompt_cursor, _set_prompt_cursor, notify=promptCursorChanged)

    @Slot(object)
    def set_frame(self, frame: Any) -> None:
        """Bind a ``DecodedVideoFrame`` (or ``None`` to clear) and repaint."""
        had_frame = self.hasFrame
        if frame is None:
            self._frame = None
            self._image = None
            if self._frame_size != QSizeF(0.0, 0.0):
                self._frame_size = QSizeF(0.0, 0.0)
                self.frameSizeChanged.emit()
            self._recompute_content_rect()
            if had_frame:
                self.hasFrameChanged.emit()
            self.update()
            return

        self._frame = frame
        self._image = QImage(
            frame.bgra_bytes,
            frame.width_px,
            frame.height_px,
            frame.bytes_per_line,
            QImage.Format.Format_ARGB32,
        )
        new_size = QSizeF(float(frame.width_px), float(frame.height_px))
        if new_size != self._frame_size:
            self._frame_size = new_size
            self.frameSizeChanged.emit()
        self._recompute_content_rect()
        if not had_frame:
            self.hasFrameChanged.emit()
        self.update()

    @Slot("QVariantMap")
    def set_overlays(self, overlays: dict[str, Any] | None) -> None:
        """Set overlay payload (gaze, trail, mask_image, semantic_annotations, mapping_annotations)."""
        self._overlays = dict(overlays) if overlays else {}
        self.update()

    def paint(self, painter: QPainter) -> None:
        if self._image is None or self._image.isNull():
            return
        self._recompute_content_rect()
        target = self._content_rect
        if target.width() <= 0 or target.height() <= 0:
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(target, self._image)

        ov = self._overlays
        if not ov:
            return
        src_w = int(getattr(self._frame, "source_width_px", 0) or self._frame.width_px)
        src_h = int(getattr(self._frame, "source_height_px", 0) or self._frame.height_px)

        mask_img = ov.get("mask_image")
        if isinstance(mask_img, QImage):
            draw_mask_image(painter, mask_img, target)

        gaze_trail = ov.get("gaze_trail")
        if gaze_trail:
            draw_gaze_trail(painter, gaze_trail, target, src_w, src_h)

        gaze = ov.get("gaze")
        if gaze is not None:
            draw_gaze_overlay(
                painter,
                gaze,
                target,
                src_w,
                src_h,
                manual_review_required=bool(ov.get("gaze_manual_review_required", False)),
            )

        semantic = ov.get("semantic_annotations")
        if semantic:
            draw_semantic_annotations(painter, semantic, target, src_w, src_h)

        points = ov.get("prompt_points")
        if points:
            # SAM2 prompt points live in decoded-frame pixels, like the clicks.
            self._draw_prompt_points(
                painter, points, target, int(self._frame.width_px), int(self._frame.height_px)
            )

        mapping = ov.get("mapping_annotations")
        if mapping:
            draw_mapping_result_annotations(
                painter,
                mapping,
                target,
                src_w,
                src_h,
                gaze_overlay=gaze,
            )

    @staticmethod
    def _draw_prompt_points(painter: QPainter, points: Any, target: QRectF, src_w: int, src_h: int) -> None:
        if src_w <= 0 or src_h <= 0:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        painter.setBrush(QColor(AOI_DEFAULT))
        for x, y in points:
            cx = target.x() + float(x) * target.width() / src_w
            cy = target.y() + float(y) * target.height() / src_h
            painter.drawEllipse(QRectF(cx - 5.0, cy - 5.0, 10.0, 10.0))
        painter.restore()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._frame is not None:
            target = self._content_rect
            pos = event.position()
            if target.contains(pos) and target.width() > 0 and target.height() > 0:
                fw = float(self._frame.width_px)
                fh = float(self._frame.height_px)
                vx = (pos.x() - target.x()) * fw / target.width()
                vy = (pos.y() - target.y()) * fh / target.height()
                self.clicked.emit(max(0.0, min(fw - 1.0, vx)), max(0.0, min(fh - 1.0, vy)))
        super().mousePressEvent(event)
