"""Editor-style multi-track timeline for AOI Mapping Check & Repair."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from hmet_analyzer.app.widgets.standalone_timeline_pixmap_cache import StaticTimelinePixmap

# Shared mapping-confidence palette.  Review's confidence lane and the Check &
# Repair confidence intervals must use the same colors so a level always means
# the same thing in both surfaces.
CONFIDENCE_LEVEL_COLORS = {
    "high": "#B8E0C2",
    "medium": "#F5D48A",
    "low": "#F0A38C",
    "missing": "#C9D2DE",
}


def confidence_level_color(level: object) -> QColor:
    """Return the shared color for a V3 confidence category.

    ``missing`` covers "no confidence data" and unknown values.  Callers must
    never infer a category from a numeric match score: V3's category combines
    match score, support frames, margin and geometry evidence.
    """
    key = str(level or "").strip().lower()
    return QColor(CONFIDENCE_LEVEL_COLORS.get(key, CONFIDENCE_LEVEL_COLORS["missing"]))


# Human-review marker for the confidence lane: a fixation whose effective
# result came from manual review (reassigned, added or cleared AOI label) keeps
# its confidence fill and gets this outline plus a bottom-right corner badge.
# A cleared label (MANUAL_UNASSIGNED) has no confidence to show, so its slot
# uses the neutral ``cleared`` fill.
MANUAL_REVIEW_COLORS = {
    "accent": "#7C3AED",
    "cleared": "#E2E8F0",
}


def manual_review_color(role: str) -> QColor:
    """Return the shared human-review marker color (``accent`` or ``cleared``)."""
    return QColor(MANUAL_REVIEW_COLORS.get(str(role or "").strip().lower(), MANUAL_REVIEW_COLORS["accent"]))


class AoiMappingTimeline(QWidget):
    """Render review tracks and maintain a frame-snapped inclusive repair range."""

    seek_requested = Signal(int)
    range_changed = Signal(int, int)
    anchor_changed = Signal(int)
    confidence_interval_selected = Signal(object)
    issue_selected = Signal(object)
    event_selected = Signal(object)

    def __init__(self, total_frames: int = 0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._static_layer = StaticTimelinePixmap()
        self.setObjectName("aoiMappingTimeline")
        self.setAccessibleName("AOI Mapping Check and Repair timeline")
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._total_frames = max(0, int(total_frames))
        self._playhead = 0
        self._range_start = 0
        self._range_end = max(0, self._total_frames - 1)
        self._anchor_frame = 0
        self._tracks: tuple[tuple[str, str], ...] = ()
        self._confidence_intervals: tuple[object, ...] = ()
        self._issues: tuple[object, ...] = ()
        self._events: tuple[object, ...] = ()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(800, 190)

    def set_total_frames(self, total_frames: int) -> None:
        self._total_frames = max(0, int(total_frames))
        upper = max(0, self._total_frames - 1)
        self._playhead = min(self._playhead, upper)
        self._range_start = min(self._range_start, upper)
        self._range_end = min(max(self._range_end, self._range_start), upper)
        self._static_layer.invalidate()
        self.update()

    def set_confidence_intervals(self, intervals: Iterable[object]) -> None:
        self._confidence_intervals = tuple(intervals)
        self._static_layer.invalidate()
        if self._confidence_intervals and self._total_frames <= 0:
            self.set_total_frames(
                max(int(getattr(item, "end_frame", 0)) for item in self._confidence_intervals) + 1
            )
        self.update()

    def set_issues(self, issues: Iterable[object]) -> None:
        self._issues = tuple(issues)
        self._static_layer.invalidate()
        self.update()

    def set_events(self, events: Iterable[object]) -> None:
        self._events = tuple(events)
        self._static_layer.invalidate()
        self.update()

    def set_playhead(self, frame_idx: int) -> None:
        value = self._clamp(frame_idx)
        if value == self._playhead:
            return
        self._playhead = value
        self.update()

    def set_selected_range(self, start_frame: int, end_frame: int) -> None:
        start = self._clamp(start_frame)
        end = self._clamp(end_frame)
        self._range_start, self._range_end = sorted((start, end))
        self._anchor_frame = min(max(self._anchor_frame, self._range_start), self._range_end)
        self.range_changed.emit(self._range_start, self._range_end)
        self.update()

    def set_range_start(self, frame_idx: int) -> None:
        value = self._clamp(frame_idx)
        if value > self._range_end:
            self._range_start, self._range_end = self._range_end, value
        else:
            self._range_start = value
        self._anchor_frame = min(max(self._anchor_frame, self._range_start), self._range_end)
        self.anchor_changed.emit(self._anchor_frame)
        self.range_changed.emit(self._range_start, self._range_end)
        self.update()

    def set_range_end(self, frame_idx: int) -> None:
        value = self._clamp(frame_idx)
        if value < self._range_start:
            self._range_start, self._range_end = value, self._range_start
        else:
            self._range_end = value
        self._anchor_frame = min(max(self._anchor_frame, self._range_start), self._range_end)
        self.anchor_changed.emit(self._anchor_frame)
        self.range_changed.emit(self._range_start, self._range_end)
        self.update()

    def selected_range(self) -> tuple[int, int]:
        return self._range_start, self._range_end

    @property
    def anchor_frame(self) -> int:
        return self._anchor_frame

    def set_anchor_frame(self, frame_idx: int) -> None:
        value = min(max(self._clamp(frame_idx), self._range_start), self._range_end)
        if value == self._anchor_frame:
            return
        self._anchor_frame = value
        self.anchor_changed.emit(value)
        self.update()

    @property
    def playhead(self) -> int:
        return self._playhead

    @property
    def total_frames(self) -> int:
        return self._total_frames

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_BracketLeft:
            self.set_range_start(self._playhead)
            event.accept()
            return
        if event.key() == Qt.Key.Key_BracketRight:
            self.set_range_end(self._playhead)
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._playhead = self._frame_at(event.position().x())
            self.seek_requested.emit(self._playhead)
            interval = next(
                (
                    item
                    for item in self._confidence_intervals
                    if int(getattr(item, "start_frame", -1)) <= self._playhead <= int(getattr(item, "end_frame", -1))
                ),
                None,
            )
            if interval is not None:
                self.confidence_interval_selected.emit(interval)
            issue = next(
                (
                    item
                    for item in self._issues
                    if int(getattr(item, "start_frame", -1)) <= self._playhead <= int(getattr(item, "end_frame", -1))
                ),
                None,
            )
            if issue is not None:
                self.issue_selected.emit(issue)
            event_item = next(
                (
                    item
                    for item in self._events
                    if getattr(item, "start_frame", None) is not None
                    and getattr(item, "end_frame", None) is not None
                    and int(getattr(item, "start_frame")) <= self._playhead <= int(getattr(item, "end_frame"))
                ),
                None,
            )
            if event_item is not None:
                self.event_selected.emit(event_item)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._static_layer.draw(self, painter, self._paint_static)
        self._paint_dynamic(painter)

    def _paint_static(self, painter: QPainter) -> None:
        painter.fillRect(self.rect(), QColor("#FFFFFF"))
        rect = self.rect().adjusted(16, 14, -16, -14)
        painter.setPen(QPen(QColor("#DDE5EF"), 1))
        painter.drawRoundedRect(QRectF(rect), 8, 8)

        label_width = 116
        ruler_y = rect.top() + 28
        track_left = rect.left() + label_width
        track_width = max(1, rect.width() - label_width - 12)
        painter.setPen(QColor("#53657D"))
        painter.drawText(rect.left() + 10, rect.top() + 20, "Timeline · frames")
        painter.setPen(QPen(QColor("#CBD4E1"), 1))
        painter.drawLine(track_left, ruler_y, track_left + track_width, ruler_y)

        for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
            x = track_left + track_width * fraction
            painter.drawLine(int(x), ruler_y - 4, int(x), ruler_y + 4)
            painter.drawText(int(x) - 14, ruler_y + 18, str(int(self._upper_bound() * fraction)))

        row_y = ruler_y + 34
        tracks = self._tracks or (("Repair selection", "SELECTION"),)
        if self._confidence_intervals or self._events:
            tracks = (("AOI confidence", "CONFIDENCE"), ("Events", "EVENTS"), ("Issues", "ISSUES"), ("Repair selection", "SELECTION"))
        for index, (name, state) in enumerate(tracks):
            y = row_y + index * 30
            painter.setPen(QColor("#243244"))
            painter.drawText(rect.left() + 10, y + 15, name)
            base_rect = QRectF(track_left, y, track_width, 18)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#F5F7FA"))
            painter.drawRoundedRect(base_rect, 5, 5)
            if state == "CONFIDENCE":
                for interval in self._confidence_intervals:
                    left = self._frame_x(int(getattr(interval, "start_frame", 0)), track_left, track_width)
                    right = self._frame_x(int(getattr(interval, "end_frame", 0)), track_left, track_width)
                    painter.fillRect(
                        QRectF(left, y + 1, max(3.0, right - left), 16),
                        self._confidence_color(str(getattr(interval, "level", "missing"))),
                    )
                continue
            if state == "ISSUES":
                for issue in self._issues:
                    left = self._frame_x(int(getattr(issue, "start_frame", 0)), track_left, track_width)
                    right = self._frame_x(int(getattr(issue, "end_frame", 0)), track_left, track_width)
                    painter.fillRect(
                        QRectF(left, y + 1, max(3.0, right - left), 16),
                        QColor("#F4B6A6"),
                    )
                continue
            if state == "EVENTS":
                for event in self._events:
                    start = getattr(event, "start_frame", None)
                    end = getattr(event, "end_frame", None)
                    if start is None or end is None:
                        continue
                    left = self._frame_x(int(start), track_left, track_width)
                    right = self._frame_x(int(end), track_left, track_width)
                    painter.fillRect(
                        QRectF(left, y + 1, max(3.0, right - left), 16),
                        QColor("#A9C7E8"),
                    )
                continue
            if state == "MISSING":
                painter.fillRect(base_rect, QBrush(QColor("#FCE9E7"), Qt.BrushStyle.Dense4Pattern))
            elif state == "CANDIDATE_PATCH":
                painter.fillRect(base_rect, QBrush(QColor("#F9E9BB"), Qt.BrushStyle.Dense4Pattern))
            else:
                painter.fillRect(base_rect, QColor("#DCEBFA"))
            if state == "ISSUE":
                painter.setBrush(QColor("#C2410C"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(int(track_left + track_width * 0.5) - 4, y + 5, 8, 8)

    def _paint_dynamic(self, painter: QPainter) -> None:
        rect = self.rect().adjusted(16, 14, -16, -14)
        label_width = 116
        ruler_y = rect.top() + 28
        track_left = rect.left() + label_width
        track_width = max(1, rect.width() - label_width - 12)
        painter.setPen(QColor("#53657D"))
        painter.drawText(rect.right() - 112, rect.top() + 20, self._range_text())

        row_y = ruler_y + 34
        tracks = self._tracks or (("Repair selection", "SELECTION"),)
        if self._confidence_intervals or self._events:
            tracks = (("AOI confidence", "CONFIDENCE"), ("Events", "EVENTS"), ("Issues", "ISSUES"), ("Repair selection", "SELECTION"))
        selection_y = row_y + len(tracks) * 30 + 4
        range_left = self._frame_x(self._range_start, track_left, track_width)
        range_right = self._frame_x(self._range_end, track_left, track_width)
        selection = QRectF(range_left, selection_y, max(3, range_right - range_left), 16)
        painter.fillRect(selection, QColor(23, 105, 224, 50))
        painter.setPen(QPen(QColor("#1769E0"), 2))
        painter.drawLine(int(range_left), selection_y - 4, int(range_left), selection_y + 20)
        painter.drawLine(int(range_right), selection_y - 4, int(range_right), selection_y + 20)

        anchor_x = self._frame_x(self._anchor_frame, track_left, track_width)
        painter.setPen(QPen(QColor("#1769E0"), 2))
        painter.drawLine(int(anchor_x), selection_y - 7, int(anchor_x), selection_y + 23)
        painter.setBrush(QColor("#1769E0"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(
            [
                QPointF(int(anchor_x) - 5, selection_y - 8),
                QPointF(int(anchor_x) + 5, selection_y - 8),
                QPointF(int(anchor_x), selection_y - 1),
            ]
        )

        playhead_x = self._frame_x(self._playhead, track_left, track_width)
        painter.setPen(QPen(QColor("#C2410C"), 2))
        painter.drawLine(int(playhead_x), ruler_y - 8, int(playhead_x), selection_y + 22)

    def resizeEvent(self, event) -> None:  # noqa: N802
        static_layer = getattr(self, "_static_layer", None)
        if static_layer is not None:
            static_layer.invalidate()
        super().resizeEvent(event)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if event.type() in {
            QEvent.Type.StyleChange,
            QEvent.Type.PaletteChange,
            QEvent.Type.ApplicationPaletteChange,
            QEvent.Type.FontChange,
        }:
            static_layer = getattr(self, "_static_layer", None)
            if static_layer is not None:
                static_layer.invalidate()
        super().changeEvent(event)

    @staticmethod
    def _confidence_color(level: str) -> QColor:
        return confidence_level_color(level)

    def _frame_at(self, x: float) -> int:
        left = self.rect().left() + 16 + 116
        width = max(1, self.rect().width() - 16 - 116 - 12)
        fraction = max(0.0, min(1.0, (x - left) / width))
        return round(self._upper_bound() * fraction)

    def _frame_x(self, frame_idx: int, left: float, width: float) -> float:
        return left + (self._clamp(frame_idx) / max(1, self._upper_bound())) * width

    def _clamp(self, frame_idx: int) -> int:
        return max(0, min(int(frame_idx), self._upper_bound()))

    def _upper_bound(self) -> int:
        return max(0, self._total_frames - 1)

    def _range_text(self) -> str:
        return f"Range {self._range_start}–{self._range_end}"
