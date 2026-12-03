"""TimelineLanes: painted lane tracks and event blocks for the QML Timeline.

Data arrives as seconds. The item maps ``viewStart..viewEnd`` onto the track
area (right of the ``nameWidth`` name column). Lanes and blocks are data, so
nothing here is animated; every property change simply repaints.
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import Property, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtQuick import QQuickPaintedItem

from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.theme.palette import MANUAL
from hmet_analyzer.app.theme.fonts import make_ui_font

_DEFAULT_TRACK = "#F1F3F6"  # Theme.bgSubtle (light)
_DEFAULT_TEXT = "#475569"  # Theme.textSecondary (light)
_TRACK_RADIUS = 4.0
_BLOCK_RADIUS = 3.0
_BLOCK_INSET = 2.0
_BLOCK_OPACITY = 0.88
_BLOCK_MIN_WIDTH = 2.0
_MANUAL_MIN_WIDTH = 6.0
_DEFAULT_MANUAL_ACCENT = MANUAL
_SELECTED_OUTLINE = COLORS["light"]["primary"]
_NAME_DOT = 8.0
_NAME_GAP = 14.0
_FONT_PX = 12
_BLOCK_LABEL_PX = 10
_BLOCK_LABEL_MIN_W = 22.0


_COLOR_CACHE: dict[tuple[str, str], QColor] = {}


def _color(value, fallback: str) -> QColor:
    # Thousands of blocks share a handful of colours: parse each string once.
    if isinstance(value, str):
        key = (value, fallback)
        cached = _COLOR_CACHE.get(key)
        if cached is None:
            color = QColor(value)
            cached = color if color.isValid() else QColor(fallback)
            if len(_COLOR_CACHE) < 4096:
                _COLOR_CACHE[key] = cached
        return cached
    if isinstance(value, QColor) and value.isValid():
        return value
    return QColor(fallback)


def _unwrap(value):
    to_variant = getattr(value, "toVariant", None)
    return to_variant() if callable(to_variant) else value


def _normalise_lanes(value) -> list[dict]:
    """Convert the QML lane list into plain Python records."""
    lanes: list[dict] = []
    for raw_item in _unwrap(value) or []:
        raw = _unwrap(raw_item)
        if not isinstance(raw, Mapping):
            continue
        lane_color = _color(raw.get("color"), "#64748B")
        blocks: list[dict] = []
        for raw_block in _unwrap(raw.get("blocks")) or []:
            block = _unwrap(raw_block)
            if isinstance(block, Mapping):
                try:
                    start = float(block.get("start"))
                    end = float(block.get("end"))
                except (TypeError, ValueError):
                    continue
                if end < start:
                    start, end = end, start
                color_raw = block.get("color")
                b_color = _color(color_raw, lane_color.name()) if color_raw else lane_color
                accent_raw = block.get("accent")
                accent = _color(accent_raw if accent_raw else _DEFAULT_MANUAL_ACCENT, _DEFAULT_MANUAL_ACCENT)
                blocks.append(
                    {
                        "start": start,
                        "end": end,
                        "color": b_color,
                        "label": str(block.get("label") or ""),
                        "manual": bool(block.get("manual", False)),
                        "accent": accent,
                        "selected": bool(block.get("selected", False)),
                    }
                )
            else:
                try:
                    start, end = float(block[0]), float(block[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if end < start:
                    start, end = end, start
                blocks.append(
                    {
                        "start": start,
                        "end": end,
                        "color": lane_color,
                        "label": "",
                        "manual": False,
                        "accent": _color(_DEFAULT_MANUAL_ACCENT, _DEFAULT_MANUAL_ACCENT),
                        "selected": False,
                    }
                )
        lanes.append(
            {
                "name": str(raw.get("name", "")),
                "color": lane_color,
                "blocks": blocks,
            }
        )
    return lanes


class TimelineLanes(QQuickPaintedItem):
    """Lane tracks with event blocks, painted with QPainter."""

    lanesChanged = Signal()
    durationChanged = Signal()
    viewStartChanged = Signal()
    viewEndChanged = Signal()
    laneHeightChanged = Signal()
    laneGapChanged = Signal()
    nameWidthChanged = Signal()
    trackColorChanged = Signal()
    textColorChanged = Signal()
    fontFamilyChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lanes: list[dict] = []
        # laneSet (viewmodels/timeline_model.LaneSet): raw lanes read in Python and
        # normalised only when painted, so hidden pages pay nothing for a rebuild.
        self._lane_set: QObject | None = None
        self._lanes_dirty = False
        self._duration = 0.0
        self._view_start = 0.0
        self._view_end = 0.0
        self._lane_height = 18
        self._lane_gap = 6
        self._name_width = 72
        self._track_color = QColor(_DEFAULT_TRACK)
        self._text_color = QColor(_DEFAULT_TEXT)
        self._font_family = ""
        self.setAntialiasing(True)
        try:
            self.setRenderTarget(QQuickPaintedItem.RenderTarget.FramebufferObject)
        except (AttributeError, TypeError, RuntimeError):
            pass  # keep the default render target
        self._update_implicit_height()

    # -- helpers ---------------------------------------------------------
    def _lane_count(self) -> int:
        if self._lanes_dirty and self._lane_set is not None:
            return len(self._lane_set.lanes())
        return len(self._lanes)

    def _ensure_lanes(self) -> None:
        if self._lanes_dirty:
            self._lanes_dirty = False
            source = self._lane_set
            self._lanes = _normalise_lanes(source.lanes()) if source is not None else []

    def _update_implicit_height(self) -> None:
        count = self._lane_count()
        height = count * (self._lane_height + self._lane_gap) - self._lane_gap if count else 0
        self.setImplicitHeight(max(0, height))

    def _changed(self, signal: Signal) -> None:
        signal.emit()
        self.update()

    # -- lanes -----------------------------------------------------------
    def _get_lanes(self):
        self._ensure_lanes()
        return self._lanes

    def _set_lanes(self, value) -> None:
        if self._lane_set is not None:
            return  # a laneSet, when given, is the only source
        self._lanes_dirty = False
        self._lanes = _normalise_lanes(value)
        self._update_implicit_height()
        self._changed(self.lanesChanged)

    lanes = Property(list, _get_lanes, _set_lanes, notify=lanesChanged)

    laneSetChanged = Signal()

    def _get_lane_set(self):
        return self._lane_set

    def _set_lane_set(self, value) -> None:
        if value is self._lane_set:
            return
        if self._lane_set is not None:
            try:
                self._lane_set.changed.disconnect(self._on_lane_set_changed)
            except (RuntimeError, TypeError):
                pass
        self._lane_set = value if hasattr(value, "lanes") else None
        if self._lane_set is not None:
            self._lane_set.changed.connect(self._on_lane_set_changed)
        self.laneSetChanged.emit()
        self._on_lane_set_changed()

    def _on_lane_set_changed(self) -> None:
        self._lanes_dirty = True
        self._update_implicit_height()
        self._changed(self.lanesChanged)

    laneSet = Property(QObject, _get_lane_set, _set_lane_set, notify=laneSetChanged)

    # -- time range ------------------------------------------------------
    def _get_duration(self) -> float:
        return self._duration

    def _set_duration(self, value: float) -> None:
        self._duration = float(value)
        self._changed(self.durationChanged)

    duration = Property(float, _get_duration, _set_duration, notify=durationChanged)

    def _get_view_start(self) -> float:
        return self._view_start

    def _set_view_start(self, value: float) -> None:
        self._view_start = float(value)
        self._changed(self.viewStartChanged)

    viewStart = Property(float, _get_view_start, _set_view_start, notify=viewStartChanged)

    def _get_view_end(self) -> float:
        return self._view_end

    def _set_view_end(self, value: float) -> None:
        self._view_end = float(value)
        self._changed(self.viewEndChanged)

    viewEnd = Property(float, _get_view_end, _set_view_end, notify=viewEndChanged)

    # -- geometry --------------------------------------------------------
    def _get_lane_height(self) -> int:
        return self._lane_height

    def _set_lane_height(self, value: int) -> None:
        self._lane_height = int(value)
        self._update_implicit_height()
        self._changed(self.laneHeightChanged)

    laneHeight = Property(int, _get_lane_height, _set_lane_height, notify=laneHeightChanged)

    def _get_lane_gap(self) -> int:
        return self._lane_gap

    def _set_lane_gap(self, value: int) -> None:
        self._lane_gap = int(value)
        self._update_implicit_height()
        self._changed(self.laneGapChanged)

    laneGap = Property(int, _get_lane_gap, _set_lane_gap, notify=laneGapChanged)

    def _get_name_width(self) -> int:
        return self._name_width

    def _set_name_width(self, value: int) -> None:
        self._name_width = int(value)
        self._changed(self.nameWidthChanged)

    nameWidth = Property(int, _get_name_width, _set_name_width, notify=nameWidthChanged)

    # -- colours and font ------------------------------------------------
    def _get_track_color(self) -> QColor:
        return self._track_color

    def _set_track_color(self, value) -> None:
        self._track_color = _color(value, _DEFAULT_TRACK)
        self._changed(self.trackColorChanged)

    trackColor = Property(QColor, _get_track_color, _set_track_color, notify=trackColorChanged)

    def _get_text_color(self) -> QColor:
        return self._text_color

    def _set_text_color(self, value) -> None:
        self._text_color = _color(value, _DEFAULT_TEXT)
        self._changed(self.textColorChanged)

    textColor = Property(QColor, _get_text_color, _set_text_color, notify=textColorChanged)

    def _get_font_family(self) -> str:
        return self._font_family

    def _set_font_family(self, value: str) -> None:
        self._font_family = str(value or "")
        self._changed(self.fontFamilyChanged)

    fontFamily = Property(str, _get_font_family, _set_font_family, notify=fontFamilyChanged)

    # -- painting --------------------------------------------------------
    def paint(self, painter: QPainter) -> None:
        self._ensure_lanes()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        font = make_ui_font(
            pixel_size=_FONT_PX,
            weight=QFont.Weight.Medium,
            family=self._font_family or None,
        )
        painter.setFont(font)
        metrics = QFontMetrics(font)

        lane_h = float(self._lane_height)
        step = float(self._lane_height + self._lane_gap)
        track_x = float(self._name_width)
        track_w = max(0.0, float(self.width()) - track_x)
        track_end = track_x + track_w
        span = self._view_end - self._view_start

        for index, lane in enumerate(self._lanes):
            y = index * step
            if y > float(self.height()):
                break

            # Track
            painter.setOpacity(1.0)
            painter.setBrush(self._track_color)
            painter.drawRoundedRect(QRectF(track_x, y, track_w, lane_h), _TRACK_RADIUS, _TRACK_RADIUS)

            # Name column: colour dot + elided caption
            painter.setBrush(lane["color"])
            painter.drawEllipse(QRectF(0.0, y + (lane_h - _NAME_DOT) / 2, _NAME_DOT, _NAME_DOT))
            painter.setPen(self._text_color)
            name_rect = QRectF(_NAME_GAP, y, max(0.0, track_x - _NAME_GAP - 6.0), lane_h)
            elided = metrics.elidedText(lane["name"], Qt.TextElideMode.ElideRight, int(name_rect.width()))
            painter.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
            painter.setPen(Qt.PenStyle.NoPen)

            # Event blocks (inset, radius 3, rich per-block review styling)
            if span <= 0 or track_w <= 0:
                continue
            top = y + _BLOCK_INSET
            height = max(4.0, lane_h - 2 * _BLOCK_INSET)
            label_font = make_ui_font(
                pixel_size=_BLOCK_LABEL_PX,
                weight=QFont.Weight.DemiBold,
                family=self._font_family or None,
            )
            label_metrics = QFontMetrics(label_font)

            for block in lane["blocks"]:
                start = block["start"]
                end = block["end"]
                if end < self._view_start or start > self._view_end:
                    continue  # entirely outside the visible range
                x0 = track_x + (start - self._view_start) / span * track_w
                x1 = track_x + (end - self._view_start) / span * track_w
                x0 = min(max(x0, track_x), track_end)
                x1 = min(max(x1, track_x), track_end)
                manual = block["manual"]
                min_w = _MANUAL_MIN_WIDTH if manual else _BLOCK_MIN_WIDTH
                if x1 - x0 < min_w:
                    x1 = min(track_end, x0 + min_w)
                block_w = x1 - x0
                if block_w <= 0.0:
                    continue
                slot = QRectF(x0, top, block_w, height)
                b_color = block["color"]

                painter.setOpacity(_BLOCK_OPACITY)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(b_color)
                painter.drawRoundedRect(slot, _BLOCK_RADIUS, _BLOCK_RADIUS)

                painter.setOpacity(1.0)
                if manual:
                    accent = block["accent"]
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(accent, 1.5))
                    painter.drawRoundedRect(slot.adjusted(0.75, 0.75, -0.75, -0.75), _BLOCK_RADIUS, _BLOCK_RADIUS)
                    tri = max(3.0, min(7.0, block_w * 0.45, height * 0.55))
                    corner = QPointF(slot.right() - 1.0, slot.bottom() - 1.0)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(accent)
                    painter.drawPolygon(
                        QPolygonF(
                            [
                                corner,
                                QPointF(corner.x() - tri, corner.y()),
                                QPointF(corner.x(), corner.y() - tri),
                            ]
                        )
                    )

                if block["selected"]:
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(QColor(_SELECTED_OUTLINE), 1.5))
                    painter.drawRoundedRect(slot.adjusted(0.5, 0.5, -0.5, -0.5), _BLOCK_RADIUS, _BLOCK_RADIUS)

                label = block["label"]
                if label and block_w >= _BLOCK_LABEL_MIN_W:
                    text_color = QColor("#1E293B") if b_color.lightnessF() >= 0.55 else QColor("#FFFFFF")
                    text_rect = slot.adjusted(3.0, 0.0, -3.0, 0.0)
                    elided_label = label_metrics.elidedText(
                        label, Qt.TextElideMode.ElideRight, int(text_rect.width())
                    )
                    painter.setFont(label_font)
                    painter.setPen(text_color)
                    painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, elided_label)
            painter.setFont(font)
            painter.setOpacity(1.0)
