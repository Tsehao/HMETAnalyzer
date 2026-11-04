"""Animated HMET and Analyzer typography widget for the Welcome page."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QElapsedTimer, QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter
from PySide6.QtWidgets import QWidget


class HMETBrandWidget(QWidget):
    """Animate 'HMET' and 'Analyzer.' sliding from the left of the glasses into position with motion trails."""

    LINE1 = "HMET"
    LINE2 = "Analyzer."
    LETTERS = LINE1
    DURATION_MS = 950
    TRAIL_FADE_MS = 250
    TOTAL_DURATION_MS = 1200
    TRAIL_ALPHAS = (0.30, 0.18, 0.09, 0.03)

    DESIGN_WIDTH = 1440.0
    DESIGN_HEIGHT = 900.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hmetBrandWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.letter_progress = (0.0, 0.0, 0.0, 0.0)
        self.master_progress = 0.0
        self.trail_opacity = 1.0
        self.has_played = False
        self._elapsed_before_resume = 0
        self._clock = QElapsedTimer()
        self.easing_curve = QEasingCurve(QEasingCurve.Type.OutQuart)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._advance)
        self.animation = self.timer

    def start(self) -> None:
        if self.has_played or self.timer.isActive():
            return
        self._clock.start()
        self.timer.start()

    def finish_immediately(self) -> None:
        self.timer.stop()
        self._elapsed_before_resume = self.TOTAL_DURATION_MS
        self.master_progress = 1.0
        self.letter_progress = (1.0, 1.0, 1.0, 1.0)
        self.trail_opacity = 0.0
        self.has_played = True
        self.update()

    def _advance(self) -> None:
        elapsed = self._elapsed_before_resume + self._clock.elapsed()
        self._set_master_progress(min(1.0, elapsed / self.DURATION_MS))
        if elapsed <= self.DURATION_MS:
            self.trail_opacity = 1.0
        else:
            self.trail_opacity = max(
                0.0,
                1.0 - (elapsed - self.DURATION_MS) / self.TRAIL_FADE_MS,
            )
        if elapsed >= self.TOTAL_DURATION_MS:
            self._on_finished()
        self.update()

    def _set_master_progress(self, value: float) -> None:
        self.master_progress = max(0.0, min(1.0, float(value)))
        self.letter_progress = (self.master_progress,) * len(self.LETTERS)

    def _on_finished(self) -> None:
        self.timer.stop()
        self.master_progress = 1.0
        self.letter_progress = (1.0, 1.0, 1.0, 1.0)
        self.trail_opacity = 0.0
        self.has_played = True

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        if self.timer.isActive():
            self._elapsed_before_resume += self._clock.elapsed()
            self.timer.stop()
        super().hideEvent(event)

    def _font(self) -> QFont:
        font = QFont("sans-serif")
        font.setStyleHint(QFont.StyleHint.SansSerif)
        font.setWeight(QFont.Weight.ExtraBold)
        font.setPixelSize(max(1, round(self.height() * 0.14)))
        return font

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        if self.width() <= 0 or self.height() <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.save()
        # Same uniform fit as WelcomeBackground (min of the X/Y scales,
        # canvas centered) so the typography keeps its proportions and stays
        # registered with the background artwork at any window shape.
        scale = min(
            self.width() / self.DESIGN_WIDTH,
            self.height() / self.DESIGN_HEIGHT,
        )
        painter.translate(
            (self.width() - self.DESIGN_WIDTH * scale) / 2.0,
            (self.height() - self.DESIGN_HEIGHT * scale) / 2.0,
        )
        painter.scale(scale, scale)

        font = self._font()
        painter.setFont(font)
        metrics = QFontMetricsF(font)

        # Page1 hero layers start at x=83.  The glasses image begins at x=642,
        # leaving the animated title entirely in the left content column.
        start_x = 610.0

        # Animate Line 1: "HMET"
        self._paint_animated_line(
            painter=painter,
            text=self.LINE1,
            target_x=83.0,
            baseline_y=237.0,
            start_x=start_x,
            metrics=metrics,
            stagger_step=0.06,
            default_color=QColor("#18181B"),
        )

        # Animate Line 2: "Analyzer."
        self._paint_animated_line(
            painter=painter,
            text=self.LINE2,
            target_x=83.0,
            baseline_y=329.0,
            start_x=start_x,
            metrics=metrics,
            stagger_step=0.035,
            default_color=QColor("#18181B"),
            accent_last_char=QColor("#FF5E41"),
        )

        painter.restore()

    def _paint_animated_line(
        self,
        painter: QPainter,
        text: str,
        target_x: float,
        baseline_y: float,
        start_x: float,
        metrics: QFontMetricsF,
        stagger_step: float,
        default_color: QColor,
        accent_last_char: QColor | None = None,
    ) -> None:
        resting_positions = []
        cursor = target_x
        for char in text:
            resting_positions.append(cursor)
            cursor += metrics.horizontalAdvance(char)

        total_chars = len(text)
        for i, char in enumerate(text):
            resting_x = resting_positions[i]
            # Staggered progress for this letter
            stagger = (i / total_chars) * 0.28
            letter_p = min(1.0, max(0.0, (self.master_progress - stagger) / (1.0 - stagger)))
            eased = self.easing_curve.valueForProgress(letter_p)

            current_x = start_x + (resting_x - start_x) * eased

            char_color = (
                accent_last_char
                if (accent_last_char and i == total_chars - 1)
                else default_color
            )

            # Draw speed motion trails behind the letter if moving
            if self.trail_opacity > 0.0 and eased < 0.99:
                motion_factor = (1.0 - eased) * self.trail_opacity
                trail_step = max(8.0, metrics.height() * 0.08) * (1.0 - eased)
                for t_idx, alpha in enumerate(self.TRAIL_ALPHAS, start=1):
                    trail_alpha = int(255.0 * alpha * motion_factor)
                    trail_color = QColor(char_color.red(), char_color.green(), char_color.blue(), trail_alpha)
                    painter.setPen(trail_color)
                    painter.drawText(QPointF(current_x + trail_step * t_idx, baseline_y), char)

            # Draw current letter
            painter.setPen(char_color)
            if accent_last_char is not None and i == total_chars - 1:
                # Penpot's accent period is a small circular mark.  Drawing
                # the glyph through the fallback font produces a square block
                # on systems without the Penpot font, so keep its shape
                # explicit while retaining the measured text advance.
                dot_diameter = metrics.height() * 0.17
                painter.setBrush(char_color)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(
                    QRectF(
                        current_x,
                        baseline_y - dot_diameter * 0.78,
                        dot_diameter,
                        dot_diameter,
                    )
                )
                painter.setBrush(Qt.BrushStyle.NoBrush)
            else:
                painter.drawText(QPointF(current_x, baseline_y), char)
