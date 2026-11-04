"""Read-only EVT timeline preview widget.

Displays event spans from :class:`EventTimelineWindow` in horizontal lanes
grouped by event type. This widget never reads parquet/CSV directly; it only
paints data already resolved by the V01 service and delivered through DTOs.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from hmet_analyzer.app.widgets.standalone_timeline_pixmap_cache import StaticTimelinePixmap
from hmet_analyzer.application.dto.analysis import EventTimelineWindow

_EVENT_COLORS = {
    "fixation": QColor("#1E88E5"),
    "saccade": QColor("#E53935"),
    "blink": QColor("#FB8C00"),
    "other": QColor("#757575"),
}


class EventTimelinePreview(QWidget):
    """Render event spans for the currently selected run window."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._window: EventTimelineWindow | None = None
        self._set_minimum_height()
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        self.title_lbl = QLabel("Timeline preview")
        self.title_lbl.setObjectName("timelinePreviewTitle")
        root.addWidget(self.title_lbl)
        self.canvas = _TimelineCanvas()
        root.addWidget(self.canvas, 1)
        legend_row = QHBoxLayout()
        legend_row.setSpacing(10)
        legend_row.addStretch()
        for label, color in _EVENT_COLORS.items():
            chip = QFrame()
            chip.setFixedSize(10, 10)
            chip.setStyleSheet(f"background-color: {color.name()}; border-radius: 5px;")
            legend_row.addWidget(chip)
            legend_row.addWidget(QLabel(label))
        root.addLayout(legend_row)

    def _set_minimum_height(self) -> None:
        self.setMinimumHeight(160)

    def set_window(self, window: EventTimelineWindow | None) -> None:
        self._window = window
        self.canvas.set_window(window)
        if window is not None:
            self.title_lbl.setText(
                f"Timeline preview [{window.start_us:,}–{window.end_us:,} us] "
                f"· {len(window.events)} events · {len(window.sample_points)} samples"
            )
        else:
            self.title_lbl.setText("Timeline preview")


class _TimelineCanvas(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._static_layer = StaticTimelinePixmap()
        self._window: EventTimelineWindow | None = None
        self.setMinimumHeight(100)

    def set_window(self, window: EventTimelineWindow | None) -> None:
        self._window = window
        self._static_layer.invalidate()
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._static_layer.draw(self, painter, self._paint_timeline)

    def _paint_timeline(self, painter: QPainter) -> None:
        w = self.width()
        if self._window is None or not self._window.events or w <= 10:
            painter.setPen(QPen(QColor("#94A3B8")))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No event data")
            return

        window = self._window
        span = max(1, window.end_us - window.start_us)
        lanes: dict[str, int] = {}
        lane_index = 0
        lane_gap = 18
        top = 14

        for event in window.events:
            etype = event.event_type if event.event_type in _EVENT_COLORS else "other"
            if etype not in lanes:
                lanes[etype] = lane_index
                lane_index += 1
            y = top + lanes[etype] * lane_gap
            x1 = (event.start_us - window.start_us) / span * w
            x2 = (event.end_us - window.start_us) / span * w
            painter.setBrush(_EVENT_COLORS[etype])
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(
                int(x1), int(y), max(2, int(x2 - x1)), 10, 3, 3
            )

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
