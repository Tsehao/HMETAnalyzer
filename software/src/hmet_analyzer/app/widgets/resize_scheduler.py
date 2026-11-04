"""Shared scheduling and paint-quality helpers for interactive Qt resizing.

Resize events can arrive faster than expensive page geometry calculations can
finish.  This module coalesces those calculations while still updating during
the drag, then runs one final pass after the window settles.  It also exposes a
short-lived application-wide resize state so image canvases can use fast
sampling during the drag and restore smooth sampling immediately afterward.
"""

from __future__ import annotations

from collections.abc import Callable
from weakref import WeakSet, ref

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication, QWidget


class InteractiveResizeState(QObject):
    """Track interactive resizing and repaint registered canvases on settle."""

    SETTLE_DELAY_MS = 110

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._active = False
        self._widgets: WeakSet[QWidget] = WeakSet()
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(self.SETTLE_DELAY_MS)
        self._settle_timer.timeout.connect(self._finish_resize)

    @property
    def active(self) -> bool:
        return self._active

    def register(self, widget: QWidget) -> None:
        self._widgets.add(widget)

    def mark_active(self, settle_delay_ms: int | None = None) -> None:
        self._active = True
        delay = self.SETTLE_DELAY_MS if settle_delay_ms is None else max(1, int(settle_delay_ms))
        self._settle_timer.start(delay)

    def _finish_resize(self) -> None:
        if not self._active:
            return
        self._active = False
        for widget in tuple(self._widgets):
            try:
                if widget.isVisible():
                    widget.update()
            except RuntimeError:
                # A QWidget wrapper may outlive its C++ instance briefly.
                continue


def resize_activity() -> InteractiveResizeState | None:
    """Return the application-owned shared resize state, if Qt is running."""

    app = QApplication.instance()
    if app is None:
        return None
    attribute = "_hmet_interactive_resize_state"
    state = getattr(app, attribute, None)
    if state is None:
        state = InteractiveResizeState(app)
        setattr(app, attribute, state)
    return state


def register_resize_sensitive_widget(widget: QWidget) -> None:
    state = resize_activity()
    if state is not None:
        state.register(widget)


def is_interactive_resize_active() -> bool:
    state = resize_activity()
    return bool(state is not None and state.active)


class _ResizeUpdateCoordinator(QObject):
    """One application-wide pair of timers that batches all page callbacks."""

    FRAME_INTERVAL_MS = 16
    SETTLE_DELAY_MS = InteractiveResizeState.SETTLE_DELAY_MS

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._owners: dict[int, tuple[object, bool]] = {}
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setInterval(self.FRAME_INTERVAL_MS)
        self._frame_timer.timeout.connect(self._run_pending)
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(self.SETTLE_DELAY_MS)
        self._settle_timer.timeout.connect(self.flush)

    def register(self, key: int, owner: QObject, skip_when_hidden: bool) -> None:
        self._owners[key] = (ref(owner), bool(skip_when_hidden))

    def request(self, key: int, callback: Callable[[], None]) -> None:
        state = resize_activity()
        if state is not None:
            state.mark_active(self.SETTLE_DELAY_MS)
        self._callbacks[key] = callback
        self._settle_timer.start()
        if not self._frame_timer.isActive():
            self._frame_timer.start()

    def cancel(self, key: int) -> None:
        self._owners.pop(key, None)
        self._callbacks.pop(key, None)
        if not self._callbacks:
            self._frame_timer.stop()
            self._settle_timer.stop()

    def flush(self) -> None:
        """Run the current application-wide batch now."""

        self._settle_timer.stop()
        self._frame_timer.stop()
        self._run_pending()

    def _run_pending(self) -> None:
        if not self._callbacks:
            return
        callbacks = tuple(self._callbacks.items())
        self._callbacks.clear()
        for key, callback in callbacks:
            owner_state = self._owners.get(key)
            if owner_state is None:
                continue
            owner_ref, skip_when_hidden = owner_state
            owner = owner_ref()
            if owner is None:
                continue
            if skip_when_hidden and isinstance(owner, QWidget):
                try:
                    if not owner.isVisible():
                        continue
                except RuntimeError:
                    continue
            try:
                callback()
            except RuntimeError:
                # A queued callback can race QObject teardown during shutdown.
                continue
        if self._callbacks and not self._frame_timer.isActive():
            self._frame_timer.start()


def _resize_coordinator() -> _ResizeUpdateCoordinator | None:
    app = QApplication.instance()
    if app is None:
        return None
    attribute = "_hmet_resize_update_coordinator"
    coordinator = getattr(app, attribute, None)
    if coordinator is None:
        coordinator = _ResizeUpdateCoordinator(app)
        setattr(app, attribute, coordinator)
    return coordinator


class ResizeUpdateScheduler(QObject):
    """A page-owned handle into the one application-wide resize batch."""

    def __init__(
        self,
        parent: QObject,
        callback: Callable[[], None],
        *,
        skip_when_hidden: bool = True,
    ) -> None:
        super().__init__(parent)
        # Timers are centralized so MainWindow, active pages, recording lists,
        # and paint surfaces requested in the same resize event share a frame.
        self._callback = callback
        self._key = id(self)
        self._skip_when_hidden = bool(skip_when_hidden)
        self._coordinator = _resize_coordinator()
        if self._coordinator is not None:
            self._coordinator.register(self._key, parent, self._skip_when_hidden)
        # Wrap the callback instead of connecting a Python method with an
        # optional positional signature directly to QObject.destroyed.  Some
        # PySide builds try to resolve the method as a Qt slot and report
        # ``Slot 'ResizeUpdateScheduler::' not found`` during widget teardown.
        parent.destroyed.connect(lambda *_args: self.cancel())

    def request(self) -> None:
        if self._coordinator is not None:
            parent = self.parent()
            if (
                self._skip_when_hidden
                and isinstance(parent, QWidget)
                and not parent.isVisible()
            ):
                return
            self._coordinator.request(self._key, self._callback)

    def flush(self) -> None:
        if self._coordinator is not None:
            self._coordinator.flush()

    def cancel(self, *_args: object) -> None:
        if self._coordinator is not None:
            self._coordinator.cancel(self._key)
