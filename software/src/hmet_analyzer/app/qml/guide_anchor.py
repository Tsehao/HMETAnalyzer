"""Spotlight anchors: named QML items the onboarding tour can point at.

Pages declare ``GuideTarget { key: "sync.records"; target: recordList }``
(``import HmetItems``).  Every page lives in its own QQuickWidget with its own
engine, so anchors register in this process-wide registry rather than through
an engine context property; the guide controller looks them up by key.
"""

from __future__ import annotations

from PySide6.QtCore import Property, QObject, QPointF, QRectF, Signal
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QApplication, QWidget


class GuideAnchorRegistry(QObject):
    """key -> registered GuideTargets.

    One QML page can be hosted more than once (e.g. OverviewPage under both the
    project and the analysis workspace, sharing a view-model), so a key may have
    several registrations.  Lookups return the newest one that is on screen.
    """

    changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._anchors: dict[str, list[GuideTarget]] = {}
        self._hosts: dict[int, QWidget] = {}

    def register(self, key: str, anchor: "GuideTarget") -> None:
        if not key:
            return
        entries = self._anchors.setdefault(key, [])
        if anchor in entries:
            entries.remove(anchor)
        entries.append(anchor)
        self.changed.emit(key)

    def unregister(self, key: str, anchor: "GuideTarget") -> None:
        entries = self._anchors.get(key)
        if entries and anchor in entries:
            entries.remove(anchor)
            if not entries:
                del self._anchors[key]
            self.changed.emit(key)

    def _host_widget(self, window: QQuickWindow) -> QWidget | None:
        """The QQuickWidget rendering ``window`` (pages draw into an offscreen window)."""
        host = self._hosts.get(id(window))
        try:
            if host is not None and host.quickWindow() is window:
                return host
        except RuntimeError:
            pass
        self._hosts.pop(id(window), None)
        for widget in QApplication.allWidgets():
            if isinstance(widget, QQuickWidget) and widget.quickWindow() is window:
                self._hosts[id(window)] = widget
                return widget
        return None

    def _on_screen(self, item: QQuickItem) -> bool:
        if not item.isVisible() or item.width() <= 0 or item.height() <= 0:
            return False
        window = item.window()
        if window is None:
            return False
        host = self._host_widget(window)
        if host is not None:
            # Hidden stack pages keep their old size; only the shown one counts.
            return host.isVisible()
        return window.isVisible()

    def global_rect(self, key: str) -> QRectF | None:
        """The on-screen anchor's rectangle in global coordinates, or None."""
        for anchor in reversed(list(self._anchors.get(key, ()))):
            try:
                item = anchor.resolved_item()
                if item is None or not self._on_screen(item):
                    continue
                top_left = item.mapToGlobal(QPointF(0.0, 0.0))
                return QRectF(top_left.x(), top_left.y(), item.width(), item.height())
            except RuntimeError:  # the C++ item was already deleted
                self.unregister(key, anchor)
        return None

    def reveal(self, key: str) -> bool:
        """Scroll the on-screen anchor for ``key`` into view; True if something scrolled."""
        for anchor in reversed(list(self._anchors.get(key, ()))):
            try:
                item = anchor.resolved_item()
                if item is None or not self._on_screen(item):
                    continue
                return _scroll_into_view(item)
            except RuntimeError:
                self.unregister(key, anchor)
        return False

    def keys(self) -> tuple[str, ...]:
        return tuple(self._anchors)


def _scroll_into_view(item: QQuickItem) -> bool:
    """Centre ``item`` vertically in its nearest Flickable (a page body that scrolls)."""
    flick = item.parentItem()
    while flick is not None and not flick.inherits("QQuickFlickable"):
        flick = flick.parentItem()
    if flick is None:
        return False
    content = flick.property("contentItem")
    if content is None:
        return False
    top = item.mapToItem(content, QPointF(0.0, 0.0)).y()
    view_h = flick.height()
    max_y = max(0.0, float(flick.property("contentHeight") or 0.0) - view_h)
    wanted = min(max_y, max(0.0, top - (view_h - item.height()) / 2.0))
    if abs(wanted - float(flick.property("contentY") or 0.0)) < 1.0:
        return False
    flick.setProperty("contentY", wanted)
    return True


_REGISTRY: GuideAnchorRegistry | None = None


def anchor_registry() -> GuideAnchorRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = GuideAnchorRegistry()
    return _REGISTRY


class GuideTarget(QQuickItem):
    """Non-visual marker naming an item for the tour; ``target`` defaults to the parent."""

    keyChanged = Signal()
    targetChanged = Signal()

    def __init__(self, parent: QQuickItem | None = None) -> None:
        super().__init__(parent)
        self._key = ""
        self._target: QQuickItem | None = None
        self._complete = False
        self.destroyed.connect(self._drop)

    def _get_key(self) -> str:
        return self._key

    def _set_key(self, value: str) -> None:
        value = str(value or "")
        if value == self._key:
            return
        if self._complete and self._key:
            anchor_registry().unregister(self._key, self)
        self._key = value
        if self._complete and value:
            anchor_registry().register(value, self)
        self.keyChanged.emit()

    key = Property(str, _get_key, _set_key, notify=keyChanged)

    def _get_target(self) -> QQuickItem | None:
        return self._target

    def _set_target(self, value: QQuickItem | None) -> None:
        if value is self._target:
            return
        self._target = value
        self.targetChanged.emit()

    target = Property(QQuickItem, _get_target, _set_target, notify=targetChanged)

    def resolved_item(self) -> QQuickItem | None:
        return self._target if self._target is not None else self.parentItem()

    def componentComplete(self) -> None:  # noqa: N802
        super().componentComplete()
        self._complete = True
        if self._key:
            anchor_registry().register(self._key, self)

    def _drop(self, *_args: object) -> None:
        if self._key and _REGISTRY is not None:
            _REGISTRY.unregister(self._key, self)
