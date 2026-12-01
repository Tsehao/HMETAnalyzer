"""Painted chart items for QML pages (HistogramItem, ScatterItem)."""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import Property, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtQuick import QQuickPaintedItem

from hmet_analyzer.app.theme.fonts import make_ui_font
from hmet_analyzer.app.theme.generated_tokens import COLORS

_LIGHT = COLORS["light"]


class HistogramItem(QQuickPaintedItem):
    """Lightweight bar-histogram painted item for fixation duration / QA charts."""

    binsChanged = Signal()
    colorChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._bins: list[float] = []
        self._bar_color = QColor(_LIGHT["data-fixation"])

    @Property("QVariantList", notify=binsChanged)
    def bins(self) -> list[float]:
        return self._bins

    @bins.setter
    def bins(self, value: list[Any]) -> None:
        parsed = [max(0.0, float(v)) for v in (value or ())]
        if parsed != self._bins:
            self._bins = parsed
            self.binsChanged.emit()
            self.update()

    @Property(QColor, notify=colorChanged)
    def barColor(self) -> QColor:
        return self._bar_color

    @barColor.setter
    def barColor(self, value: QColor) -> None:
        c = QColor(value)
        if c.isValid() and c != self._bar_color:
            self._bar_color = c
            self.colorChanged.emit()
            self.update()

    def paint(self, painter: QPainter) -> None:
        w = self.width()
        h = self.height()
        if w <= 4 or h <= 4 or not self._bins:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        max_val = max(self._bins) or 1.0
        n = len(self._bins)
        pad_x = 2.0
        pad_y = 4.0
        gap = 3.0
        usable_w = max(1.0, w - 2 * pad_x)
        usable_h = max(1.0, h - 2 * pad_y)
        bar_w = max(2.0, (usable_w - gap * (n - 1)) / n)
        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(self._bar_color)
        fill.setAlpha(210)
        painter.setBrush(fill)
        for i, v in enumerate(self._bins):
            bh = max(2.0, (v / max_val) * usable_h) if v > 0 else 0.0
            if bh <= 0:
                continue
            bx = pad_x + i * (bar_w + gap)
            by = h - pad_y - bh
            painter.drawRoundedRect(QRectF(bx, by, bar_w, bh), 2.5, 2.5)


class ScatterItem(QQuickPaintedItem):
    """Lightweight scatter plot painted item (e.g. saccade main sequence)."""

    pointsChanged = Signal()
    colorChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._points: list[tuple[float, float]] = []
        self._dot_color = QColor(_LIGHT["data-saccade"])

    @Property("QVariantList", notify=pointsChanged)
    def points(self) -> list[list[float]]:
        return [[x, y] for x, y in self._points]

    @points.setter
    def points(self, value: list[Any]) -> None:
        parsed: list[tuple[float, float]] = []
        for item in value or ():
            try:
                parsed.append((float(item[0]), float(item[1])))
            except (IndexError, TypeError, ValueError):
                continue
        if parsed != self._points:
            self._points = parsed
            self.pointsChanged.emit()
            self.update()

    @Property(QColor, notify=colorChanged)
    def dotColor(self) -> QColor:
        return self._dot_color

    @dotColor.setter
    def dotColor(self, value: QColor) -> None:
        c = QColor(value)
        if c.isValid() and c != self._dot_color:
            self._dot_color = c
            self.colorChanged.emit()
            self.update()

    def paint(self, painter: QPainter) -> None:
        w = self.width()
        h = self.height()
        if w <= 6 or h <= 6 or not self._points:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        xs = [p[0] for p in self._points]
        ys = [p[1] for p in self._points]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = max(1e-9, max_x - min_x)
        span_y = max(1e-9, max_y - min_y)
        pad = 6.0
        uw = max(1.0, w - 2 * pad)
        uh = max(1.0, h - 2 * pad)

        # Subtle baseline
        painter.setPen(QPen(QColor(_LIGHT["border-default"]), 1))
        painter.drawLine(QPointF(pad, h - pad), QPointF(w - pad, h - pad))

        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(self._dot_color)
        fill.setAlpha(200)
        painter.setBrush(fill)
        for x, y in self._points[:500]:
            px = pad + ((x - min_x) / span_x) * uw
            py = h - pad - ((y - min_y) / span_y) * uh
            painter.drawEllipse(QPointF(px, py), 2.4, 2.4)


