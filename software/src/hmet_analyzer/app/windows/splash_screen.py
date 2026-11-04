"""HMET Analyzer startup splash screen.

Presentation layer for application startup.  Layout and pacing follow the
AIS Controller LaunchScreen (frameless 4:3 window capped by the usable
desktop area, fade in/out, minimum visible duration, sequential handover)
but the progress bar is bound to REAL startup progress:

* Every target value comes from a real startup stage boundary —
  ``ApplicationBootstrap(progress_callback=...)`` and
  ``MainWindow(progress_callback=...)`` report the stages they actually
  completed.  The bar never advances on its own.
* The 33 ms chase timer is display smoothing only (presentation layer):
  it eases the painted value towards the last real target.  It never
  invents progress and stops as soon as the target is reached.
* ``finish()`` honours a ~1.2 s minimum visible duration, computed with
  ``time.monotonic`` and scheduled with ``QTimer.singleShot`` (never
  ``time.sleep``).  This does NOT delay an already-ready main window:
  ``main.py`` shows the MainWindow only after ``closed``, and the wait is
  capped by the real construction time — if construction already took
  >= 1.2 s there is no extra wait at all.
* Sequential handover: ``closed`` fires only after the fade-out finished
  and the splash window closed.  ``main.py`` connects ``window.show`` to
  ``closed``; if the splash never reaches ``finish()``/``abort()`` the
  main window is never shown, which is acceptable because startup
  failures raise and exit the process.

With ``animations_enabled=False`` (reduced motion) everything is static:
no fade, no chase timer, direct value assignment.
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.application_icon import application_icon_path

_MIN_VISIBLE_MS = 1200  # minimum time the splash stays readable
_FADE_IN_MS = 180
_FADE_OUT_MS = 220
_PROGRESS_TICK_MS = 33  # display smoothing tick
_PROGRESS_CHASE = 0.25  # per-tick approach factor towards the real target

_SPLASH_ICON_PATH = (
    Path(__file__).resolve().parents[1] / "assets" / "hmet_mono_256.png"
)

_STYLESHEET = """
#hmetSplashScreen {
    background-color: transparent;
    border: none;
}
#hmetSplashTitle {
    color: #24231F;
    font-size: 26px;
    font-weight: 600;
}
#hmetSplashSubtitle {
    color: #66635B;
    font-size: 12px;
}
#hmetSplashVersionLabel {
    color: #858176;
    font-size: 11px;
}
#hmetSplashStatusLabel {
    color: #49463F;
    font-size: 12px;
}
"""


class _SplashProgressBar(QWidget):
    """4 px rounded progress line bound to real startup stage targets.

    ``set_target`` receives the real fraction reported by the startup
    stage; the chase timer only smooths what is painted.
    """

    def __init__(
        self, parent: QWidget | None = None, reduced_motion: bool = False
    ) -> None:
        super().__init__(parent)
        self.setObjectName("hmetSplashProgressBar")
        self.setFixedHeight(4)
        self.setMinimumWidth(0)
        self._reduced = reduced_motion
        self._value = 0.0
        self._target = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(_PROGRESS_TICK_MS)
        self._timer.timeout.connect(self._tick)

    def set_target(self, fraction: float) -> None:
        clamped = min(1.0, max(0.0, float(fraction)))
        self._target = clamped
        if self._reduced:
            self._value = clamped
            self.update()
            return
        if self._value != self._target and not self._timer.isActive():
            self._timer.start()
        self.update()

    def value(self) -> float:
        return self._value

    def target(self) -> float:
        return self._target

    def snap_complete(self) -> None:
        """Jump to 100 % and stop — called when the fade-out begins."""
        self._timer.stop()
        self._target = 1.0
        self._value = 1.0
        self.update()

    def stop(self) -> None:
        self._timer.stop()

    def _tick(self) -> None:
        delta = self._target - self._value
        if abs(delta) < 0.001:
            self._value = self._target
            self._timer.stop()
        else:
            self._value += delta * _PROGRESS_CHASE
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        radius = rect.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#E7E1D5"))
        painter.drawRoundedRect(rect, radius, radius)
        if self._value > 0.005:
            fill = QRectF(
                0.0, 0.0, rect.width() * min(1.0, self._value), rect.height()
            )
            painter.setBrush(QColor("#3B82F6"))
            painter.drawRoundedRect(fill, radius, radius)
        painter.end()


class HmetSplashScreen(QWidget):
    """Frameless 4:3 startup splash; ``finish()`` once the app is ready."""

    closed = Signal()  # emitted after close, before deleteLater (handover)
    GRID_SPACING = 44
    CORNER_RADIUS = 18

    def __init__(
        self,
        app_version: str,
        animations_enabled: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._reduced = not animations_enabled
        self._created_at = time.monotonic()
        self._finishing = False
        self._deleted = False

        self.setWindowFlags(
            Qt.WindowType.SplashScreen
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setWindowTitle("HMET Analyzer")
        self.setObjectName("hmetSplashScreen")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(_STYLESHEET)

        # 4:3 frame, preferred 400x300, capped by the usable desktop
        # (width <= 65 %, height <= 70 %) so it stays fully on one screen
        # even at 4K / high display scaling.
        screen = self.screen()
        available = screen.availableGeometry() if screen is not None else None
        if available is not None and not available.isEmpty():
            width = min(
                400,
                int(available.width() * 0.65),
                int(available.height() * 0.70) * 4 // 3,
            )
            height = width * 3 // 4
            self.resize(max(320, width), max(240, height))
        else:
            self.resize(400, 300)

        self._icon_label = QLabel()
        self._icon_label.setObjectName("hmetSplashIconLabel")
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._load_icon()

        self._title = QLabel("HMET")
        self._title.setObjectName("hmetSplashTitle")
        self._title.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._subtitle = QLabel("头戴式眼动视频分析工具")
        self._subtitle.setObjectName("hmetSplashSubtitle")
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._version = QLabel(f"Version {app_version}")
        self._version.setObjectName("hmetSplashVersionLabel")
        self._version.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._status = QLabel("正在启动 HMET Analyzer…")
        self._status.setObjectName("hmetSplashStatusLabel")
        self._status.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._progress = _SplashProgressBar(reduced_motion=self._reduced)

        # Text labels must never raise the window's minimum size above the
        # small frame: a QLabel's natural text width would otherwise force
        # the 4:3 splash wider.
        for label in (self._title, self._subtitle, self._version, self._status):
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(40, 0, 40, 0)
        progress_row.addWidget(self._progress, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(6)
        layout.addStretch(1)
        layout.addWidget(self._icon_label)
        layout.addStretch(1)
        layout.addWidget(self._title)
        layout.addWidget(self._subtitle)
        layout.addWidget(self._version)
        layout.addSpacing(10)
        layout.addWidget(self._status)
        layout.addSpacing(4)
        layout.addLayout(progress_row)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        outer_path = QPainterPath()
        outer_path.addRoundedRect(outer, self.CORNER_RADIUS, self.CORNER_RADIUS)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#F5F0E5"))
        painter.drawPath(outer_path)

        # Keep the decorative grid inside the translucent outer corners.
        painter.save()
        painter.setClipPath(outer_path)
        painter.setPen(QColor(126, 117, 98, 22))
        for x in range(0, self.width() + 1, self.GRID_SPACING):
            painter.drawLine(x, 0, x, self.height())
        for y in range(0, self.height() + 1, self.GRID_SPACING):
            painter.drawLine(0, y, self.width(), y)
        painter.restore()

        card = QRectF(self.rect()).adjusted(14, 14, -14, -14)
        painter.setPen(QPen(QColor("#DED8CB"), 1))
        painter.setBrush(QColor(255, 254, 250, 238))
        painter.drawRoundedRect(card, 12, 12)
        painter.end()

    # ------------------------------------------------------------------
    # Startup helpers (main.py drives the sequence)
    # ------------------------------------------------------------------
    def launch(self) -> None:
        """Center on the usable desktop area, show, fade in (~180 ms)."""
        screen = self.screen()
        available = screen.availableGeometry() if screen is not None else None
        if available is not None and not available.isEmpty():
            frame = self.frameGeometry()
            if frame.height() > available.height() or frame.width() > available.width():
                self.resize(available.width(), available.height())
            frame.moveCenter(available.center())
            self.move(frame.topLeft())
        self.show()
        if self._reduced:
            return
        self._fade_in = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_in.setDuration(_FADE_IN_MS)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._fade_in.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_in.start()

    def set_progress(self, fraction: float, stage_text: str) -> None:
        """Report a real startup stage: bar target + status text."""
        self._status.setText(stage_text)
        self._progress.set_target(fraction)

    def finish(self) -> None:
        """Startup is ready: honour the minimum, snap 100 %, fade, close.

        Never blocks: the remaining visible time is computed from
        ``time.monotonic`` and scheduled with a plain timer.  If the real
        startup already consumed the minimum there is no extra wait.
        """
        if self._finishing:
            return
        self._finishing = True
        remaining = _MIN_VISIBLE_MS - int(
            (time.monotonic() - self._created_at) * 1000
        )
        QTimer.singleShot(max(0, remaining), self._do_finish)

    def abort(self) -> None:
        """Startup failed: stop everything, close NOW, emit ``closed``."""
        self._do_finish(fade=False)

    # ------------------------------------------------------------------
    def _load_icon(self) -> None:
        pixmap = QPixmap(str(_SPLASH_ICON_PATH))
        if pixmap.isNull():
            fallback = application_icon_path()
            if fallback.exists():
                pixmap = QPixmap(str(fallback))
        if not pixmap.isNull():
            self._icon_label.setPixmap(
                pixmap.scaled(
                    96,
                    96,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            self._icon_label.hide()

    def _do_finish(self, fade: bool = True) -> None:
        # Snap to 100 % so the full bar is visible during the fade, then
        # hand over sequentially: close -> closed -> deleteLater.
        self._progress.snap_complete()
        if self._reduced or not fade:
            self._teardown()
            return
        self._fade_out = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_out.setDuration(_FADE_OUT_MS)
        self._fade_out.setStartValue(self.windowOpacity())
        self._fade_out.setEndValue(0.0)
        self._fade_out.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade_out.finished.connect(self._teardown)
        self._fade_out.start()

    def _teardown(self) -> None:
        if self._deleted:
            return
        # Order matters: stop timers, close the splash window, mark it
        # deleted, THEN emit ``closed`` so main.py can show the MainWindow
        # — the main frame must never appear while the splash is visible.
        self._progress.stop()
        self.close()
        self._deleted = True
        self.closed.emit()
        self.deleteLater()

    # Exposed for tests / diagnostics -------------------------------------
    def is_deleted(self) -> bool:
        return self._deleted

    def progress_value(self) -> float:
        return self._progress.value()

    def animation_timers_running(self) -> int:
        if self._deleted:
            return 0
        running = 0
        if self._progress._timer.isActive():
            running += 1
        fade_in = getattr(self, "_fade_in", None)
        if fade_in is not None and fade_in.state() == QPropertyAnimation.State.Running:
            running += 1
        fade_out = getattr(self, "_fade_out", None)
        if fade_out is not None and fade_out.state() == QPropertyAnimation.State.Running:
            running += 1
        return running
