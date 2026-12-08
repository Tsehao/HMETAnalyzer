"""Page enter motion for QML page hosts (motion spec A4, audit item M1).

Pages live in QStackedWidgets, so the old page disappears at once; only the
new page moves.  On a navigation show its root item fades in (180 ms) and
slides 8 px into place (240 ms, ``ease-expand``):

- further down the sidebar: from below; further up: from above
- between the three Epoch pages (also switched with the pill tabs): from the
  side the pill travels to
- pages outside the sidebar order (Settings, Welcome, project picker): fade only

No motion for the first page after launch or a window restore (spontaneous
show), and reduced motion keeps only a short fade.  Hosts call
:func:`play_enter` from ``showEvent`` and :func:`reset` from ``hideEvent``.
The app turns this on with :func:`set_enabled`; tests and tools that build
pages directly see them at rest.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QObject,
    QParallelAnimationGroup,
    QPointF,
    QPropertyAnimation,
)

from hmet_analyzer.app.qml import motion_preference
from hmet_analyzer.app.theme.generated_tokens import EASING, MOTION_MS

OFFSET_PX = 8.0
FADE_MS = 180
MOVE_MS = MOTION_MS["motion-page"]
REDUCED_FADE_MS = MOTION_MS["motion-fade-reduced"]

_enabled = False
_order: dict[int, float] = {}
_group: dict[int, str] = {}
_last_order: float | None = None
_last_group: str = ""
_shown_once = False


def set_enabled(flag: bool) -> None:
    global _enabled
    _enabled = bool(flag)


def is_enabled() -> bool:
    return _enabled


def register_page(host: QObject, order: float, group: str = "") -> None:
    """Give ``host`` its place in the sidebar order (and an optional group).

    Pages of one ``group`` that also switch with horizontal tabs enter sideways
    between each other.
    """
    _order[id(host)] = float(order)
    _group[id(host)] = group


def enter_offset(host: QObject) -> tuple[float, float]:
    """(dx, dy) the page starts at, relative to its resting place."""
    order = _order.get(id(host))
    if order is None or _last_order is None or order == _last_order:
        return (0.0, 0.0)
    sign = 1.0 if order > _last_order else -1.0
    group = _group.get(id(host), "")
    if group and group == _last_group:
        return (sign * OFFSET_PX, 0.0)
    return (0.0, sign * OFFSET_PX)


def _curve(name: str) -> QEasingCurve:
    x1, y1, x2, y2 = EASING[name]
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1.0, 1.0))
    return curve


def _note_shown(host: QObject) -> None:
    global _last_order, _last_group, _shown_once
    order = _order.get(id(host))
    if order is not None:
        _last_order = order
        _last_group = _group.get(id(host), "")
    _shown_once = True


def play_enter(host: Any, *, spontaneous: bool) -> bool:
    """Start the enter motion for ``host`` (a QQuickWidget). True if started."""
    root = host.rootObject() if hasattr(host, "rootObject") else None
    first = not _shown_once
    offset = enter_offset(host)
    _note_shown(host)
    if not _enabled or root is None or spontaneous or first:
        return False
    reset(host)

    reduced = motion_preference.effective_reduce_motion()
    dx, dy = (0.0, 0.0) if reduced else offset
    fade_ms = REDUCED_FADE_MS if reduced else FADE_MS

    group = QParallelAnimationGroup(host)
    fade = QPropertyAnimation(root, b"opacity", group)
    fade.setStartValue(0.0)
    fade.setEndValue(1.0)
    fade.setDuration(fade_ms)
    fade.setEasingCurve(_curve("ease-decelerate"))
    group.addAnimation(fade)
    for prop, start in ((b"x", dx), (b"y", dy)):
        if start == 0.0:
            continue
        slide = QPropertyAnimation(root, prop, group)
        slide.setStartValue(start)
        slide.setEndValue(0.0)
        slide.setDuration(MOVE_MS)
        slide.setEasingCurve(_curve("ease-expand"))
        group.addAnimation(slide)
    # First frame drawn already at the start values, so the page never flashes at rest.
    root.setProperty("opacity", 0.0)
    root.setProperty("x", dx)
    root.setProperty("y", dy)
    host.__dict__["_page_enter_anim"] = group
    group.start(QParallelAnimationGroup.DeletionPolicy.DeleteWhenStopped)
    group.finished.connect(lambda h=host: h.__dict__.pop("_page_enter_anim", None))
    return True


def reset(host: Any) -> None:
    """Stop a running enter motion and put the page back at rest."""
    group = host.__dict__.pop("_page_enter_anim", None)
    if group is not None:
        try:
            group.stop()
        except RuntimeError:
            pass
    root = host.rootObject() if hasattr(host, "rootObject") else None
    if root is None:
        return
    if root.property("opacity") != 1.0:
        root.setProperty("opacity", 1.0)
    if root.property("x") != 0.0:
        root.setProperty("x", 0.0)
    if root.property("y") != 0.0:
        root.setProperty("y", 0.0)


def _reset_state_for_tests() -> None:
    global _last_order, _last_group, _shown_once, _enabled
    _order.clear()
    _group.clear()
    _last_order = None
    _last_group = ""
    _shown_once = False
    _enabled = False
