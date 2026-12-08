"""HMET Analyzer startup splash screen.

Presentation layer for application startup: frameless 380x160 wide
double-concentric launch card (1/2 proportional scale of the 760x320 layout)
capped by the usable desktop area, sequential handover, and real startup
progress tracking:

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
The "loading" stroke spans the card's inner width with a graphite gradient.
It writes on and off every 2.8 s (33 ms repaint) and its timer stops when
the splash closes.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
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
    QFont,
    QFontMetrics,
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

_LIGHT = COLORS["light"]

_MIN_VISIBLE_MS = 1200  # minimum time the splash stays readable (reduced motion)
_FADE_IN_MS = 180  # kept for reference; the splash now appears fully opaque
_FADE_OUT_MS = 320
# Startup work blocks the GUI thread, so the splash stays quiet (static trace)
# while the main window is built and only then plays the "loading" stroke on a
# free event loop for this long, so it is smooth and readable.
_SHOWCASE_MS = 5000
_PROGRESS_TICK_MS = 33  # display smoothing tick
_PROGRESS_CHASE = 0.25  # per-tick approach factor towards the real target

_BASE_WIDTH = 760
_BASE_HEIGHT = 320
_PREFERRED_WIDTH = 380
_PREFERRED_HEIGHT = 160
_LOGO_SIZE = 136

# "loading" stroke geometry & timing.  Middle cursive curve stays fixed while
# the horizontal lead-in / lead-out tails dynamically extend to the widget edges.
_LOADING_CYCLE_MS = 2800  # one write-on / trail-off cycle
_LOADING_TICK_MS = 33  # repaint interval while the stroke animates
_LOADING_AREA_H = 70  # widget height in px (1.3x compact height)
_LOADING_VIEWBOX_H = 76.0  # viewBox y = 4..80
_LOADING_VIEWBOX_MIN_Y = 4.0
_LOADING_STROKE_W = 3.0  # stroke width in path units
_LOADING_OFFSET_FRAC_KEYS = ((0.0, 1.0), (0.58, 0.0), (0.78, 0.0), (1.0, -1.0))
_LOADING_OPACITY_KEYS = ((0.0, 0.85), (0.10, 1.0), (0.78, 1.0), (1.0, 0.25))
_LOADING_EASE = (0.45, 0.05, 0.35, 0.95)  # cubic-bezier used by every segment
_LOADING_GRADIENT = (  # graphite stops, as theme token names
    (0.0, "primary-border"),
    (0.30, "text-secondary"),
    (0.65, "text-primary"),
    (1.0, "text-muted"),
)
_LOADING_CORE_D = (
    "L 58 44 C 66 44, 72 16, 68 15 C 63 14, 62 44, 72 44 C 82 44, 82 28, 92 28 "
    "C 101 28, 100 44, 91 44 C 83 44, 83 28, 93 28 C 103 28, 105 44, 113 44 "
    "C 122 44, 124 28, 115 28 C 107 28, 106 44, 115 44 C 122 44, 124 34, 125 28 "
    "C 125 36, 127 44, 134 44 C 143 44, 145 28, 137 28 C 129 28, 129 44, 138 44 "
    "C 145 44, 149 14, 150 14 C 149 26, 149 44, 157 44 C 163 44, 166 30, 167 28 "
    "C 166 36, 167 44, 174 44 C 180 44, 182 29, 185 28 C 186 35, 186 44, 187 44 "
    "C 188 34, 194 27, 200 28 C 205 29, 204 44, 211 44 C 220 44, 223 28, 215 28 "
    "C 207 28, 207 44, 215 44 C 221 44, 224 34, 225 28 C 225 42, 224 60, 215 61 "
    "C 207 62, 210 50, 224 46 C 234 44, 265 44,"
)
_LOADING_PATH_D = f"M 14 44 {_LOADING_CORE_D} 306 44"

_SPLASH_ICON_PATH = (
    Path(__file__).resolve().parents[1] / "assets" / "hmet_mono_256.png"
)

_STYLESHEET = f"""
#hmetSplashScreen {{
    background-color: transparent;
    border: none;
}}
#hmetSplashTitle {{
    color: #151922;
}}
#hmetSplashSubtitle {{
    color: {_LIGHT["text-secondary"]};
    font-weight: 400;
}}
#hmetSplashVersionLabel {{
    color: {_LIGHT["text-muted"]};
    font-weight: 500;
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
        self,
        parent: QWidget | None = None,
        reduced_motion: bool = False,
        area_height: int = _LOADING_AREA_H,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("hmetSplashLoadingStroke")
        self._area_height = max(24, int(area_height))
        self.setMinimumHeight(min(24, self._area_height))
        self.setMaximumHeight(self._area_height)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._reduced = reduced_motion
        self._path = _loading_stroke_path(_LOADING_PATH_D)
        self._cached_key: tuple[int, int] | None = None
        self._cached_geom: tuple[QPainterPath, float, float] | None = None
        self._started_at = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(_LOADING_TICK_MS)
        self._timer.timeout.connect(self._tick)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(0, self._area_height)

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

    def _path_for_size(
        self, width: float, height: float
    ) -> tuple[QPainterPath, float, float]:
        key = (max(1, round(width)), max(1, round(height)))
        if self._cached_key == key and self._cached_geom is not None:
            return self._cached_geom
        vb_w = _LOADING_VIEWBOX_H * (key[0] / key[1]) if key[1] > 0 else 320.0
        min_x = 146.0 - vb_w / 2.0
        max_x = 146.0 + vb_w / 2.0
        half_stroke = _LOADING_STROKE_W / 2.0
        start_x = min(min_x + half_stroke, 54.0)
        end_x = max(max_x - half_stroke, 266.0)
        path = _loading_stroke_path(
            f"M {start_x:.2f} 44 {_LOADING_CORE_D} {end_x:.2f} 44"
        )
        self._cached_key = key
        self._cached_geom = (path, min_x, max_x)
        return self._cached_geom

    def paintEvent(self, _event) -> None:
        area = QRectF(self.rect())
        if area.width() <= 0 or area.height() <= 0:
            return
        path, min_x, max_x = self._path_for_size(area.width(), area.height())
        if path.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = area.height() / _LOADING_VIEWBOX_H
        painter.translate(-min_x * scale, -_LOADING_VIEWBOX_MIN_Y * scale)
        painter.scale(scale, scale)

        # Faint full trace: the handwriting path stays visible between strokes.
        trace = QPen(QColor(_LIGHT["border-default"]))  # visible but quiet before the stroke plays
        trace.setWidthF(_LOADING_STROKE_W)
        self._style_pen(trace)
        painter.setPen(trace)
        painter.drawPath(path)

        if not self._reduced and not self._timer.isActive():
            # Quiet phase (startup work is running): only the faint trace.
            painter.end()
            return

        gradient = QLinearGradient(min_x, 0.0, max_x, 0.0)
        for position, token in _LOADING_GRADIENT:
            gradient.setColorAt(position, QColor(_LIGHT[token]))
        pen = QPen(QBrush(gradient), _LOADING_STROKE_W)
        self._style_pen(pen)
        path_len = path.length()
        if self._reduced or path_len <= 0.0:
            painter.setOpacity(0.9)
        else:
            on = path_len
            off = path_len * 1.15
            fraction = self._cycle_fraction()
            offset = _sample_keys(_LOADING_OFFSET_FRAC_KEYS, fraction) * path_len
            opacity = _sample_keys(_LOADING_OPACITY_KEYS, fraction)
            pen.setDashPattern([on / _LOADING_STROKE_W, off / _LOADING_STROKE_W])
            pen.setDashOffset((offset % (on + off)) / _LOADING_STROKE_W)
            painter.setOpacity(opacity)
        painter.setPen(pen)
        painter.drawPath(path)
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
    """Frameless wide startup splash; ``finish()`` once the app is ready."""

    closed = Signal()  # emitted after close, before deleteLater (handover)
    GRID_SPACING = 44
    CORNER_RADIUS = 40
    INNER_CORNER_RADIUS = 30
    OUTER_INSET = 10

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

        # Wide 380x160 card (1/2 scale of the 760x320 reference grid), capped by
        # the usable desktop (width <= 65 %, height <= 70 %) so it stays crisp
        # and proportional at any screen resolution.
        screen = self.screen()
        available = screen.availableGeometry() if screen is not None else None
        if available is not None and not available.isEmpty():
            width = min(
                _PREFERRED_WIDTH,
                int(available.width() * 0.65),
                int(available.height() * 0.70) * _BASE_WIDTH // _BASE_HEIGHT,
            )
            height = width * _BASE_HEIGHT // _BASE_WIDTH
            self.resize(max(320, width), max(135, height))
        else:
            self.resize(_PREFERRED_WIDTH, _PREFERRED_HEIGHT)
        self._scale = self.width() / float(_BASE_WIDTH)

        outer_inset = max(3, round(self.OUTER_INSET * self._scale))
        inner_pad_x = max(8, round(28 * self._scale))
        inner_pad_top = max(8, round(26 * self._scale))
        inner_pad_bottom = max(6, round(20 * self._scale))
        pad_x = outer_inset + inner_pad_x
        pad_top = outer_inset + inner_pad_top
        pad_bottom = outer_inset + inner_pad_bottom
        logo_size = max(48, round(_LOGO_SIZE * self._scale))
        hero_gap = max(8, round(24 * self._scale))
        loading_h = max(24, round(_LOADING_AREA_H * self._scale))

        self._icon_label = QLabel()
        self._icon_label.setObjectName("hmetSplashIconLabel")
        self._icon_label.setFixedSize(logo_size, logo_size)
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._load_icon(logo_size)

        self._title = QLabel("HMET Analyzer")
        self._title.setObjectName("hmetSplashTitle")
        self._title.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)

        title_px = max(18, round(69 * self._scale))
        title_font = QFont()
        title_font.setFamilies(
            ["Segoe UI Variable Display", "Arial Black", "Segoe UI", "Microsoft YaHei UI"]
        )
        title_font.setWeight(QFont.Weight.ExtraBold)
        title_font.setPixelSize(title_px)
        title_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -0.03 * title_px)

        avail_title_w = max(120, self.width() - 2 * pad_x - logo_size - hero_gap)
        needed_w = QFontMetrics(title_font).horizontalAdvance("HMET Analyzer")
        if needed_w > avail_title_w:
            title_px = max(18, int(title_px * avail_title_w / needed_w))
            title_font.setPixelSize(title_px)
            title_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -0.03 * title_px)
            while (
                title_px > 18
                and QFontMetrics(title_font).horizontalAdvance("HMET Analyzer") > avail_title_w
            ):
                title_px -= 1
                title_font.setPixelSize(title_px)
                title_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -0.03 * title_px)
        self._title.setFont(title_font)

        title_fm = QFontMetrics(title_font)
        title_box_h = min(title_fm.height(), title_fm.capHeight() + title_fm.descent() + 3)
        self._title.setFixedHeight(title_box_h)

        self._subtitle = QLabel(
            QCoreApplication.translate(
                "_SplashProgressBar", "Head-mounted eye-tracking video analysis tool"
            )
        )
        self._subtitle.setObjectName("hmetSplashSubtitle")
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        sub_font = QFont(self._subtitle.font())
        sub_font.setPixelSize(max(9, round(14 * self._scale)))
        sub_font.setWeight(QFont.Weight.Normal)
        self._subtitle.setFont(sub_font)

        self._version = QLabel(f"Version {app_version}")
        self._version.setObjectName("hmetSplashVersionLabel")
        self._version.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        ver_font = QFont(self._version.font())
        ver_font.setPixelSize(max(8, round(12.5 * self._scale)))
        ver_font.setWeight(QFont.Weight.Medium)
        self._version.setFont(ver_font)

        # Hidden status/progress trackers keep external startup telemetry APIs intact
        # without showing legacy status lines on screen.
        self._status = QLabel(
            QCoreApplication.translate("_SplashProgressBar", "Starting HMET Analyzer…"),
            self,
        )
        self._status.setObjectName("hmetSplashStatusLabel")
        self._status.hide()

        self._progress = _SplashProgressBar(self, reduced_motion=self._reduced)
        self._progress.hide()
        self._loading = _LoadingStroke(
            reduced_motion=self._reduced, area_height=loading_h
        )

        # Text labels must never raise the window's minimum size above the card width.
        for label in (self._title, self._subtitle, self._version, self._status):
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        sub_h = QFontMetrics(sub_font).height()
        ver_h = QFontMetrics(ver_font).height()
        desired_gap = max(4, round(18 * self._scale))
        max_gap = max(
            3, logo_size - title_box_h - sub_h - ver_h - max(3, round(6 * self._scale))
        )

        right_col = QWidget(self)
        right_col.setFixedHeight(logo_size)
        right_layout = QVBoxLayout(right_col)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self._title)
        right_layout.addSpacing(min(desired_gap, max_gap))
        right_layout.addWidget(self._subtitle)
        right_layout.addStretch(1)
        right_layout.addWidget(self._version)

        hero_row = QHBoxLayout()
        hero_row.setContentsMargins(0, 0, 0, 0)
        hero_row.setSpacing(hero_gap)
        hero_row.addWidget(
            self._icon_label, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )
        hero_row.addWidget(right_col, 1, Qt.AlignmentFlag.AlignTop)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(pad_x, pad_top, pad_x, pad_bottom)
        layout.setSpacing(0)
        layout.addLayout(hero_row)
        layout.addStretch(1)
        layout.addWidget(self._loading)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        outer_r = self.CORNER_RADIUS * self._scale
        inset = float(max(3, round(self.OUTER_INSET * self._scale)))
        inner_r = max(4.0, outer_r - inset)

        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(20, 26, 36, 22), 1.0))
        painter.setBrush(QColor("#F2F4F7"))
        painter.drawRoundedRect(outer, outer_r, outer_r)

        card = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        painter.setPen(QPen(QColor(20, 26, 36, 26), 1.0))
        painter.setBrush(QColor(_LIGHT["bg-surface"]))
        painter.drawRoundedRect(card, inner_r, inner_r)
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
    def _load_icon(self, target_size: int = _LOGO_SIZE) -> None:
        pixmap = QPixmap(str(_SPLASH_ICON_PATH))
        if pixmap.isNull():
            fallback = application_icon_path()
            if fallback.exists():
                pixmap = QPixmap(str(fallback))
        if not pixmap.isNull():
            dpr = max(1.0, self.devicePixelRatioF())
            scaled_px = max(1, round(target_size * dpr))
            scaled = pixmap.scaled(
                scaled_px,
                scaled_px,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(dpr)
            self._icon_label.setPixmap(scaled)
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
