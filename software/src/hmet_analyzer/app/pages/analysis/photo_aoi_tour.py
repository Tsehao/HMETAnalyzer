"""A spotlight tour drawn inside a Qt Widgets dialog (the Photo AOI dialog).

The shell's tour layer (GuideOverlay.qml) covers the main window only, and the
Photo AOI dialog is a separate window-modal Widgets window above it. This
overlay shows the same kind of tour inside the dialog: a dim with a cut-out
around the step's widget and the main tour's controls (Previous, n / N, Next or
Done, "Don't show again on this page"). The dialog is small, so the text and
the controls sit together in one card next to the target instead of spreading
over the window. Colours and wording follow GuideOverlay.qml; the button labels
reuse its translations.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.viewmodels.guide.model import GUIDE_TR_CONTEXT, FlatGuideStep, PageGuide

# GuideOverlay.qml / SpotlightHint.qml colours (on-dark text over the tour dim).
_DIM = QColor(15, 23, 42, 204)
_RING = QColor("#E7EBF1")
_HOLE_PADDING = 6
_HOLE_RADIUS = 10.0
_EDGE = 20  # margin to the dialog edge
_GAP = 16  # space between the cut-out and the text
_CARD_MAX_WIDTH = 440
_OVERLAY_TR_CONTEXT = "GuideOverlay"  # the QML file's qsTr context: same translations

_STYLE = """
QWidget#photoTour { background: transparent; }
QFrame#photoTourText {
    background: #1E293B; border: 1px solid rgba(231, 235, 241, 46); border-radius: 12px;
}
QLabel#photoTourStage { color: #C9D1DB; font-size: 12px; font-weight: 600; }
QLabel#photoTourTitle { color: #E7EBF1; font-size: 16px; font-weight: 600; }
QLabel#photoTourBody { color: #BAC2CE; font-size: 13px; }
QLabel#photoTourCount { color: #BAC2CE; font-size: 12px; font-weight: 500; }
QPushButton#photoTourPrevious, QPushButton#photoTourNext {
    min-height: 28px; max-height: 28px; min-width: 76px;
    border-radius: 8px; font-size: 13px; font-weight: 600; padding: 0 12px;
}
QPushButton#photoTourPrevious {
    background: transparent; color: #E7EBF1; border: 1px solid rgba(231, 235, 241, 120);
}
QPushButton#photoTourPrevious:hover { background: rgba(231, 235, 241, 30); }
QPushButton#photoTourPrevious:disabled { color: rgba(231, 235, 241, 90); border-color: rgba(231, 235, 241, 50); }
QPushButton#photoTourNext { background: #E7EBF1; color: #0F172A; border: none; }
QPushButton#photoTourNext:hover { background: #FFFFFF; }
QPushButton#photoTourNext:pressed { background: #D5DBE4; }
QCheckBox#photoTourDontShow { color: #AEB6C2; font-size: 12px; spacing: 6px; }
"""


def _tr_guide(text: str) -> str:
    return QCoreApplication.translate(GUIDE_TR_CONTEXT, text) if text else ""


def _tr_overlay(text: str) -> str:
    return QCoreApplication.translate(_OVERLAY_TR_CONTEXT, text)


class DialogTour(QWidget):
    """Tour overlay over ``host``; ``resolve(anchor)`` returns the step's widget or None."""

    #: page key, "don't show again" ticked
    finished = Signal(str, bool)

    def __init__(self, host: QWidget, resolve: Callable[[str], QWidget | None]) -> None:
        super().__init__(host)
        self.setObjectName("photoTour")
        self.setStyleSheet(_STYLE)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._host = host
        self._resolve = resolve
        self._guide: PageGuide | None = None
        self._steps: tuple[FlatGuideStep, ...] = ()
        self._index = 0
        self._hole = QRect()

        self._text = QFrame(self)
        self._text.setObjectName("photoTourText")
        text_layout = QVBoxLayout(self._text)
        text_layout.setContentsMargins(14, 12, 14, 14)
        text_layout.setSpacing(6)
        self._stage = QLabel()
        self._stage.setObjectName("photoTourStage")
        self._title = QLabel()
        self._title.setObjectName("photoTourTitle")
        self._body = QLabel()
        self._body.setObjectName("photoTourBody")
        for label in (self._stage, self._title, self._body):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            text_layout.addWidget(label)

        nav = QHBoxLayout()
        nav.setContentsMargins(0, 8, 0, 0)
        nav.setSpacing(8)
        self._previous = QPushButton()
        self._previous.setObjectName("photoTourPrevious")
        self._previous.setAutoDefault(False)
        self._previous.clicked.connect(self.previous)
        self._count = QLabel()
        self._count.setObjectName("photoTourCount")
        self._count.setFixedWidth(44)
        self._count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next = QPushButton()
        self._next.setObjectName("photoTourNext")
        self._next.setAutoDefault(False)
        self._next.clicked.connect(self._next_or_finish)
        # [Don't show again]      [Previous] n / N [Next | Done]
        self._dont_show = QCheckBox()
        self._dont_show.setObjectName("photoTourDontShow")
        nav.addWidget(self._dont_show)
        nav.addStretch(1)
        nav.addWidget(self._previous)
        nav.addWidget(self._count)
        nav.addWidget(self._next)
        text_layout.addLayout(nav)

        host.installEventFilter(self)
        self.hide()

    # -- state ------------------------------------------------------------
    @property
    def page_key(self) -> str:
        return self._guide.page_key if self._guide is not None else ""

    @property
    def step_index(self) -> int:
        return self._index

    @property
    def step_count(self) -> int:
        return len(self._steps)

    def is_active(self) -> bool:
        return self._guide is not None and self.isVisible()

    def start(self, guide: PageGuide) -> None:
        self._guide = guide
        self._steps = guide.flat_steps()
        self._index = 0
        self._dont_show.setChecked(False)
        self._retranslate_static()
        self.setGeometry(self._host.rect())
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._show_step()

    def stop(self) -> None:
        """Close without reporting (the dialog is closing)."""
        self._guide = None
        self.hide()

    def finish(self, dont_show_again: bool | None = None) -> None:
        if self._guide is None:
            return
        key = self._guide.page_key
        flag = self._dont_show.isChecked() if dont_show_again is None else bool(dont_show_again)
        self._guide = None
        self.hide()
        self.finished.emit(key, flag)

    def next(self) -> None:
        if self._guide is not None and self._index + 1 < len(self._steps):
            self._index += 1
            self._show_step()

    def previous(self) -> None:
        if self._guide is not None and self._index > 0:
            self._index -= 1
            self._show_step()

    def _next_or_finish(self) -> None:
        if self._index + 1 >= len(self._steps):
            self.finish()
        else:
            self.next()

    # -- text -------------------------------------------------------------
    def _retranslate_static(self) -> None:
        self._previous.setText(_tr_overlay("Previous"))
        self._dont_show.setText(_tr_overlay("Don't show again on this page"))

    def _show_step(self) -> None:
        if not self._steps:
            return
        flat = self._steps[self._index]
        if flat.stage_index >= 0:
            # Same text as the shell tour (GuideController.stageLabel).
            self._stage.setText(
                QCoreApplication.translate("Guide", "Stage %1 of %2 · %3")
                .replace("%1", str(flat.stage_index + 1))
                .replace("%2", str(flat.stage_count))
                .replace("%3", _tr_guide(flat.stage_title))
            )
            self._stage.show()
        else:
            self._stage.hide()
        self._title.setText(_tr_guide(flat.step.title))
        self._body.setText(_tr_guide(flat.step.body))
        last = self._index + 1 >= len(self._steps)
        self._next.setText(_tr_overlay("Done") if last else _tr_overlay("Next"))
        self._previous.setEnabled(self._index > 0)
        self._count.setText(f"{self._index + 1} / {len(self._steps)}")
        self._relayout()

    # -- geometry ---------------------------------------------------------
    def _target_widget(self) -> QWidget | None:
        if not self._steps:
            return None
        anchor = self._steps[self._index].step.anchor
        if not anchor:
            return None
        widget = self._resolve(anchor)
        if widget is None or not widget.isVisible() or widget.width() <= 0 or widget.height() <= 0:
            return None
        return widget

    def _relayout(self) -> None:
        if self._guide is None:
            return
        self.setGeometry(self._host.rect())
        bounds = self.rect()
        target = self._target_widget()
        hole = QRect()
        if target is not None:
            top_left = target.mapTo(self._host, QPoint(0, 0))
            hole = QRect(top_left, target.size()).adjusted(
                -_HOLE_PADDING, -_HOLE_PADDING, _HOLE_PADDING, _HOLE_PADDING
            ).intersected(bounds.adjusted(2, 2, -2, -2))
        self._hole = hole

        width = max(240, min(_CARD_MAX_WIDTH, bounds.width() - 2 * _EDGE))
        layout = self._text.layout()
        height = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else self._text.sizeHint().height()
        height = max(height, self._text.minimumSizeHint().height())
        room_top, room_bottom = _EDGE, bounds.height() - _EDGE
        if hole.isEmpty():
            x = (bounds.width() - width) // 2
            y = room_top + max(0, (room_bottom - room_top - height) // 2)
        else:
            # Beside the target where it fits: below, above, then the side with
            # more room; a target filling the window (the photo canvas) gets the
            # card over its lower part.
            x = hole.center().x() - width // 2
            below = room_bottom - (hole.bottom() + _GAP)
            above = (hole.top() - _GAP) - room_top
            if below >= height:
                y = hole.bottom() + _GAP
            elif above >= height:
                y = hole.top() - _GAP - height
            else:
                right = bounds.width() - _EDGE - (hole.right() + _GAP)
                left = (hole.left() - _GAP) - _EDGE
                y = hole.center().y() - height // 2
                if right >= width:
                    x = hole.right() + _GAP
                elif left >= width:
                    x = hole.left() - _GAP - width
                else:
                    y = hole.bottom() - _GAP - height
        x = max(_EDGE, min(bounds.width() - _EDGE - width, x))
        y = max(room_top, min(room_bottom - height, y))
        self._text.setGeometry(int(x), int(y), width, height)
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        # A dialog collected by Python can still deliver an event while it is torn
        # down, after this object's attributes are gone.
        host = getattr(self, "_host", None)
        if host is not None and watched is host and event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            if getattr(self, "_guide", None) is not None:
                self._relayout()
        return super().eventFilter(watched, event)

    def relayout(self) -> None:
        """Follow the target after the dialog moved or its content changed."""
        self._relayout()

    # -- painting and input -------------------------------------------------
    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRect(QRectF(self.rect()))
        if not self._hole.isEmpty():
            hole = QPainterPath()
            hole.addRoundedRect(QRectF(self._hole), _HOLE_RADIUS, _HOLE_RADIUS)
            path = path.subtracted(hole)
        painter.fillPath(path, _DIM)
        if not self._hole.isEmpty():
            painter.setPen(QPen(_RING, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self._hole).adjusted(1, 1, -1, -1), _HOLE_RADIUS, _HOLE_RADIUS)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        event.accept()  # the dialog underneath takes no clicks while the tour is up

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt override
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.finish()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._next_or_finish()
        elif key == Qt.Key.Key_Left:
            self.previous()
        else:
            super().keyPressEvent(event)
            return
        event.accept()
