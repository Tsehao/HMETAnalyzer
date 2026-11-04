"""Four-lane signal timeline for the GPS Epoch page.

Lane 0 (注视) reuses the shared Review-canvas fixation rendering untouched.
Lanes 1/2 add numeric polylines (speed km/h, acceleration m/s²) painted through the
same static-tile cache hook (``_paint_additional_lane_items``) the Epoch page
uses, so the card keeps the AOI Mapping / Golden geometry exactly.
Lane 3 (Epoch) reuses Label Epoch's span layout and painter, so both pages show
the same bars, overlap sublayers, colors and tooltips. Lanes use Label Epoch's
26 px row height.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen

from hmet_analyzer.app.pages.analysis.aoi_page import _Page6TimelineCanvas
from hmet_analyzer.app.pages.analysis.aoi_review_page import (
    _ReviewMappingTimelineCanvas,
)
from hmet_analyzer.app.pages.analysis.epoch_labeling_page import _EpochTimelineCanvas
from hmet_analyzer.app.pages.analysis.timeline_render_cache import TimelineIntervalIndex
from hmet_analyzer.app.themes.page5_tokens import (
    GPS_EPOCH_TIMELINE_CANVAS_HEIGHT,
    PAGE5_TIMELINE_LANE_HEIGHT,
)
from hmet_analyzer.app.widgets.gps_signal_series import (
    SignalSegment,
    nearest_sample,
    pixel_envelope,
    signal_segments,
    visible_segments,
)
from hmet_analyzer.app.widgets.gps_speed_display import SPEED_MPS_TO_KMH, format_gps_speed
from hmet_analyzer.application.dto.gps import GpsTrackView

_SPEED_LANE = 1
_CURVE_PEN = QColor("#2563EB")
_ACCELERATION_PEN = QColor("#059669")
_CURVE_TEXT = QColor("#6B7280")
_LANE_PAD = 3.0

# Two consecutive heading fixes further apart than half a circle are a
# 0°/360° wrap, not a real turn; the polyline must break there.
_HEADING_WRAP_THRESHOLD_DEG = 180.0


def split_heading_segments(
    points: tuple[tuple[int, float], ...],
    threshold: float = _HEADING_WRAP_THRESHOLD_DEG,
) -> tuple[tuple[tuple[int, float], ...], ...]:
    """Split a heading series at 0°/360° wraparounds."""
    if not points:
        return ()
    segments: list[tuple[tuple[int, float], ...]] = []
    current: list[tuple[int, float]] = [points[0]]
    for previous, point in zip(points, points[1:]):
        if abs(point[1] - previous[1]) > threshold:
            segments.append(tuple(current))
            current = [point]
        else:
            current.append(point)
    segments.append(tuple(current))
    return tuple(segment for segment in segments if len(segment) >= 1)


class _GpsTimelineCanvas(_ReviewMappingTimelineCanvas):
    """Frame-linked signals with indexed static curves and real-sample hover."""

    LANES = ("注视", "速度", "加速度", "Epoch")
    DEFAULT_VIEWPORT_US = 30_000_000
    TRACK_LABEL_WIDTH = 84
    LANE_EVENT_BAR_HEIGHT = 13
    _PAGE5_EVENT_COLORS = {"fixation": QColor("#A855F7")}
    LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
    # 4 lanes + Golden playhead tag (4 + 4*26 + 6 + 18 + 6 = 138).
    CANVAS_HEIGHT = GPS_EPOCH_TIMELINE_CANVAS_HEIGHT
    _EPOCH_LANE = 3

    epoch_span_clicked = Signal(object)

    # Label Epoch's span layout/tooltip helpers are plain instance methods
    # (no ``super()``), so the GPS canvas binds the very same functions.
    epoch_lane_layout = _EpochTimelineCanvas.epoch_lane_layout
    _ensure_epoch_layout_records = _EpochTimelineCanvas._ensure_epoch_layout_records
    _invalidate_epoch_layout = _EpochTimelineCanvas._invalidate_epoch_layout
    _paint_epoch_lane_spans = _EpochTimelineCanvas._paint_epoch_lane_spans
    _epoch_tooltip = _EpochTimelineCanvas._epoch_tooltip
    _frame_from_x = _EpochTimelineCanvas._frame_from_x
    set_selected_epoch_id = _EpochTimelineCanvas.set_selected_epoch_id
    selected_epoch_id = _EpochTimelineCanvas.selected_epoch_id

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("gpsEpochTimelineCanvas")
        self.setProperty("epochTimeline", True)
        self.setProperty("page5Theme", True)
        self.setProperty("page5Golden", True)
        self.setFixedHeight(self.CANVAS_HEIGHT)
        self.setMouseTracking(True)
        self._speed_series = ()
        self._heading_series = ()
        self._speed_segments = ()
        self._speed_starts = ()
        self._speed_extent = 1.0
        self._acceleration_segments = ()
        self._acceleration_curves = ()
        self._acceleration_starts = ()
        self._acceleration_extent = 1.0
        self._selected_epoch_id: str | None = None
        self._epoch_layout_records: tuple | None = None
        self._epoch_frame_index: TimelineIntervalIndex[tuple] = TimelineIntervalIndex()

    def set_source(self, source) -> None:
        self._invalidate_epoch_layout()
        super().set_source(source)

    def set_epoch_labels(self, labels) -> None:
        self._invalidate_epoch_layout()
        super().set_epoch_labels(labels)

    def set_epoch_spans(self, spans) -> None:
        self._invalidate_epoch_layout()
        super().set_epoch_spans(spans)

    def set_gps_track(self, track: GpsTrackView | None) -> None:
        points = track.points if track is not None and track.aligned else ()
        self._speed_segments = signal_segments(
            ((point.t_session_us, point.speed_mps) for point in points), nonnegative=True
        )
        self._speed_starts = tuple(segment.times[0] for segment in self._speed_segments)
        self._speed_series = tuple(
            point for segment in self._speed_segments for point in segment.points
        )
        self._heading_series = tuple(
            (point.t_session_us, float(point.bearing_deg))
            for point in points if point.bearing_deg is not None
        )
        self._speed_extent = max(1.0, max((v for _, v in self._speed_series), default=0.0) * 1.1)
        self._acceleration_segments = ()
        self._acceleration_curves = ()
        self._acceleration_starts = ()
        self._acceleration_extent = 1.0
        self.setToolTip("")
        self._invalidate_timeline_static_layer()
        self.update()

    def speed_series(self) -> tuple[tuple[int, float], ...]:
        """Source speed values in m/s, unchanged by display units or sampling."""
        return self._speed_series

    def heading_segments(self) -> tuple[tuple[tuple[int, float], ...], ...]:
        return split_heading_segments(self._heading_series)

    def set_acceleration_series(self, segments) -> None:
        """Accept background derivatives; never calculate or smooth them here."""
        curves = []
        for segment in segments:
            for curve in signal_segments(segment):
                if not curves or curve.times[0] > curves[-1].times[-1]:
                    curves.append(curve)
        self._acceleration_curves = tuple(curves)
        self._acceleration_segments = tuple(curve.points for curve in self._acceleration_curves)
        self._acceleration_starts = tuple(curve.times[0] for curve in self._acceleration_curves)
        self._acceleration_extent = max(
            0.1, max((abs(v) for segment in self._acceleration_segments
                      for _, v in segment), default=1.0) * 1.1,
        )
        self.setToolTip("")
        self._invalidate_timeline_static_layer()
        self.update()

    def acceleration_segments(self):
        return self._acceleration_segments

    def _speed_range(self) -> tuple[float, float]:
        return 0.0, self._speed_extent

    def _visible_time_bounds(self, tile_rect: QRectF | None) -> tuple[int, int]:
        if tile_rect is None:
            return self._start_us, self._end_us
        return self._timeline_time_range_for_rect(tile_rect, padding_px=4.0)

    def _paint_additional_lane_items(
        self, painter: QPainter, left: float, right: float, top: float,
        row_height: float, plot_width: float, span: int,
        tile_rect: QRectF | None = None,
    ) -> None:
        if not self._event_spans and self._fixations:
            start_frame, end_frame = self._visible_frame_bounds(tile_rect)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._EVENT_COLORS["fixation"])
            for _, _, start, end in self._fixations_for_frame_range(start_frame, end_frame):
                x1, x2 = self.x_for_frame(start), self.x_for_frame(end)
                bar_y = top + (row_height - 10.0) / 2.0
                painter.drawRoundedRect(QRectF(x1, bar_y, max(4.0, x2 - x1), 10), 3, 3)
        start_us, end_us = self._visible_time_bounds(tile_rect)
        for segment in visible_segments(self._speed_segments, self._speed_starts, start_us, end_us):
            self._paint_series(
                painter, segment, _SPEED_LANE, top, row_height, tile_rect, _CURVE_PEN,
                value_range=self._speed_range(),
            )
        if self._speed_segments:
            self._paint_scale(painter, 1, top, row_height, self._speed_range(), "km/h", SPEED_MPS_TO_KMH)
        # Zero is a reference, not an invented acceleration sample. Keep it static.
        lane_top = top + 2 * row_height + _LANE_PAD
        lane_height = row_height - 2 * _LANE_PAD
        painter.setPen(QPen(QColor("#94A3B8"), 1.0, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(left, lane_top + lane_height / 2.0),
                         QPointF(right, lane_top + lane_height / 2.0))
        for segment in visible_segments(
            self._acceleration_curves, self._acceleration_starts, start_us, end_us
        ):
            self._paint_series(
                painter, segment, 2, top, row_height, tile_rect, _ACCELERATION_PEN,
                value_range=(-self._acceleration_extent, self._acceleration_extent),
            )
        if self._acceleration_curves:
            self._paint_scale(painter, 2, top, row_height,
                              (-self._acceleration_extent, self._acceleration_extent), "m/s²")
        if self._epoch_spans and self._total_frames > 0:
            self._paint_epoch_lane_spans(painter, left, plot_width, top, row_height, tile_rect)

    def _paint_series(
        self, painter: QPainter, segment: SignalSegment, lane_index: int,
        top: float, row_height: float, tile_rect: QRectF | None, color: QColor,
        *, value_range: tuple[float, float],
    ) -> None:
        start_us, end_us = self._visible_time_bounds(tile_rect)
        points = pixel_envelope(segment.visible_points(start_us, end_us), self.x_for_timestamp)
        if not points:
            return
        lane_top = top + lane_index * row_height + _LANE_PAD
        lane_height = row_height - 2 * _LANE_PAD
        vmin, vmax = value_range
        span_v = vmax - vmin if vmax > vmin else 1.0
        path = QPainterPath()
        for index, (timestamp_us, value) in enumerate(points):
            point = QPointF(self.x_for_timestamp(timestamp_us),
                            lane_top + lane_height - (value - vmin) / span_v * lane_height)
            if index == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(color, 1.6, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(path)
        if len(points) == 1:
            painter.setBrush(color)
            painter.drawEllipse(path.currentPosition(), 1.8, 1.8)
            painter.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_scale(self, painter, lane, top, row_height, value_range, unit, scale=1.0):
        lane_top = top + lane * row_height + _LANE_PAD
        painter.setPen(QPen(_CURVE_TEXT))
        font = QFont(painter.font())
        font.setPixelSize(9)
        painter.setFont(font)
        x = self._lane_scale_x(lane)
        # Max label at the lane top, min label on the lane bottom edge; with
        # 26 px lanes both still fit without overlapping (9 px font).
        painter.drawText(QPointF(x, lane_top + 8), f"{value_range[1] * scale:.1f}{unit}")
        painter.drawText(QPointF(x, lane_top + row_height - 2 * _LANE_PAD - 1),
                         f"{value_range[0] * scale:.1f}")

    def _lane_scale_x(self, _lane_index: int) -> float:
        return 6.0

    def _sync_playhead_timestamp(self) -> None:
        # GPS follows the actual video clock; Review's legacy frame-ratio
        # approximation would move a VFR seek to a different GPS time.
        _Page6TimelineCanvas._sync_playhead_timestamp(self)

    def _playhead_fraction(self, frame_idx: int | None = None) -> float:
        return _Page6TimelineCanvas._playhead_fraction(
            self, self._playhead if frame_idx is None else frame_idx
        )

    def _timestamp_at_x(self, x: float) -> int | None:
        right = max(20.0, float(self.width() - 10))
        if x < 0 or x > right:
            return None
        return self._start_us + round(x / right * max(1, self._end_us - self._start_us))

    def signal_tooltip(self, timestamp_us: int) -> str:
        speed = nearest_sample(self._speed_segments, self._speed_starts, timestamp_us)
        acceleration = nearest_sample(
            self._acceleration_curves, self._acceleration_starts, timestamp_us
        )
        speed_text = (f"速度 {format_gps_speed(speed[1])} · GPS样本 {self._format_tick(speed[0])}"
                      if speed else "速度 无数据（km/h）")
        acceleration_text = (
            f"加速度 {acceleration[1]:.2f} m/s² · 样本 {self._format_tick(acceleration[0])}"
            if acceleration else "加速度 无数据（m/s²）"
        )
        return f"会话时间 {self._format_tick(timestamp_us)}\n{speed_text}\n{acceleration_text}"

    def _epoch_span_at(self, pos) -> tuple | None:
        if not self._epoch_spans or self._total_frames <= 0:
            return None
        frame = self._frame_from_x(pos.x())
        for span, rect, label_name, *_rest in self.epoch_lane_layout(
            frame_range=(frame, frame + 1)
        ):
            if rect.contains(pos):
                return span, label_name
        return None

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        hit = self._epoch_span_at(event.position())
        if hit is not None:
            text = self._epoch_tooltip(*hit)
        else:
            timestamp_us = self._timestamp_at_x(event.position().x())
            text = self.signal_tooltip(timestamp_us) if timestamp_us is not None else ""
        if self.toolTip() != text:
            self.setToolTip(text)
        event.accept()

    def leaveEvent(self, event) -> None:
        self.setToolTip("")
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        # Use the existing timestamp-aware frame seek, without Review's fixation
        # hit snapping, so either numeric lane selects the clicked video time.
        hit = (
            self._epoch_span_at(event.position())
            if event.button() == Qt.MouseButton.LeftButton
            else None
        )
        _Page6TimelineCanvas.mousePressEvent(self, event)
        if event.button() == Qt.MouseButton.LeftButton and self._epoch_spans:
            span = hit[0] if hit is not None else None
            self.set_selected_epoch_id(
                str(getattr(span, "epoch_id", "")) if span is not None else None
            )
            self.epoch_span_clicked.emit(span)