def _axis_ticks(maximum: float, target: int = 4) -> list[float]:
    """Return round ticks from zero through ``maximum``."""
    if not math.isfinite(maximum) or maximum <= 0:
        return [0.0, 1.0]
    rough = maximum / max(1, target)
    magnitude = 10.0 ** math.floor(math.log10(rough))
    step = next(
        (item * magnitude for item in (1.0, 2.0, 2.5, 5.0, 10.0) if item * magnitude >= rough * 0.999),
        10.0 * magnitude,
    )
    count = int(math.floor(maximum / step + 1e-9))
    return [index * step for index in range(count + 1)]


def _tick_text(value: float) -> str:
    magnitude = abs(value)
    if magnitude >= 1_000_000:
        return f"{value / 1_000_000:g}M"
    if magnitude >= 10_000:
        return f"{value / 1_000:g}k"
    if magnitude >= 100 or float(value).is_integer():
        return f"{value:.0f}"
    return f"{value:g}"


def _decade_ticks(minimum: float, maximum: float) -> list[float]:
    """Return powers of ten inside a positive log-axis range."""
    first = math.ceil(math.log10(minimum) - 1e-9)
    last = math.floor(math.log10(maximum) + 1e-9)
    ticks = [10.0**power for power in range(first, last + 1)]
    return ticks or [minimum, maximum]


