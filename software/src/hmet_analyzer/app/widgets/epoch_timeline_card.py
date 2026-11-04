"""Shared "时间轴 / 事件区" toolbar for the epoch and GPS epoch timeline cards.

Both pages used to hand-roll the same toolbar (TimelineToolButton x3, zoom
slider, three readout labels).  The toolbar re-exposes zoom/fit actions and
slider edits as Qt signals; each page keeps its own canvas-specific zoom
math and visible-window sync.

QSS compatibility: the zoom buttons and readout labels share the
``epochTimelineZoomButton`` / ``epochTimelineReadout`` objectNames on both
pages (dark_theme.qss styles them per page ancestor), while the toolbar,
title and slider names differ per page and are constructor parameters.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QWidget

from hmet_analyzer.app.widgets.timeline_tool_button import TimelineToolButton


class EpochTimelineCardToolbar(QWidget):
    """Composite toolbar row on top of an epoch/GPS timeline card."""

    zoom_in_requested = Signal()
    zoom_out_requested = Signal()
    fit_requested = Signal()
    zoom_value_changed = Signal(int)

    def __init__(
        self,
        *,
        toolbar_object_name: str,
        title_object_name: str,
        slider_object_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(toolbar_object_name)
        self.setFixedHeight(34)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(QLabel("时间轴 / 事件区", objectName=title_object_name))
        self.zoom_in_btn = TimelineToolButton("放大", "放大时间轴区域", self)
        self.zoom_in_btn.setObjectName("epochTimelineZoomButton")
        self.zoom_in_btn.setFixedHeight(28)
        self.zoom_out_btn = TimelineToolButton("缩小", "缩小时间轴区域", self)
        self.zoom_out_btn.setObjectName("epochTimelineZoomButton")
        self.zoom_out_btn.setFixedHeight(28)
        self.fit_btn = TimelineToolButton(
            "适配", "适配时间轴区域（显示完整时间范围）", self
        )
        self.fit_btn.setObjectName("epochTimelineZoomButton")
        self.fit_btn.setFixedHeight(28)
        for button in (self.zoom_in_btn, self.zoom_out_btn, self.fit_btn):
            header.addWidget(button)
        header.addStretch(1)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.zoom_slider.setObjectName(slider_object_name)
        self.zoom_slider.setRange(0, 100)
        self.zoom_slider.setValue(25)
        self.zoom_slider.setFixedWidth(68)
        self.zoom_slider.setAccessibleName("时间轴缩放")
        self.zoom_slider.setToolTip("控制时间轴可视时间范围")
        header.addWidget(self.zoom_slider)
        self.current_lbl = QLabel("当前 —")
        self.current_lbl.setObjectName("epochTimelineReadout")
        self.range_lbl = QLabel("总长 —")
        self.range_lbl.setObjectName("epochTimelineReadout")
        self.visible_lbl = QLabel("可视 —")
        self.visible_lbl.setObjectName("epochTimelineReadout")
        for label in (self.current_lbl, self.range_lbl, self.visible_lbl):
            header.addWidget(label)
        self.setLayout(header)

        self.zoom_in_btn.clicked.connect(self.zoom_in_requested)
        self.zoom_out_btn.clicked.connect(self.zoom_out_requested)
        self.fit_btn.clicked.connect(self.fit_requested)
        self.zoom_slider.valueChanged.connect(self.zoom_value_changed)

    def set_zoom_value_silent(self, value: int) -> None:
        """Reflect a viewport-derived zoom preset without re-emitting edits."""
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(max(0, min(100, int(value))))
        self.zoom_slider.blockSignals(False)

    def set_readouts(self, current: str, total: str, visible: str) -> None:
        self.current_lbl.setText(current)
        self.range_lbl.setText(total)
        self.visible_lbl.setText(visible)
