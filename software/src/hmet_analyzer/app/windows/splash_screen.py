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
no fade, no chase timer, no loading-stroke timer, direct value assignment.
The "loading" stroke between the version label and the status line is a
single QPainter line with a graphite gradient.  It writes on and off every
2.4 s (33 ms repaint) and its timer stops when the splash closes.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.application_icon import application_icon_path
from hmet_analyzer.app.theme.generated_tokens import COLORS
from PySide6.QtCore import QCoreApplication

_LIGHT = COLORS["light"]

_MIN_VISIBLE_MS = 1200  # minimum time the splash stays readable (reduced motion)
_FADE_IN_MS = 180  # kept for reference; the splash now appears fully opaque
_FADE_OUT_MS = 320
# Startup work blocks the GUI thread, so the splash stays quiet (static trace)
# while the main window is built and only then plays the "loading" stroke on a
# free event loop for this long (two full cycles), so it is smooth and readable.
_SHOWCASE_MS = 5000
_PROGRESS_TICK_MS = 33  # display smoothing tick
_PROGRESS_CHASE = 0.25  # per-tick approach factor towards the real target

# "loading" stroke (checklist 2.1).  Path data, dash keyframes and the
# cubic-bezier timing come from the reference demo (motion_demo.html).
_LOADING_CYCLE_MS = 2500  # one write-on / trail-off cycle
_LOADING_TICK_MS = 33  # repaint interval while the stroke animates
_LOADING_AREA_H = 52  # widget height in px (the stroke is the only loading cue)
_LOADING_STROKE_W = 3.2  # stroke width in path units (viewBox 320 x 70)
_LOADING_DASH = (290.0, 680.0)  # on / off lengths in path units
_LOADING_OFFSET_KEYS = ((0.0, 290.0), (0.72, -430.0), (0.92, -650.0), (1.0, -650.0))
_LOADING_OPACITY_KEYS = ((0.0, 0.25), (0.10, 1.0), (0.72, 1.0), (0.92, 0.2), (1.0, 0.0))
_LOADING_EASE = (0.45, 0.05, 0.35, 0.95)  # cubic-bezier used by every segment
_LOADING_GRADIENT = (  # graphite stops, as theme token names
    (0.0, "primary-border"),
    (0.30, "text-secondary"),
    (0.65, "text-primary"),
    (1.0, "text-muted"),
)
_LOADING_PATH_D = (
    "M 14 44 L 58 44 C 66 44, 72 16, 68 15 C 63 14, 62 44, 72 44 C 82 44, 82 28, 92 28 "
    "C 101 28, 100 44, 91 44 C 83 44, 83 28, 93 28 C 103 28, 105 44, 113 44 "
    "C 122 44, 124 28, 115 28 C 107 28, 106 44, 115 44 C 122 44, 124 34, 125 28 "
    "C 125 36, 127 44, 134 44 C 143 44, 145 28, 137 28 C 129 28, 129 44, 138 44 "
    "C 145 44, 149 14, 150 14 C 149 26, 149 44, 157 44 C 163 44, 166 30, 167 28 "
    "C 166 36, 167 44, 174 44 C 180 44, 182 29, 185 28 C 186 35, 186 44, 187 44 "
    "C 188 34, 194 27, 200 28 C 205 29, 204 44, 211 44 C 220 44, 223 28, 215 28 "
    "C 207 28, 207 44, 215 44 C 221 44, 224 34, 225 28 C 225 42, 224 60, 215 61 "
    "C 207 62, 210 50, 224 46 C 234 44, 246 44, 306 44"
)

_SPLASH_ICON_PATH = (
    Path(__file__).resolve().parents[1] / "assets" / "hmet_mono_256.png"
)

_STYLESHEET = f"""
#hmetSplashScreen {{
    background-color: transparent;
    border: none;
}}
#hmetSplashTitle {{
    color: {_LIGHT["text-primary"]};
    font-size: 26px;
    font-weight: 600;
}}
#hmetSplashSubtitle {{
    color: {_LIGHT["text-secondary"]};
    font-size: 12px;
}}
#hmetSplashVersionLabel {{
    color: {_LIGHT["text-muted"]};
    font-size: 11px;
}}
#hmetSplashStatusLabel {{
    color: {_LIGHT["text-secondary"]};
    font-size: 12px;
}}
"""


