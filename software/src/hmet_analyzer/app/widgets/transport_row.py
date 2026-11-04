"""Generic five-key media transport row for analysis pages.

``TransportRow`` is the generalized form of the GPS Epoch transport row:
jump-start / step-back / play / step-forward / jump-end plus a seek slider,
rate combo and optional frame readout, with ``sync_frame`` / ``sync_playing``
display sync that never re-emits requests.

Migration policy: NEW pages compose this widget directly.  The existing
hand-rolled per-page transport rows (aoi_page, epoch_labeling_page,
aoi_tracking_page, sync_preview_page, review_workspace, event_detection_page,
page10_sync_surface) are NOT migrated wholesale — swap a page's row only
while already editing that page ("改哪页换哪页").
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QGridLayout, QLabel, QSlider, QToolButton, QWidget

from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon

RATE_ITEMS = ("0.1×", "0.2×", "0.5×", "1.0×", "2×", "5×", "10×")
# Per-page combo sets are intentionally distinct displays; pages reference
# these constants instead of restating the literals.
BASIC_RATE_ITEMS = ("0.5×", "1.0×", "2.0×")
QUARTER_STEP_RATE_ITEMS = ("0.25×", "0.5×", "1.0×", "2.0×")
SPEED_STEP_RATE_ITEMS = ("0.5×", "1.0×", "1.5×", "2.0×")


def parse_rate_text(text: str) -> float:
    digits = str(text).replace("×", "").strip()
    try:
        rate = float(digits)
    except ValueError:
        return 1.0
    return rate if rate > 0 else 1.0


class TransportRow(QWidget):
    """Play/seek/step controls with controller-backed display sync.

    Config points:
    - ``combined_play_pause``: one checkable play/pause key whose icon flips
      with :meth:`sync_playing` (epoch pages) versus separate static play and
      pause keys (AOI-style pages; ``sync_playing`` keeps icons untouched).
    - ``rate_items`` / ``default_rate``: playback-rate dropdown contents.
    - ``show_frame_label``: trailing "当前帧 —" readout.
    """

    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    rate_changed = Signal(float)

    def __init__(
        self,
        *,
        combined_play_pause: bool = True,
        rate_items: tuple[str, ...] = RATE_ITEMS,
        default_rate: str = "1.0×",
        show_frame_label: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("transportRow")
        self._combined_play_pause = bool(combined_play_pause)
        self._show_frame_label = bool(show_frame_label)
        self._syncing = False
        self._transport_grid = QGridLayout(self)
        self._transport_grid.setContentsMargins(0, 0, 0, 0)
        self._transport_grid.setHorizontalSpacing(6)
        self._transport_grid.setVerticalSpacing(4)
        self._compact = None

        self.jump_start_btn = self._tool_button("first_frame", "跳到开头")
        self.jump_start_btn.clicked.connect(
            lambda: self.seek_frame_requested.emit(0)
        )
        self.step_back_btn = self._tool_button("previous_frame", "上一帧")
        self.step_back_btn.clicked.connect(
            lambda: self.step_frames_requested.emit(-1)
        )
        self.play_btn = QToolButton()
        self.play_btn.setObjectName("transportPlaybackTool")
        self.play_btn.setProperty("playbackRole", "play")
        set_playback_icon(self.play_btn, "play", primary=True)
        self.play_btn.setToolTip("播放")
        self.play_btn.setFixedSize(32, 30)
        if self._combined_play_pause:
            self.play_btn.setCheckable(True)
            self.play_btn.clicked.connect(self._on_play_clicked)
        else:
            self.play_btn.clicked.connect(self.play_requested)
            self.pause_btn = self._tool_button("pause", "暂停")
            self.pause_btn.clicked.connect(self.pause_requested)
        self.step_forward_btn = self._tool_button("next_frame", "下一帧")
        self.step_forward_btn.clicked.connect(
            lambda: self.step_frames_requested.emit(1)
        )
        self.jump_end_btn = self._tool_button("last_frame", "跳到结尾")
        self.jump_end_btn.clicked.connect(
            lambda: self.seek_frame_requested.emit(max(0, self.seek_slider.maximum()))
        )

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setObjectName("transportSeekSlider")
        self.seek_slider.setRange(0, 0)
        self.seek_slider.setMinimumWidth(80)
        self.seek_slider.sliderMoved.connect(self._on_slider_moved)
        self.seek_slider.sliderPressed.connect(self._on_slider_pressed)
        self.seek_slider.sliderReleased.connect(self._on_slider_released)
        self._resume_after_seek = False

        self.rate_combo = QComboBox()
        self.rate_combo.setObjectName("transportRateCombo")
        self.rate_combo.addItems(list(rate_items))
        self.rate_combo.setCurrentText(default_rate)
        self.rate_combo.setToolTip("播放速度")
        self.rate_combo.currentTextChanged.connect(
            lambda text: self.rate_changed.emit(parse_rate_text(text))
        )

        self.frame_label: QLabel | None = None
        if self._show_frame_label:
            self.frame_label = QLabel("当前帧 —")
            self.frame_label.setObjectName("transportFrameLabel")
        self.set_compact(False)

    def _keys(self) -> tuple[QToolButton, ...]:
        if self._combined_play_pause:
            return (
                self.jump_start_btn, self.step_back_btn, self.play_btn,
                self.step_forward_btn, self.jump_end_btn,
            )
        return (
            self.jump_start_btn, self.step_back_btn, self.play_btn,
            self.pause_btn, self.step_forward_btn, self.jump_end_btn,
        )

    def set_compact(self, compact: bool) -> None:
        """Reflow controls into two rows without changing playback state/signals.

        Compact mode uses a seek/readout row above the transport keys and
        speed selector. Its height comes from the active theme's size hints.
        The page chooses this mode from its actual available card width.
        """
        compact = bool(compact)
        if self._compact == compact:
            return
        self._compact = compact
        grid = self._transport_grid
        buttons = self._keys()
        widgets = (*buttons, self.seek_slider, self.rate_combo, self.frame_label)
        for widget in (widget for widget in widgets if widget is not None):
            grid.removeWidget(widget)
        for column in range(grid.columnCount()):
            grid.setColumnStretch(column, 0)
        slider_column = len(buttons)
        if compact:
            grid.addWidget(self.seek_slider, 0, 0, 1, slider_column)
            if self.frame_label is not None:
                grid.addWidget(self.frame_label, 0, slider_column, 1, 2)
            for column, button in enumerate(buttons):
                grid.addWidget(button, 1, column)
            grid.addWidget(
                self.rate_combo, 1, slider_column, 1, 3, Qt.AlignmentFlag.AlignRight
            )
        else:
            for column, button in enumerate(buttons):
                grid.addWidget(button, 0, column)
            grid.addWidget(self.seek_slider, 0, slider_column)
            grid.addWidget(self.rate_combo, 0, slider_column + 1)
            if self.frame_label is not None:
                grid.addWidget(self.frame_label, 0, slider_column + 2)
        grid.setColumnStretch(slider_column, 1)
        grid.invalidate()
        grid.activate()
        self.updateGeometry()

    def _tool_button(self, icon_role: str, tip: str) -> QToolButton:
        button = QToolButton()
        button.setObjectName("transportPlaybackTool")
        set_playback_icon(button, icon_role)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.setFixedSize(32, 30)
        return button

    def _on_play_clicked(self) -> None:
        if self._syncing:
            return
        if self.play_btn.isChecked():
            self.play_requested.emit()
        else:
            self.pause_requested.emit()

    def _on_slider_moved(self, value: int) -> None:
        if not self._syncing:
            self.seek_frame_requested.emit(int(value))

    def _on_slider_pressed(self) -> None:
        # Scrub semantics: pause while dragging, remember the intent, resume
        # on release.  A paused session never resumes.
        if not self._syncing and self.play_btn.isCheckable() and self.play_btn.isChecked():
            self._resume_after_seek = True
            self.pause_requested.emit()
        else:
            self._resume_after_seek = False

    def _on_slider_released(self) -> None:
        if self._syncing:
            return
        self.seek_frame_requested.emit(self.seek_slider.value())
        if self._resume_after_seek:
            self._resume_after_seek = False
            self.play_requested.emit()

    # ------------------------------------------------------------------
    # Display sync (no re-emit)
    # ------------------------------------------------------------------
    def set_frame_range(self, maximum_frame: int) -> None:
        self._syncing = True
        try:
            self.seek_slider.setRange(0, max(0, int(maximum_frame)))
        finally:
            self._syncing = False

    def sync_frame(self, frame_index: int, frame_text: str) -> None:
        self._syncing = True
        try:
            self.seek_slider.setValue(min(max(0, int(frame_index)), self.seek_slider.maximum()))
            if self.frame_label is not None and self.frame_label.text() != frame_text:
                self.frame_label.setText(frame_text)
        finally:
            self._syncing = False

    def sync_playing(self, playing: bool) -> None:
        self._syncing = True
        try:
            if not self._combined_play_pause:
                # Split keys are stateless; the page reflects state itself.
                return
            if self.play_btn.isChecked() != playing:
                self.play_btn.setChecked(playing)
            role = "pause" if playing else "play"
            set_playback_icon(self.play_btn, role, primary=True)
            self.play_btn.setToolTip("暂停" if playing else "播放")
        finally:
            self._syncing = False

    def set_enabled_state(self, enabled: bool) -> None:
        self.setEnabled(enabled)
        for button in self._keys():
            button.setEnabled(enabled)
        self.seek_slider.setEnabled(enabled)
        self.rate_combo.setEnabled(enabled)
