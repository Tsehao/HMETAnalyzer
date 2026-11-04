"""Segmented sliding pill toggle for AOI Definition and Mapping Review."""

from __future__ import annotations

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QWidget,
)


class AoiSegmentedPillToggle(QWidget):
    """Modern segmented pill toggle switch with smooth sliding animation and soft glow.

    Implements a single capsule container enclosing equal-width options. An
    active pill indicator slides smoothly beneath the labels with a soft blue
    outer glow (QGraphicsDropShadowEffect) and OutBack easing rebound.

    The default two-item construction keeps the original AOI 定义 / Mapping
    审核 contract (``aoi_btn`` / ``mapping_btn`` aliases, "define"/"review"
    modes, fixed 236 px width).  Other workspaces pass ``items`` to build the
    same control with N segments; highlight, selection and slide animation
    are identical by construction.
    """

    mode_changed = Signal(str)  # active item key, e.g. "define" or "review"
    tab_transition_requested = Signal(str)  # Emitted after sliding animation completes

    PILL_ANIMATION_DURATION_MS = 220
    PILL_ANIMATION_OVERSHOOT = 1.15

    DEFAULT_ITEMS = (("define", "AOI 定义"), ("review", "Mapping 审核"))

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        items: tuple[tuple[str, str], ...] | None = None,
        width: int | None = None,
        height: int = 38,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPage6ModeToggle")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._items = tuple(items) if items else self.DEFAULT_ITEMS
        self.setFixedHeight(height)
        self.setFixedWidth(width if width is not None else 236)

        # 1. Outer capsule track
        self._track = QFrame(self)
        self._track.setObjectName("aoiPillTrack")

        # 2. Sliding active indicator pill
        self._indicator = QFrame(self)
        self._indicator.setObjectName("aoiPillIndicator")
        self._indicator.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )

        # Soft blue outer glow drop shadow
        self._shadow = QGraphicsDropShadowEffect(self._indicator)
        self._shadow.setBlurRadius(14)
        self._shadow.setColor(QColor(37, 99, 235, 75))
        self._shadow.setOffset(0, 1)
        self._indicator.setGraphicsEffect(self._shadow)

        # 3. Transparent button overlay container
        self._btn_container = QWidget(self)
        self._btn_container.setObjectName("aoiPillBtnContainer")
        self._btn_container.setStyleSheet("background: transparent;")

        btn_layout = QHBoxLayout(self._btn_container)
        btn_layout.setContentsMargins(3, 3, 3, 3)
        btn_layout.setSpacing(0)

        self._buttons: dict[str, QPushButton] = {}
        for index, (key, label) in enumerate(self._items):
            button = QPushButton(label, self._btn_container)
            button.setObjectName("aoiPage6TabButton")
            button.setCheckable(True)
            button.setChecked(index == 0)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
            btn_layout.addWidget(button, 1)
            self._buttons[key] = button

        # Backward-compatible aliases for the original two-segment contract.
        self.aoi_btn = self._buttons.get("define")
        self.mapping_btn = self._buttons.get("review")

        self.button_group = QButtonGroup(self)
        self.button_group.setExclusive(True)
        for index, (_key, button) in enumerate(self._buttons.items()):
            self.button_group.addButton(button, index)

        # Ensure correct layer stacking:
        # track (bottom) -> indicator (middle) -> buttons (top)
        self._track.lower()
        self._indicator.stackUnder(self._btn_container)

        # Slide animation setup with geometry interpolation and OutBack bounce
        self._pill_animation = QPropertyAnimation(self._indicator, b"geometry", self)
        self._pill_animation.setDuration(self.PILL_ANIMATION_DURATION_MS)
        easing = QEasingCurve(QEasingCurve.Type.OutBack)
        easing.setOvershoot(self.PILL_ANIMATION_OVERSHOOT)
        self._pill_animation.setEasingCurve(easing)
        self._pill_animation.finished.connect(self._on_pill_animation_finished)

        self._current_mode: str = self._items[0][0]
        self._pending_transition_mode: str | None = None
        self._slider_pos: float = 0.0

        for key, button in self._buttons.items():
            button.clicked.connect(
                lambda _checked=False, item_key=key: self._on_button_clicked(item_key)
            )

        self._update_layout_geometry()
        self._apply_styles()

    def get_slider_position(self) -> float:
        count = max(1, len(self._buttons) - 1)
        button = self.button_group.checkedButton()
        index = self.button_group.id(button) if button is not None else 0
        return max(0.0, min(1.0, index / count))

    def set_slider_position(self, pos: float) -> None:
        self._slider_pos = float(pos)
        count = len(self._buttons)
        if count < 2:
            return
        index = max(0, min(count - 1, round(self._slider_pos * (count - 1))))
        key = self._items[index][0]
        if key != self._current_mode:
            self.set_mode(key, animated=False)

    slider_position = Property(float, get_slider_position, set_slider_position)

    def current_mode(self) -> str:
        return self._current_mode

    def _target_geometry_for_button(self, button: QPushButton) -> QRect:
        container_pos = self._btn_container.pos()
        btn_geom = button.geometry()
        if btn_geom.width() <= 0 or btn_geom.height() <= 0:
            # Fallback before initial show event / layout pass
            w = self.width()
            h = self.height()
            margin_x = 2
            margin_y = 2
            track_w = max(0, w - 2 * margin_x)
            track_h = max(0, h - 2 * margin_y)
            inner_pad = 3
            inner_w = max(0, track_w - 2 * inner_pad)
            inner_h = max(0, track_h - 2 * inner_pad)
            count = max(1, len(self._buttons))
            btn_w = inner_w // count
            index = max(0, self.button_group.id(button))
            target_x = margin_x + inner_pad + index * btn_w
            return QRect(target_x, margin_y + inner_pad, btn_w, inner_h)

        return QRect(
            container_pos.x() + btn_geom.x(),
            container_pos.y() + btn_geom.y(),
            btn_geom.width(),
            btn_geom.height(),
        )

    def _checked_button(self) -> QPushButton:
        button = self.button_group.checkedButton()
        if button is not None:
            return button
        return self._buttons[self._items[0][0]]

    def _update_layout_geometry(self) -> None:
        w = self.width()
        h = self.height()
        margin_x = 2
        margin_y = 2
        track_w = max(0, w - 2 * margin_x)
        track_h = max(0, h - 2 * margin_y)
        self._track.setGeometry(margin_x, margin_y, track_w, track_h)
        self._btn_container.setGeometry(margin_x, margin_y, track_w, track_h)

        target = self._target_geometry_for_button(self._checked_button())
        if self._pill_animation.state() != QPropertyAnimation.State.Running:
            self._indicator.setGeometry(target)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_layout_geometry()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._update_layout_geometry()

    def _on_button_clicked(self, mode: str) -> None:
        target_btn = self._buttons.get(mode)
        if target_btn is None:
            return
        already_active = self._current_mode == mode and target_btn.isChecked()

        if already_active and self._pill_animation.state() != QPropertyAnimation.State.Running:
            return

        self._current_mode = mode
        target_btn.setChecked(True)
        self.mode_changed.emit(mode)

        if not self.isVisible():
            self._pill_animation.stop()
            self._update_layout_geometry()
            self.tab_transition_requested.emit(mode)
            return

        target_geom = self._target_geometry_for_button(target_btn)
        self._pending_transition_mode = mode

        if self._pill_animation.state() == QPropertyAnimation.State.Running:
            self._pill_animation.stop()

        self._pill_animation.setStartValue(self._indicator.geometry())
        self._pill_animation.setEndValue(target_geom)
        self._pill_animation.start()

    def _on_pill_animation_finished(self) -> None:
        if self._pending_transition_mode is not None:
            mode = self._pending_transition_mode
            self._pending_transition_mode = None
            self.tab_transition_requested.emit(mode)

    def set_mode(self, mode: str, *, animated: bool = False) -> None:
        """Programmatically switch mode with optional sliding animation."""
        target_btn = self._buttons.get(mode)
        if target_btn is None:
            return
        self._current_mode = mode
        target_btn.setChecked(True)

        if not animated or not self.isVisible():
            self._pill_animation.stop()
            self._pending_transition_mode = None
            self._update_layout_geometry()
            return

        target_geom = self._target_geometry_for_button(target_btn)
        self._pending_transition_mode = None
        if self._pill_animation.state() == QPropertyAnimation.State.Running:
            self._pill_animation.stop()
        self._pill_animation.setStartValue(self._indicator.geometry())
        self._pill_animation.setEndValue(target_geom)
        self._pill_animation.start()

    def _apply_styles(self) -> None:
        # Radii follow the widget height so the pill stays round at any size.
        track_radius = max(1, (self.height() - 4) // 2)
        inner_radius = max(1, (self.height() - 10) // 2)
        self.setStyleSheet("""
            #aoiPage6ModeToggle {
                background: transparent;
            }
            #aoiPillTrack {
                background-color: #EBF0F6;
                border: 1px solid #DCE3ED;
                border-radius: TRACK_RADIUSpx;
            }
            #aoiPillIndicator {
                background-color: #FFFFFF;
                border: 1.5px solid #2563EB;
                border-radius: INNER_RADIUSpx;
            }
            QPushButton#aoiPage6TabButton {
                background: transparent;
                border: none;
                font-size: 13px;
                font-weight: 500;
                color: #4B5563;
                border-radius: INNER_RADIUSpx;
                padding: 0;
            }
            QPushButton#aoiPage6TabButton:hover {
                color: #1F1F1F;
            }
            QPushButton#aoiPage6TabButton:checked {
                color: #2563EB;
                font-weight: 600;
            }
            QPushButton#aoiPage6TabButton:checked:hover {
                color: #2563EB;
            }
            QPushButton#aoiPage6TabButton:focus {
                outline: none;
            }
        """.replace("TRACK_RADIUS", str(track_radius)).replace(
            "INNER_RADIUS", str(inner_radius)
        ))


class AoiPillActionButton(QPushButton):
    """Single action in the AOI segmented-pill visual language.

    Enabled is the active appearance; pressing never toggles its availability.
    Native QPushButton activation keeps mouse, keyboard and .click() semantics.
    """

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setFixedHeight(32)
        self.setMinimumWidth(116)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._press_progress = 0.0
        self._press_animation = QPropertyAnimation(self, b"press_progress", self)
        self._press_animation.setDuration(AoiSegmentedPillToggle.PILL_ANIMATION_DURATION_MS)
        easing = QEasingCurve(QEasingCurve.Type.OutBack)
        easing.setOvershoot(AoiSegmentedPillToggle.PILL_ANIMATION_OVERSHOOT)
        self._press_animation.setEasingCurve(easing)
        self.pressed.connect(lambda: self._animate_press(1.0))
        self.released.connect(lambda: self._animate_press(0.0))

    def _get_press_progress(self) -> float:
        return self._press_progress

    def _set_press_progress(self, value: float) -> None:
        self._press_progress = float(value)
        self.update()

    press_progress = Property(float, _get_press_progress, _set_press_progress)

    def _animate_press(self, value: float) -> None:
        self._press_animation.stop()
        # A quick click can release before Qt delivers the first animation tick.
        # Give its rebound a visible starting point too.
        if value == 0.0 and self._press_progress < 0.35:
            self._set_press_progress(0.35)
        self._press_animation.setStartValue(self._press_progress)
        self._press_animation.setEndValue(value)
        self._press_animation.start()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            if not self.isEnabled():
                self._press_animation.stop()
                self._press_progress = 0.0
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0)
        # Same neutral track, white active pill and blue outline as the AOI toggle.
        painter.setBrush(QColor("#EBF0F6"))
        painter.setPen(QPen(QColor("#DCE3ED"), 1.0))
        painter.drawRoundedRect(track, track.height() / 2.0, track.height() / 2.0)
        if self.isEnabled():
            inset = 3.0 + self._press_progress * 1.5
            active = track.adjusted(inset, inset, -inset, -inset)
            painter.setBrush(QColor("#F8FAFC" if self.underMouse() else "#FFFFFF"))
            painter.setPen(QPen(QColor("#2563EB"), 1.5))
            painter.drawRoundedRect(active, active.height() / 2.0, active.height() / 2.0)
        font = QFont(self.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold if self.isEnabled() else QFont.Weight.Medium)
        painter.setFont(font)
        painter.setPen(QColor("#2563EB" if self.isEnabled() else "#4B5563"))
        painter.drawText(track, Qt.AlignmentFlag.AlignCenter, self.text())
        if self.hasFocus() and self.isEnabled():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#2563EB"), 1.0, Qt.PenStyle.DotLine))
            painter.drawRoundedRect(track, track.height() / 2.0, track.height() / 2.0)
        painter.end()
