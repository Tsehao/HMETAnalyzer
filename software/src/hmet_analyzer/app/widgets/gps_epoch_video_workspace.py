"""Scene-video workspace for the GPS Epoch page.

Composes the shared ``UnifiedVideoPlayerPanel`` chrome with a plain
``AoiFrameCanvas`` viewport and a compact transport row.  Playback stays
delegated: the workspace emits the same semantic requests as the Label
Epoch page and never owns decoder state.  ``GpsEpochTransportRow`` is
reused unchanged as the GPS map card's mirror transport.
"""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtWidgets import QVBoxLayout, QWidget

from hmet_analyzer.app.themes.analysis_light_theme import (
    install_analysis_light_card_shadow,
)
from hmet_analyzer.app.widgets.aoi_frame_canvas import AoiFrameCanvas
from hmet_analyzer.app.widgets.transport_row import (
    RATE_ITEMS,
    TransportRow,
    parse_rate_text,
)
from hmet_analyzer.app.widgets.unified_video_player_panel import (
    UnifiedVideoPlayerPanel,
)


class GpsEpochTransportRow(TransportRow):
    """GPS Epoch skin of the shared transport row.

    Only objectNames differ from the generic row: dark_theme.qss styles the
    GPS transport via the ``gpsEpoch*`` names below.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.setObjectName("gpsEpochTransportRow")
        for button in self._keys():
            button.setObjectName("gpsEpochPlaybackTool")
        self.seek_slider.setObjectName("gpsEpochSeekSlider")
        self.rate_combo.setObjectName("gpsEpochRateCombo")
        if self.frame_label is not None:
            self.frame_label.setObjectName("gpsEpochFrameLabel")


__all__ = [
    "GpsEpochTransportRow",
    "GpsEpochVideoWorkspace",
    "RATE_ITEMS",
    "parse_rate_text",
]


class GpsEpochVideoWorkspace(QWidget):
    """Scene-video card: shared player chrome plus this page's transport."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gpsEpochVideoWorkspace")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.panel = UnifiedVideoPlayerPanel("Scene video · GPS epoch")
        self.panel.setProperty("gpsEpochVideoCard", True)
        # The shared panel's 640x360 floor suits single-player pages. This
        # instance lives beside GPS and must fit its own available card budget.
        self.panel.setMinimumWidth(0)
        self.panel.setMinimumHeight(0)
        install_analysis_light_card_shadow(self.panel)
        header_widget = self.panel.findChild(QWidget, "unifiedVideoPlayerHeader")
        if header_widget is not None:
            header_widget.setVisible(False)
        panel_root = self.panel.layout()
        if panel_root is not None:
            panel_root.setContentsMargins(8, 8, 8, 6)
            panel_root.setSpacing(4)

        self.canvas = AoiFrameCanvas()
        self.canvas.set_placeholder_text("选择记录后加载场景视频")
        self.panel.set_viewport(self.canvas)

        self.transport = GpsEpochTransportRow()
        controls_host = QWidget()
        controls_layout = QVBoxLayout(controls_host)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(0)
        controls_layout.addWidget(self.transport)
        self.panel.set_controls_widget(controls_host)

        layout.addWidget(self.panel, 1)

    # ------------------------------------------------------------------
    # State setters (driven by the shared controller signals)
    # ------------------------------------------------------------------
    def set_source_meta(self, total_frames: int, label: Optional[str] = None) -> None:
        self.transport.set_frame_range(max(0, int(total_frames) - 1))
        self.transport.set_enabled_state(total_frames > 0)
        if label:
            self.panel.set_title(label)

    def present(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        frame_index = max(0, int(getattr(frame, "frame_index", 0)))
        self.canvas.present_frame(presentation)
        self.transport.sync_frame(frame_index, f"当前帧 {frame_index:06d}")

    def set_playback_state(self, playing: bool) -> None:
        self.transport.sync_playing(playing)

    def show_placeholder(self, text: str) -> None:
        self.canvas.clear_frame()
        self.canvas.set_placeholder_text(text)