class _AxisChartItem(QQuickPaintedItem):
    """Shared zero-based axes, grid, captions and empty state."""

    chartChanged = Signal()
    styleChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        from hmet_analyzer.app.i18n.runtime import language_notifier

        # Bound method: PySide disconnects it when the item is destroyed.
        language_notifier().changed.connect(self._on_language_changed)
        self._chart: dict[str, Any] = {}
        self._text_color = QColor(_LIGHT["text-muted"])
        self._grid_color = QColor(_LIGHT["border-default"])
        self._series_color = QColor(_LIGHT["data-fixation"])
        self._accent_color = QColor(_LIGHT["primary"])
        self._font_family = ""
        self._empty_text = ""

    def _on_language_changed(self, _language: object = None) -> None:
        self.update()  # axis captions are painted text

    def _get_chart(self) -> dict[str, Any]:
        return self._chart

    def _set_chart(self, value: Any) -> None:
        chart = dict(value or {})
        if chart != self._chart:
            self._chart = chart
            self.chartChanged.emit()
            self.update()

    chart = Property("QVariantMap", _get_chart, _set_chart, notify=chartChanged)

    def _style_setter(self, attr: str, value: Any) -> None:
        if getattr(self, attr) != value:
            setattr(self, attr, value)
            self.styleChanged.emit()
            self.update()

    textColor = Property(QColor, lambda self: self._text_color,
                         lambda self, v: self._style_setter("_text_color", QColor(v)), notify=styleChanged)
    gridColor = Property(QColor, lambda self: self._grid_color,
                         lambda self, v: self._style_setter("_grid_color", QColor(v)), notify=styleChanged)
    seriesColor = Property(QColor, lambda self: self._series_color,
                           lambda self, v: self._style_setter("_series_color", QColor(v)), notify=styleChanged)
    accentColor = Property(QColor, lambda self: self._accent_color,
                           lambda self, v: self._style_setter("_accent_color", QColor(v)), notify=styleChanged)
    fontFamily = Property(str, lambda self: self._font_family,
                          lambda self, v: self._style_setter("_font_family", str(v or "")), notify=styleChanged)
    emptyText = Property(str, lambda self: self._empty_text,
                         lambda self, v: self._style_setter("_empty_text", str(v or "")), notify=styleChanged)

    def _draw_axes(
        self,
        painter: QPainter,
        x_max: float,
        y_max: float,
        x_label: str,
        y_label: str,
        *,
        x_min: float | None = None,
        y_min: float | None = None,
    ) -> QRectF:
        """Draw linear axes, or log axes when both minimum bounds are given."""
        log_axes = x_min is not None and y_min is not None
        font = make_ui_font(pixel_size=10, family=self._font_family or None)
        # Dense characters such as 峰 run together when a title is smaller than this.
        title_font = make_ui_font(pixel_size=12, family=self._font_family or None)
        title_metrics = QFontMetricsF(title_font)
        title_line = title_metrics.height()
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        x_ticks = _decade_ticks(x_min, x_max) if log_axes else _axis_ticks(x_max)
        y_ticks = _decade_ticks(y_min, y_max) if log_axes else _axis_ticks(y_max, 3)
        y_texts = [_tick_text(value) for value in y_ticks]
        tick_width = max(metrics.horizontalAdvance(text) for text in y_texts)
        line = metrics.height()
        left = title_line + tick_width + 8.0
        right = self.width() - 8.0
        top = 6.0
        bottom = self.height() - (line + title_line + 5.0)
        plot = QRectF(left, top, max(1.0, right - left), max(1.0, bottom - top))

        def x_at(value: float) -> float:
            fraction = (
                math.log(value / x_min) / math.log(x_max / x_min) if log_axes else value / x_max
            )
            return plot.left() + fraction * plot.width()

        def y_at(value: float) -> float:
            fraction = (
                math.log(value / y_min) / math.log(y_max / y_min) if log_axes else value / y_max
            )
            return plot.bottom() - fraction * plot.height()

        painter.setPen(QPen(self._grid_color, 1))
        if log_axes:
            painter.drawLine(plot.bottomLeft(), plot.bottomRight())
        for value, text in zip(y_ticks, y_texts):
            y = y_at(value)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
        painter.drawLine(plot.topLeft(), plot.bottomLeft())

        painter.setPen(self._text_color)
        for value, text in zip(y_ticks, y_texts):
            y = y_at(value)
            painter.drawText(
                QRectF(title_line, y - line / 2, tick_width + 3.0, line),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
        previous_right = -math.inf
        for value in x_ticks:
            x = x_at(value)
            text = _tick_text(value)
            width = metrics.horizontalAdvance(text)
            text_left = min(self.width() - width, max(0.0, x - width / 2))
            if text_left < previous_right + 6.0:
                continue
            painter.drawText(QRectF(text_left, plot.bottom() + 2.0, width + 1.0, line), text)
            previous_right = text_left + width
        painter.setFont(title_font)
        painter.drawText(
            QRectF(plot.left(), plot.bottom() + line + 3.0, plot.width(), title_line),
            Qt.AlignmentFlag.AlignHCenter,
            x_label,
        )
        painter.save()
        # Whole pixels keep the rotated strokes sharp.
        painter.translate(round(title_line / 2), round(plot.center().y()))
        painter.rotate(-90)
        painter.drawText(
            QRectF(-plot.height() / 2 - 8.0, -title_line / 2, plot.height() + 16.0, title_line),
            Qt.AlignmentFlag.AlignCenter,
            title_metrics.elidedText(
                y_label, Qt.TextElideMode.ElideRight, plot.height() + 16.0
            ),
        )
        painter.restore()
        painter.setFont(font)
        return plot

    def _draw_empty(self, painter: QPainter, plot: QRectF) -> None:
        painter.setPen(self._text_color)
        painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, self._empty_text)


class DurationHistogramItem(_AxisChartItem):
    """Fixation-duration histogram with mean and median markers."""

    def paint(self, painter: QPainter) -> None:
        if self.width() <= 40 or self.height() <= 40:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        edges = [float(value) for value in self._chart.get("edges", ())]
        counts = [float(value) for value in self._chart.get("counts", ())]
        has_data = len(edges) == len(counts) + 1 and any(count > 0 for count in counts)
        x_max = edges[-1] if has_data else 500.0
        y_max = max(counts) if has_data else 1.0
        y_ticks = _axis_ticks(y_max, 3)
        y_axis_max = y_ticks[-1] if y_ticks[-1] >= y_max else y_ticks[-1] + (y_ticks[1] - y_ticks[0])
        plot = self._draw_axes(
            painter, x_max, y_axis_max, self.tr("Duration (ms)"), self.tr("Count")
        )
        if not has_data:
            self._draw_empty(painter, plot)
            return
        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(self._series_color)
        fill.setAlpha(205)
        painter.setBrush(fill)
        scale_x = plot.width() / x_max
        for index, count in enumerate(counts):
            if count <= 0:
                continue
            height = max(1.0, count / y_axis_max * plot.height())
            x0 = plot.left() + edges[index] * scale_x
            x1 = plot.left() + edges[index + 1] * scale_x
            painter.drawRect(QRectF(x0 + 0.5, plot.bottom() - height, max(1.0, x1 - x0 - 1.0), height))
        for key, style in (("mean", Qt.PenStyle.DashLine), ("median", Qt.PenStyle.DotLine)):
            value = float(self._chart.get(key, 0.0))
            x = max(plot.left(), min(plot.right(), plot.left() + value * scale_x))
            pen = QPen(self._accent_color, 1.4)
            pen.setStyle(style)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))