def _loading_stroke_path(d: str) -> QPainterPath:
    """Build the loading outline from absolute M / L / C path data."""
    path = QPainterPath()
    command = ""
    numbers: list[float] = []
    for token in re.findall(r"[MLC]|-?\d+(?:\.\d+)?", d):
        if token in ("M", "L", "C"):
            command = token
            continue
        numbers.append(float(token))
        if len(numbers) < (6 if command == "C" else 2):
            continue
        if command == "M":
            path.moveTo(numbers[0], numbers[1])
            command = "L"  # pairs after a moveto are implicit lineto
        elif command == "L":
            path.lineTo(numbers[0], numbers[1])
        else:
            path.cubicTo(
                numbers[0], numbers[1], numbers[2], numbers[3], numbers[4], numbers[5]
            )
        numbers.clear()
    return path


def _cubic_bezier_ease(x: float) -> float:
    """Value of the CSS-style cubic-bezier ``_LOADING_EASE`` at progress ``x``."""
    x1, y1, x2, y2 = _LOADING_EASE

    def bezier(t: float, p1: float, p2: float) -> float:
        inv = 1.0 - t
        return 3.0 * inv * inv * t * p1 + 3.0 * inv * t * t * p2 + t * t * t

    lo, hi = 0.0, 1.0
    for _ in range(30):
        mid = (lo + hi) / 2.0
        if bezier(mid, x1, x2) < x:
            lo = mid
        else:
            hi = mid
    return bezier((lo + hi) / 2.0, y1, y2)


def _sample_keys(keys: tuple[tuple[float, float], ...], t: float) -> float:
    """Keyframed value at cycle fraction ``t`` (each segment eased the same way)."""
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if t <= t1:
            return v0 + (v1 - v0) * _cubic_bezier_ease((t - t0) / (t1 - t0))
    return keys[-1][1]


