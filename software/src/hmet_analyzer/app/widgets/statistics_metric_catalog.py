"""Searchable metric catalogue with explicit unavailable reasons."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QLineEdit, QScrollArea, QVBoxLayout, QWidget

from hmet_analyzer.application.dto.statistics import MetricDescriptorView


class MetricCatalogWidget(QWidget):
    metric_selection_changed = Signal(tuple)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._metrics: dict[str, MetricDescriptorView] = {}
        self._checkboxes: dict[str, QCheckBox] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit(placeholderText="Search features…", objectName="statisticsField")
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.container = QWidget()
        self.container_layout = QVBoxLayout(self.container)
        self.container_layout.setContentsMargins(0, 4, 0, 4)
        self.container_layout.setSpacing(4)
        self.container_layout.addStretch()
        self.scroll.setWidget(self.container)
        layout.addWidget(self.scroll, 1)

    def set_catalog(self, metrics: tuple[MetricDescriptorView, ...]) -> None:
        for checkbox in self._checkboxes.values():
            checkbox.deleteLater()
        self._checkboxes.clear()
        self._metrics = {metric.metric_id: metric for metric in metrics}
        for metric in metrics:
            checkbox = QCheckBox(f"{metric.display_name}  ({metric.unit})")
            checkbox.setObjectName("statisticsMetricCheck")
            checkbox.setProperty("metricId", metric.metric_id)
            checkbox.setEnabled(metric.availability)
            if not metric.availability:
                checkbox.setToolTip(metric.unavailable_reason or "Metric unavailable")
            else:
                checkbox.setToolTip(metric.definition)
            checkbox.stateChanged.connect(lambda _state: self.metric_selection_changed.emit(self.selected_metric_ids()))
            self.container_layout.insertWidget(self.container_layout.count() - 1, checkbox)
            self._checkboxes[metric.metric_id] = checkbox
        self._filter(self.search.text())

    def metric_checkbox(self, metric_id: str) -> QCheckBox:
        return self._checkboxes[metric_id]

    def selected_metric_ids(self) -> tuple[str, ...]:
        return tuple(metric_id for metric_id, checkbox in self._checkboxes.items() if checkbox.isChecked())

    def _filter(self, text: str) -> None:
        needle = text.casefold().strip()
        for metric_id, checkbox in self._checkboxes.items():
            metric = self._metrics[metric_id]
            checkbox.setVisible(not needle or needle in metric_id.casefold() or needle in metric.display_name.casefold())

