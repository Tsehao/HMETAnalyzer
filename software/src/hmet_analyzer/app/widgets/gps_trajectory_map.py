"""Vector GPS trajectory map for the GPS Epoch page.

M2a scope: Web-Mercator-projected track with elapsed-path highlight and a
current-frame marker (circle + heading arrow + speed chip).  Basemap tiles,
zoom and pan arrive in M2b; the projection space is already Web Mercator so
tile layers can share the same transform.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from hmet_analyzer.app.widgets.gps_map_tiles import (
    BasemapTileCache,
    MbtilesMetadata,
    MbtilesTileSource,
    choose_tile_zoom,
    visible_tile_range,
)
from hmet_analyzer.app.widgets.gps_speed_display import format_gps_speed
from hmet_analyzer.application.dto.gps import GpsTrackView

_MARGIN_PX = 24.0
_TRACK_PEN = QColor("#86EFAC")
_ELAPSED_PEN = QColor("#16A34A")
_MARKER_FILL = QColor("#2563EB")
_MARKER_BORDER = QColor("#FFFFFF")
_ARROW_PEN = QColor("#1E293B")
_GRID_PEN = QColor("#E2E8F0")
_TEXT_COLOR = QColor("#6B7280")


@dataclass(frozen=True)
class _MapPoint:
    t_session_us: int
    merc_x: float
    merc_y: float
    latitude: float
    longitude: float
    speed_mps: Optional[float]
    bearing_deg: Optional[float]
    accuracy_m: Optional[float]


def mercator_xy(latitude: float, longitude: float) -> tuple[float, float]:
    lat_rad = math.radians(max(-85.0, min(85.0, latitude)))
    x = (longitude + 180.0) / 360.0
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0
    return x, y


class GpsTrajectoryMap(QWidget):
    """Self-drawn track view; position follows the current video frame."""

    current_point_changed = Signal(object)  # _MapPoint | None

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gpsEpochTrajectoryMap")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(200)
        self.setMouseTracking(False)
        self._points: tuple[_MapPoint, ...] = ()
        self._times: tuple[int, ...] = ()
        self._current_index: Optional[int] = None
        self._current_time_us: Optional[int] = None
        self._status_text: Optional[str] = None
        self._fit_scale = 1.0
        self._fit_offset_x = 0.0
        self._fit_offset_y = 0.0
        # Interaction state: continuous zoom on top of the fit transform plus
        # a pixel pan offset.  Both stay pure-view state; the track itself is
        # rebuilt only when its data changes.
        self._zoom_factor = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._dragging = False
        self._drag_last: Optional[QPointF] = None
        self._basemap_cache: Optional[BasemapTileCache] = None
        self._basemap_meta: Optional[MbtilesMetadata] = None
        self._basemap_status: Optional[str] = None
        self._tile_request_timer = QTimer(self)
        self._tile_request_timer.setSingleShot(True)
        self._tile_request_timer.setInterval(150)
        self._tile_request_timer.timeout.connect(self._request_visible_tiles)

    # ------------------------------------------------------------------
    # Data input
    # ------------------------------------------------------------------
    def set_track(
        self,
        track: Optional[GpsTrackView],
        error_message: Optional[str] = None,
    ) -> None:
        points: list[_MapPoint] = []
        if track is not None and track.aligned:
            for point in track.points:
                merc_x, merc_y = mercator_xy(point.latitude, point.longitude)
                points.append(
                    _MapPoint(
                        t_session_us=point.t_session_us,
                        merc_x=merc_x,
                        merc_y=merc_y,
                        latitude=point.latitude,
                        longitude=point.longitude,
                        speed_mps=point.speed_mps,
                        bearing_deg=point.bearing_deg,
                        accuracy_m=point.accuracy_m,
                    )
                )
        self._points = tuple(points)
        self._times = tuple(point.t_session_us for point in points)
        self._current_index = None
        self._current_time_us = None
        self._zoom_factor = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        if track is None:
            self._status_text = error_message or "GPS 数据未加载"
        elif not track.available:
            self._status_text = "本录制没有 GPS 数据（source/gps.csv 缺失）"
        elif not track.aligned:
            self._status_text = (
                f"GPS 对齐失败：{track.failure_reason or track.alignment_quality}"
            )
        elif not points:
            self._status_text = "GPS 轨迹为空"
        else:
            self._status_text = None
        self._fit_view()
        self._publish_current()
        self._schedule_tile_request()
        self.update()

    def set_current_session_us(self, time_us: Optional[int]) -> None:
        if time_us is None or not self._points:
            if self._current_index is not None or self._current_time_us is not None:
                self._current_index = None
                self._current_time_us = None
                self._publish_current()
                self.update()
            return
        index = self._index_for_time(time_us)
        if index != self._current_index:
            self._current_index = index
            self._current_time_us = time_us
            self._publish_current()
            self.update()
        else:
            self._current_time_us = time_us

    @property
    def current_session_us(self) -> Optional[int]:
        return self._current_time_us

    def current_point(self) -> Optional[_MapPoint]:
        if self._current_index is None:
            return None
        return self._points[self._current_index]

    def point_count(self) -> int:
        return len(self._points)

    def _index_for_time(self, time_us: int) -> int:
        """Nearest fix at or before ``time_us``; the data is 1 Hz, so the
        nearest neighbour keeps the marker honest instead of interpolating."""
        index = bisect_right(self._times, time_us) - 1
        if index < 0:
            index = 0
        if index > 0 and self._points:
            previous = self._points[index - 1]
            current = self._points[index]
            if current.t_session_us != time_us and (
                abs(previous.t_session_us - time_us)
                <= abs(current.t_session_us - time_us)
            ):
                index -= 1
        return min(index, len(self._points) - 1)

    # ------------------------------------------------------------------
    # View / painting
    # ------------------------------------------------------------------
    def _fit_view(self) -> None:
        if not self._points:
            self._fit_scale = 1.0
            self._fit_offset_x = 0.0
            self._fit_offset_y = 0.0
            return
        width = max(1.0, float(self.width()))
        height = max(1.0, float(self.height()))
        xs = [point.merc_x for point in self._points]
        ys = [point.merc_y for point in self._points]
        span_x = max(1e-12, max(xs) - min(xs))
        span_y = max(1e-12, max(ys) - min(ys))
        usable_w = max(10.0, width - 2 * _MARGIN_PX)
        usable_h = max(10.0, height - 2 * _MARGIN_PX)
        self._fit_scale = min(usable_w / span_x, usable_h / span_y)
        self._fit_offset_x = (width - span_x * self._fit_scale) / 2.0 - min(xs) * self._fit_scale
        self._fit_offset_y = (height - span_y * self._fit_scale) / 2.0 - min(ys) * self._fit_scale

    # ------------------------------------------------------------------
    # Effective view transform (fit * zoom + pan)
    # ------------------------------------------------------------------
    def _effective_scale(self) -> float:
        return self._fit_scale * self._zoom_factor

    def _effective_offset(self) -> tuple[float, float]:
        return (
            self._fit_offset_x * self._zoom_factor + self._pan_x,
            self._fit_offset_y * self._zoom_factor + self._pan_y,
        )

    def _to_widget(self, point: _MapPoint) -> QPointF:
        scale = self._effective_scale()
        offset_x, offset_y = self._effective_offset()
        return QPointF(
            point.merc_x * scale + offset_x,
            point.merc_y * scale + offset_y,
        )

    def reset_view(self) -> None:
        """Public fit-all entry for the toolbar button."""
        self._zoom_factor = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._fit_view()
        self._schedule_tile_request()
        self.update()

    def zoom_by(self, factor: float, anchor: Optional[QPointF] = None) -> None:
        """Zoom by ``factor`` keeping ``anchor`` (widget px) fixed."""
        new_zoom = max(0.25, min(4096.0, self._zoom_factor * factor))
        if new_zoom == self._zoom_factor:
            return
        if anchor is None:
            anchor = QPointF(self.width() / 2.0, self.height() / 2.0)
        old_scale = self._effective_scale()
        old_offset_x, old_offset_y = self._effective_offset()
        merc_x = (anchor.x() - old_offset_x) / old_scale
        merc_y = (anchor.y() - old_offset_y) / old_scale
        self._zoom_factor = new_zoom
        new_scale = self._effective_scale()
        # Solve offsets so (merc_x, merc_y) maps back to the anchor.
        self._pan_x = anchor.x() - merc_x * new_scale - self._fit_offset_x * new_zoom
        self._pan_y = anchor.y() - merc_y * new_scale - self._fit_offset_y * new_zoom
        self._schedule_tile_request()
        self.update()

    def _schedule_tile_request(self) -> None:
        if self._basemap_cache is not None:
            self._tile_request_timer.start()

    # ------------------------------------------------------------------
    # Basemap layer
    # ------------------------------------------------------------------
    def set_basemap(
        self, source: Optional[MbtilesTileSource], unavailable_message: Optional[str] = None
    ) -> None:
        self._basemap_status = unavailable_message
        if self._basemap_cache is not None:
            self._basemap_cache.retire()
            self._basemap_cache = None
        self._basemap_meta = None
        if source is None:
            self.update()
            return
        self._basemap_meta = source.metadata
        self._basemap_cache = BasemapTileCache(source, self)
        source.close()
        self._basemap_cache.tiles_ready.connect(lambda _tiles: self.update())
        self._schedule_tile_request()
        self.update()

    def attribution_text(self) -> Optional[str]:
        if self._basemap_meta is None:
            return self._basemap_status
        return self._basemap_meta.attribution or self._basemap_meta.name

    def _current_tile_window(self) -> Optional[tuple[int, int, int, int, int]]:
        """(zoom, x0, y0, x1, y1) covering the viewport, or None w/o basemap."""
        cache = self._basemap_cache
        meta = self._basemap_meta
        if cache is None or meta is None:
            return None
        scale = self._effective_scale()
        offset_x, offset_y = self._effective_offset()
        zoom = choose_tile_zoom(scale * self.devicePixelRatioF(), meta.min_zoom, meta.max_zoom)
        center_merc_x = (self.width() / 2.0 - offset_x) / scale
        center_merc_y = (self.height() / 2.0 - offset_y) / scale
        x0, y0, x1, y1 = visible_tile_range(
            center_merc_x, center_merc_y, scale,
            float(self.width()), float(self.height()), zoom,
        )
        return zoom, x0, y0, x1, y1

    def _request_visible_tiles(self) -> None:
        window = self._current_tile_window()
        if window is None:
            return
        zoom, x0, y0, x1, y1 = window
        assert self._basemap_cache is not None
        self._basemap_cache.request_tiles(
            (zoom, x, y)
            for x in range(x0, x1 + 1)
            for y in range(y0, y1 + 1)
        )

    def _paint_basemap(self, painter: QPainter) -> None:
        window = self._current_tile_window()
        if window is None:
            return
        cache = self._basemap_cache
        meta = self._basemap_meta
        assert cache is not None and meta is not None
        zoom, x0, y0, x1, y1 = window
        scale = self._effective_scale()
        offset_x, offset_y = self._effective_offset()
        n = 1 << zoom
        tile_size = scale / n
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                target = QRectF(
                    x * tile_size + offset_x,
                    y * tile_size + offset_y,
                    tile_size + 1.0,
                    tile_size + 1.0,
                )
                image = cache.image((zoom, x, y))
                if image is not None and not image.isNull():
                    painter.drawImage(target, image)
                    continue
                # Parent-tile placeholder: one quarter of the z-1 tile,
                # blurred by scaling, never a blank hole.
                if zoom > meta.min_zoom:
                    parent = cache.image((zoom - 1, x // 2, y // 2))
                    if parent is not None and not parent.isNull():
                        sub = QRectF(
                            (x % 2) * parent.width() / 2.0,
                            (y % 2) * parent.height() / 2.0,
                            parent.width() / 2.0,
                            parent.height() / 2.0,
                        )
                        painter.drawImage(target, parent, sub)

    # ------------------------------------------------------------------
    # Interaction
    # ------------------------------------------------------------------
    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt override
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.25 if delta > 0 else 1.0 / 1.25
        self.zoom_by(factor, QPointF(event.position()))

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_last = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt override
        if not self._dragging or self._drag_last is None:
            return
        position = event.position()
        self._pan_x += position.x() - self._drag_last.x()
        self._pan_y += position.y() - self._drag_last.y()
        self._drag_last = position
        self._schedule_tile_request()
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._drag_last = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._schedule_tile_request()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._fit_view()
        self._schedule_tile_request()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        has_basemap = self._basemap_cache is not None
        if has_basemap:
            self._paint_basemap(painter)
        else:
            light_theme = bool(self.property("analysisLightTheme"))
            painter.fillRect(self.rect(), QColor("#FFFEFA" if light_theme else "#F8FAFC"))
        if self._status_text is not None or not self._points:
            self._paint_status(painter)
            painter.end()
            return
        if not has_basemap:
            self._paint_grid(painter)
        self._paint_track(painter)
        self._paint_marker(painter)
        self._paint_footer(painter)
        painter.end()

    def _paint_status(self, painter: QPainter) -> None:
        text = self._status_text or "GPS 轨迹为空"
        metrics = QFontMetrics(self.font())
        text_rect = QRectF(
            0.0,
            (self.height() - metrics.height()) / 2.0,
            float(self.width()),
            float(metrics.height() + 4),
        )
        painter.setPen(QPen(_TEXT_COLOR))
        painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignCenter), text)

    def _paint_grid(self, painter: QPainter) -> None:
        pen = QPen(_GRID_PEN, 1.0)
        painter.setPen(pen)
        step = 48.0
        x = step
        while x < self.width():
            painter.drawLine(int(x), 0, int(x), self.height())
            x += step
        y = step
        while y < self.height():
            painter.drawLine(0, int(y), self.width(), int(y))
            y += step

    def _paint_track(self, painter: QPainter) -> None:
        full_path = QPainterPath()
        elapsed_path = QPainterPath()
        started_full = False
        started_elapsed = False
        for index, point in enumerate(self._points):
            position = self._to_widget(point)
            if not started_full:
                full_path.moveTo(position)
                started_full = True
            else:
                full_path.lineTo(position)
            if self._current_index is not None and index <= self._current_index:
                if not started_elapsed:
                    elapsed_path.moveTo(position)
                    started_elapsed = True
                else:
                    elapsed_path.lineTo(position)
        painter.setPen(QPen(_TRACK_PEN, 2.8))
        painter.drawPath(full_path)
        if started_elapsed:
            painter.setPen(QPen(_ELAPSED_PEN, 4.4))
            painter.drawPath(elapsed_path)
            start = self._to_widget(self._points[0])
            painter.setBrush(_ELAPSED_PEN)
            painter.setPen(QPen(_MARKER_BORDER, 1.0))
            painter.drawEllipse(start, 3.0, 3.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_marker(self, painter: QPainter) -> None:
        if self._current_index is None:
            return
        point = self._points[self._current_index]
        center = self._to_widget(point)
        painter.setBrush(_MARKER_FILL)
        painter.setPen(QPen(_MARKER_BORDER, 2.0))
        painter.drawEllipse(center, 6.0, 6.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if point.bearing_deg is not None:
            angle_rad = math.radians(point.bearing_deg)
            dx = math.sin(angle_rad)
            dy = -math.cos(angle_rad)
            painter.setPen(QPen(_ARROW_PEN, 2.0))
            painter.drawLine(
                center + QPointF(dx * 7.0, dy * 7.0),
                center + QPointF(dx * 14.0, dy * 14.0),
            )
        speed_text = format_gps_speed(point.speed_mps)
        metrics = QFontMetrics(self.font())
        chip_rect = QRectF(
            center.x() + 10.0,
            center.y() - 10.0,
            float(metrics.horizontalAdvance(speed_text)) + 10.0,
            float(metrics.height() + 2),
        )
        painter.fillRect(chip_rect, QColor(255, 255, 255, 220))
        painter.setPen(QPen(QColor("#CBD5E1"), 1.0))
        painter.drawRoundedRect(chip_rect, 3.0, 3.0)
        painter.setPen(QPen(_ARROW_PEN))
        painter.drawText(chip_rect, int(Qt.AlignmentFlag.AlignCenter), speed_text)

    def _paint_footer(self, painter: QPainter) -> None:
        parts = [f"{len(self._points)} 点 · 1 Hz GPS"]
        attribution = self.attribution_text()
        if attribution:
            parts.append(attribution)
        painter.setPen(QPen(_TEXT_COLOR))
        painter.drawText(
            8,
            self.height() - 8,
            " · ".join(parts),
        )

    def _publish_current(self) -> None:
        self.current_point_changed.emit(self.current_point())