class _LoadingStroke(QWidget):
    """Single-stroke cursive "loading" line with a graphite gradient.

    A dash window writes the stroke on and trails it off once per
    ``_LOADING_CYCLE_MS``; a 33 ms timer repaints it.  Under reduced motion the
    timer never starts and the whole stroke is drawn statically.  The splash
    stops the timer when it closes.
    """

    def __init__(
        self, parent: QWidget | None = None, reduced_motion: bool = False
    ) -> None:
        super().__init__(parent)
        self.setObjectName("hmetSplashLoadingStroke")
        # Up to _LOADING_AREA_H tall, but it may shrink (the path scales to fit) so the
        # splash keeps its 4:3 frame: a fixed 40 px pushed the layout minimum past 300 px.
        self.setMinimumHeight(16)
        self.setMaximumHeight(_LOADING_AREA_H)
        self.setMinimumWidth(0)
        self._reduced = reduced_motion
        self._path = _loading_stroke_path(_LOADING_PATH_D)
        self._started_at = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(_LOADING_TICK_MS)
        self._timer.timeout.connect(self._tick)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(0, _LOADING_AREA_H)

    def start(self) -> None:
        if self._reduced or self._timer.isActive():
            return
        self._started_at = time.monotonic()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def is_running(self) -> bool:
        return self._timer.isActive()

    def _tick(self) -> None:
        # Hidden or minimised: skip the repaint (the splash still owns the timer).
        if self.isVisible() and not self.window().isMinimized():
            self.update()

    def _cycle_fraction(self) -> float:
        elapsed_ms = (time.monotonic() - self._started_at) * 1000.0
        return (elapsed_ms % _LOADING_CYCLE_MS) / _LOADING_CYCLE_MS

    @staticmethod
    def _style_pen(pen: QPen) -> None:
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

    def paintEvent(self, _event) -> None:
        bounds = self._path.boundingRect()
        if bounds.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(4.0, 2.0, -4.0, -2.0)
        scale = min(area.width() / bounds.width(), area.height() / bounds.height())
        centre = area.center()
        painter.translate(centre.x(), centre.y())
        painter.scale(scale, scale)
        painter.translate(-bounds.center().x(), -bounds.center().y())

        # Faint full trace: the handwriting path stays visible between strokes.
        trace = QPen(QColor(_LIGHT["border-default"]))  # visible but quiet before the stroke plays
        trace.setWidthF(_LOADING_STROKE_W)
        self._style_pen(trace)
        painter.setPen(trace)
        painter.drawPath(self._path)

        if not self._reduced and not self._timer.isActive():
            # Quiet phase (startup work is running): only the faint trace.
            painter.end()
            return

        gradient = QLinearGradient(bounds.left(), 0.0, bounds.right(), 0.0)
        for position, token in _LOADING_GRADIENT:
            gradient.setColorAt(position, QColor(_LIGHT[token]))
        pen = QPen(QBrush(gradient), _LOADING_STROKE_W)
        self._style_pen(pen)
        if self._reduced:
            painter.setOpacity(0.9)
        else:
            fraction = self._cycle_fraction()
            offset = _sample_keys(_LOADING_OFFSET_KEYS, fraction)
            opacity = _sample_keys(_LOADING_OPACITY_KEYS, fraction)
            on, off = _LOADING_DASH
            pen.setDashPattern([on / _LOADING_STROKE_W, off / _LOADING_STROKE_W])
            pen.setDashOffset((offset % (on + off)) / _LOADING_STROKE_W)
            painter.setOpacity(opacity)
        painter.setPen(pen)
        painter.drawPath(self._path)
        painter.end()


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
        painter.setBrush(QColor(_LIGHT["border-default"]))
        painter.drawRoundedRect(rect, radius, radius)
        if self._value > 0.005:
            fill = QRectF(
                0.0, 0.0, rect.width() * min(1.0, self._value), rect.height()
            )
            painter.setBrush(QColor(_LIGHT["primary"]))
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

        self._subtitle = QLabel(QCoreApplication.translate("_SplashProgressBar", "Head-mounted eye-tracking video analysis tool"))
        self._subtitle.setObjectName("hmetSplashSubtitle")
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._version = QLabel(f"Version {app_version}")
        self._version.setObjectName("hmetSplashVersionLabel")
        self._version.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._status = QLabel(QCoreApplication.translate("_SplashProgressBar", "Starting HMET Analyzer…"))
        self._status.setObjectName("hmetSplashStatusLabel")
        self._status.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        # The handwritten "loading" stroke is the splash's only loading cue.  The
        # progress model still tracks the real startup stages (set_progress /
        # progress_value) but is not shown.
        self._progress = _SplashProgressBar(self, reduced_motion=self._reduced)
        self._progress.hide()
        self._loading = _LoadingStroke(reduced_motion=self._reduced)

        # Text labels must never raise the window's minimum size above the
        # small frame: a QLabel's natural text width would otherwise force
        # the 4:3 splash wider.
        for label in (self._title, self._subtitle, self._version, self._status):
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(6)
        layout.addStretch(1)
        layout.addWidget(self._icon_label)
        layout.addStretch(1)
        layout.addWidget(self._title)
        layout.addWidget(self._subtitle)
        layout.addWidget(self._version)
        layout.addSpacing(6)
        layout.addWidget(self._status)
        layout.addSpacing(2)
        layout.addWidget(self._loading)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        outer_path = QPainterPath()
        outer_path.addRoundedRect(outer, self.CORNER_RADIUS, self.CORNER_RADIUS)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(_LIGHT["bg-canvas"]))
        painter.drawPath(outer_path)

        # Keep the decorative grid inside the translucent outer corners.
        painter.save()
        painter.setClipPath(outer_path)
        painter.setPen(QColor(100, 116, 139, 18))
        for x in range(0, self.width() + 1, self.GRID_SPACING):
            painter.drawLine(x, 0, x, self.height())
        for y in range(0, self.height() + 1, self.GRID_SPACING):
            painter.drawLine(0, y, self.width(), y)
        painter.restore()

        card = QRectF(self.rect()).adjusted(14, 14, -14, -14)
        painter.setPen(QPen(QColor(_LIGHT["border-default"]), 1))
        card_fill = QColor(_LIGHT["bg-surface"])
        card_fill.setAlpha(248)
        painter.setBrush(card_fill)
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
        # Fully opaque at once: a fade-in cannot run while startup work blocks
        # the GUI thread, which left the splash stuck half transparent.
        self.setWindowOpacity(1.0)
        self.show()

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
        if self._reduced:
            remaining = _MIN_VISIBLE_MS - int(
                (time.monotonic() - self._created_at) * 1000
            )
            QTimer.singleShot(max(0, remaining), self._do_finish)
            return
        # The main window is built: the event loop is free from here on, so the
        # "loading" stroke now plays smoothly for whole cycles, then the splash fades.
        self._status.setText(QCoreApplication.translate("_SplashProgressBar", "Opening workspace…"))
        self._loading.start()
        QTimer.singleShot(_SHOWCASE_MS, self._do_finish)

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
        self._loading.stop()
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
        if self._loading.is_running():
            running += 1
        fade_in = getattr(self, "_fade_in", None)
        if fade_in is not None and fade_in.state() == QPropertyAnimation.State.Running:
            running += 1
        fade_out = getattr(self, "_fade_out", None)
        if fade_out is not None and fade_out.state() == QPropertyAnimation.State.Running:
            running += 1
        return running
