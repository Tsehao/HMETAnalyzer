"""Small, data-driven diagnostic plots for the EVT result preview."""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QWidget

from hmet_analyzer.application.dto.analysis import EventQASummaryView


class EventStatisticsPreview(QWidget):
    """Render compact scatter diagnostics without adding a plotting dependency.

    The widget only receives structured values from the application layer.  An
    empty series is rendered as ``Unavailable`` so the UI never implies that a
    main-sequence measure was calculated when the backend does not provide the
    required calibrated amplitude and velocity columns.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._plots: dict[str, _ScatterPlot] = {}
        self.setObjectName("eventStatisticsPreview")
        self.setMinimumHeight(205)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)
        definitions = (
            ("fixation_duration", "Fixation duration", "Duration (ms)", "#1976D2"),
            ("saccade_duration", "Saccade duration", "Duration (ms)", "#E53935"),
            (
                "saccade_main_sequence",
                "Saccade main sequence",
                "Amplitude / peak velocity",
                "#7E57C2",
            ),
        )
        for index, (key, title, axis, color) in enumerate(definitions):
            plot = _ScatterPlot(title, axis, QColor(color))
            self._plots[key] = plot
            layout.addWidget(plot, 0, index)

    def set_summary(self, summary: EventQASummaryView) -> None:
        self._plots["fixation_duration"].set_values(summary.fixation_durations_ms)
        self._plots["saccade_duration"].set_values(summary.saccade_durations_ms)
        amplitudes = summary.saccade_amplitudes or summary.saccade_amplitudes_deg
        peak_velocities = (
            summary.saccade_peak_velocities
            or summary.saccade_peak_velocities_deg_s
        )
        amplitude_unit = summary.saccade_amplitude_unit or (
            "deg" if summary.saccade_amplitudes_deg else "unit"
        )
        peak_velocity_unit = summary.saccade_peak_velocity_unit or (
            "deg/s" if summary.saccade_peak_velocities_deg_s else "unit/s"
        )
        self._plots["saccade_main_sequence"].axis_label = (
            f"Amplitude ({amplitude_unit}) / peak velocity ({peak_velocity_unit})"
        )
        self._plots["saccade_main_sequence"].set_points(
            zip(amplitudes, peak_velocities)
        )

    def has_series(self, key: str) -> bool:
        return key in self._plots and self._plots[key].has_data

    def is_unavailable(self, key: str) -> bool:
        return key in self._plots and not self._plots[key].has_data


class _ScatterPlot(QWidget):
    def __init__(self, title: str, axis_label: str, color: QColor) -> None:
        super().__init__()
        self.title = title
        self.axis_label = axis_label
        self.color = color
        self.points: list[tuple[float, float]] = []
        self.fit_coefficients: tuple[float, float] | None = None  # (a, b) for y = a * x^b
        self.fit_enabled = False
        self.has_data = False
        self.setObjectName("eventStatPlot")
        self.setMinimumSize(190, 145)
        self.setAccessibleName(title)

    def set_values(self, values: Iterable[float]) -> None:
        self.points = [(float(i + 1), float(value)) for i, value in enumerate(values)]
        self.has_data = bool(self.points)
        self.fit_enabled = False
        self.fit_coefficients = None
        self.update()

    def set_points(self, points: Iterable[tuple[float, float]]) -> None:
        self.points = [(float(x), float(y)) for x, y in points]
        self.has_data = bool(self.points)
        self.fit_enabled = True
        self._fit_power_law()
        self.update()

    def _fit_power_law(self) -> None:
        """Fit y = a * x^b on a log-log line when enough positive pairs exist."""
        self.fit_coefficients = None
        pairs = [(x, y) for x, y in self.points if x > 0.0 and y > 0.0]
        if len(pairs) < 3:
            return
        xs = np.asarray([p[0] for p in pairs], dtype=float)
        ys = np.asarray([p[1] for p in pairs], dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            log_x, log_y = np.log(xs), np.log(ys)
            mask = np.isfinite(log_x) & np.isfinite(log_y)
            if int(mask.sum()) < 3:
                return
            slope, intercept = np.polyfit(log_x[mask], log_y[mask], 1)
        if not np.isfinite(slope) or not np.isfinite(intercept):
            return
        self.fit_coefficients = (float(np.exp(intercept)), float(slope))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#172B4D")))
        painter.drawText(8, 18, self.title)
        left, top, right, bottom = 30, 30, self.width() - 10, self.height() - 24
        painter.setPen(QPen(QColor("#B8C5D6")))
        painter.drawLine(left, bottom, right, bottom)
        painter.drawLine(left, top, left, bottom)
        painter.setPen(QPen(QColor("#718096")))
        painter.drawText(left, self.height() - 7, self.axis_label)
        if not self.has_data:
            painter.drawText(
                left,
                top,
                max(1, right - left),
                max(1, bottom - top),
                Qt.AlignmentFlag.AlignCenter,
                "Unavailable\n(no backend measure)",
            )
            return
        max_x = max(point[0] for point in self.points) or 1.0
        max_y = max(point[1] for point in self.points) or 1.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.color)
        for x_value, y_value in self.points:
            x = left + (x_value / max_x) * max(1, right - left)
            y = bottom - (y_value / max_y) * max(1, bottom - top)
            painter.drawEllipse(int(x) - 2, int(y) - 2, 5, 5)

        # Fitted main-sequence curve y = a * x^b (only for the scatter plot).
        if self.fit_enabled and self.fit_coefficients is not None:
            a, b = self.fit_coefficients
            xs = np.linspace(max(1e-6, min(p[0] for p in self.points)), max_x, 40)
            xs = xs[1:]  # power-law curves are meaningless at x == 0
            if len(xs):
                ys = a * np.power(xs, b)
                painter.setPen(QPen(QColor("#312E81"), 2))
                previous = None
                for px, py in zip(xs, ys):
                    x = left + (float(px) / max_x) * max(1, right - left)
                    y = bottom - (float(py) / max_y) * max(1, bottom - top)
                    if previous is not None:
                        painter.drawLine(*previous, int(x), int(y))
                    previous = (int(x), int(y))