class MainSequenceItem(_AxisChartItem):
    """Log-log saccade amplitude/peak-velocity scatter with its fitted curve."""

    def paint(self, painter: QPainter) -> None:
        if self.width() <= 40 or self.height() <= 40:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        x_min = max(1e-12, float(self._chart.get("xMin", 0.1)))
        y_min = max(1e-12, float(self._chart.get("yMin", 1.0)))
        x_max = max(x_min * 1.01, float(self._chart.get("xMax", 100.0)))
        y_max = max(y_min * 1.01, float(self._chart.get("yMax", 1000.0)))
        points = self._chart.get("points", ()) or ()
        plot = self._draw_axes(
            painter,
            x_max,
            y_max,
            str(self._chart.get("xLabel", self.tr("Amplitude"))),
            str(self._chart.get("yLabel", self.tr("Peak velocity"))),
            x_min=x_min,
            y_min=y_min,
        )
        if not points:
            self._draw_empty(painter, plot)
            return

        def to_plot(x: float, y: float) -> QPointF:
            return QPointF(
                plot.left() + math.log(float(x) / x_min) / math.log(x_max / x_min) * plot.width(),
                plot.bottom() - math.log(float(y) / y_min) / math.log(y_max / y_min) * plot.height(),
            )

        painter.save()
        painter.setClipRect(plot)
        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(self._series_color)
        fill.setAlpha(70)
        painter.setBrush(fill)
        for point in points:
            painter.drawEllipse(to_plot(point[0], point[1]), 1.8, 1.8)
        curve = self._chart.get("curve", ()) or ()
        if len(curve) >= 2:
            path = QPainterPath(to_plot(curve[0][0], curve[0][1]))
            for point in curve[1:]:
                path.lineTo(to_plot(point[0], point[1]))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(self._accent_color, 1.8))
            painter.drawPath(path)
        painter.restore()


class BarItem(QQuickPaintedItem):
    """Lightweight bar chart painted item for Statistics/Export distributions."""

    valuesChanged = Signal()
    colorChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._values: list[float] = []
        self._bar_color = QColor("#60A5FA")

    @Property("QVariantList", notify=valuesChanged)
    def values(self) -> list[float]:
        return self._values

    @values.setter
    def values(self, value: list[Any]) -> None:
        parsed = [max(0.0, float(v)) for v in (value or ())]
        if parsed != self._values:
            self._values = parsed
            self.valuesChanged.emit()
            self.update()

    @Property(QColor, notify=colorChanged)
    def barColor(self) -> QColor:
        return self._bar_color

    @barColor.setter
    def barColor(self, value: QColor) -> None:
        c = QColor(value)
        if c.isValid() and c != self._bar_color:
            self._bar_color = c
            self.colorChanged.emit()
            self.update()

    def paint(self, painter: QPainter) -> None:
        w = self.width()
        h = self.height()
        if w <= 4 or h <= 4 or not self._values:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        max_val = max(self._values) or 1.0
        n = len(self._values)
        pad_x = 4.0
        pad_y = 6.0
        gap = 6.0
        usable_w = max(1.0, w - 2 * pad_x)
        usable_h = max(1.0, h - 2 * pad_y)
        bar_w = max(4.0, (usable_w - gap * (n - 1)) / n)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._bar_color)
        for i, v in enumerate(self._values):
            bh = max(2.0, (v / max_val) * usable_h) if v > 0 else 0.0
            if bh <= 0:
                continue
            bx = pad_x + i * (bar_w + gap)
            by = h - pad_y - bh
            painter.drawRoundedRect(QRectF(bx, by, bar_w, bh), 4.0, 4.0)
