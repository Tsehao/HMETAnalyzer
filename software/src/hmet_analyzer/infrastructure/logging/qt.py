"""Qt-specific logging bridges used by the desktop application."""

from __future__ import annotations

import os
import time
from typing import Mapping

from PySide6.QtCore import QEvent, QMetaMethod, QObject
from PySide6.QtWidgets import QAbstractButton, QComboBox, QLineEdit

from .logger import log_event, log_signal


_IGNORED_SIGNALS = frozenset(
    {
        "destroyed",
        "objectNameChanged",
        "windowTitleChanged",
        "windowIconChanged",
        "customContextMenuRequested",
    }
)
_HIGH_FREQUENCY_MEDIA_SIGNALS = frozenset(
    {
        "frame_ready",
        "frameReady",
        "external_frame_ready",
        "thumbnail_frames_ready",
    }
)
_READINESS_SIGNALS = frozenset({"fixation_attribution_preflight_failed"})

_THROTTLED_SIGNALS = frozenset(
    {
        "frame_ready",
        "frameReady",
        "external_frame_ready",
        "thumbnail_frames_ready",
        "progress_changed",
        "progressChanged",
        "playback_state_changed",
        "playbackStateChanged",
        "sam_progress_changed",
        "fixation_attribution_progress_changed",
        "tracking_progress",
        "recompute_progress",
    }
)


def _should_log_frame_signals() -> bool:
    return os.environ.get("HMET_LOG_FRAME_SIGNALS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


class QtSignalAudit:
    """Observe public signals on selected application objects.

    The audit is deliberately attached to controllers, workspaces, and the
    router rather than every child widget. High-frequency frame/progress
    signals are sampled so a long video does not turn the diagnostic stream
    into a second data channel.
    """

    def __init__(
        self,
        components: Mapping[str, object],
        *,
        throttle_seconds: float = 0.5,
    ) -> None:
        self._connections: list[tuple[object, object]] = []
        self._last_signal_at: dict[str, float] = {}
        self._suppressed_signal_counts: dict[str, int] = {}
        self._throttle_seconds = max(float(throttle_seconds), 0.0)
        self._closed = False
        for name, component in components.items():
            self._connect_component(str(name), component)

    def suppressed_signal_counts(self) -> dict[str, int]:
        """Return a snapshot of suppressed high-frequency media signal counts."""
        return dict(self._suppressed_signal_counts)

    def _connect_component(self, component_name: str, component: object) -> None:
        meta_object = getattr(component, "metaObject", None)
        if not callable(meta_object):
            return
        try:
            meta = meta_object()
            signal_type = QMetaMethod.MethodType.Signal
            method_count = meta.methodCount()
        except Exception:
            return

        for index in range(method_count):
            try:
                method = meta.method(index)
                if method.methodType() != signal_type:
                    continue
                signature = bytes(method.methodSignature()).decode(
                    "utf-8", errors="ignore"
                )
                signal_name = signature.split("(", 1)[0]
            except Exception:
                continue
            if not signal_name or signal_name.startswith("_"):
                continue
            if signal_name in _IGNORED_SIGNALS:
                continue
            signal = getattr(component, signal_name, None)
            connect = getattr(signal, "connect", None)
            if not callable(connect):
                continue

            def on_signal(
                *args,
                _component=component_name,
                _signal=signal_name,
            ) -> None:
                self._on_signal(_component, _signal, args)

            try:
                connect(on_signal)
            except (RuntimeError, TypeError, AttributeError):
                continue
            self._connections.append((signal, on_signal))

    def _on_signal(self, component: str, signal_name: str, args: tuple[object, ...]) -> None:
        if self._closed:
            return
        key = f"{component}.{signal_name}"
        if signal_name in _HIGH_FREQUENCY_MEDIA_SIGNALS and not _should_log_frame_signals():
            self._suppressed_signal_counts[key] = (
                self._suppressed_signal_counts.get(key, 0) + 1
            )
            return
        now = time.monotonic()
        if signal_name in _THROTTLED_SIGNALS:
            previous = self._last_signal_at.get(key)
            if previous is not None and now - previous < self._throttle_seconds:
                return
            self._last_signal_at[key] = now

        level = "DEBUG"
        lowered = signal_name.lower()
        if signal_name in _READINESS_SIGNALS:
            # A readiness check that reports "not ready yet" (no AOI, no
            # recording) on every project open; it is not an error.
            level = "INFO"
        elif "error" in lowered or lowered.endswith("failed"):
            level = "ERROR"
        elif lowered in {"route_changed", "routechanged"}:
            level = "INFO"
        elif lowered.endswith("started") or lowered.endswith("completed"):
            level = "INFO"
        elif signal_name in _THROTTLED_SIGNALS:
            level = "DEBUG"
        log_signal(component, signal_name, *args, level=level)

    def close(self) -> None:
        """Disconnect all audit callbacks before an application teardown."""
        if self._closed:
            return
        self._closed = True
        for signal, callback in self._connections:
            try:
                signal.disconnect(callback)
            except (RuntimeError, TypeError, AttributeError):
                pass
        self._connections.clear()


class QtActionAudit(QObject):
    """Log low-volume user actions at the application event boundary."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Some PySide teardown/model paths can deliver a non-QEvent payload to
        # an installed global filter.  Do not pass it to Qt's typed base
        # implementation, which raises a TypeError and aborts the event loop.
        if not isinstance(event, QEvent):
            return False
        if event.type() == QEvent.Type.MouseButtonRelease:
            if isinstance(watched, QAbstractButton):
                log_event(
                    "ui.action",
                    "Button activated",
                    level="INFO",
                    action="button_click",
                    widget_class=watched.__class__.__name__,
                    object_name=watched.objectName(),
                    text=watched.text(),
                    checked=watched.isChecked(),
                )
            elif isinstance(watched, QComboBox):
                log_event(
                    "ui.action",
                    "Combo box interacted",
                    level="INFO",
                    action="combo_click",
                    widget_class=watched.__class__.__name__,
                    object_name=watched.objectName(),
                    current_index=watched.currentIndex(),
                    current_text=watched.currentText(),
                )
        elif event.type() == QEvent.Type.FocusOut and isinstance(watched, QLineEdit):
            # Record that an editable control was left, but never record its
            # contents. This gives support staff an action trail without
            # leaking project descriptions or other user-entered text.
            log_event(
                "ui.action",
                "Editable control left",
                level="DEBUG",
                action="edit_focus_out",
                widget_class=watched.__class__.__name__,
                object_name=watched.objectName(),
            )
        return super().eventFilter(watched, event)


def install_signal_audit(components: Mapping[str, object]) -> QtSignalAudit:
    """Create a signal audit for the supplied named Qt objects."""
    return QtSignalAudit(components)


def install_ui_action_audit(parent: QObject | None = None) -> QtActionAudit | None:
    """Install a global, low-volume UI action event filter if Qt is running."""
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        return None
    audit = QtActionAudit(parent)
    app.installEventFilter(audit)
    return audit


__all__ = [
    "QtActionAudit",
    "QtSignalAudit",
    "install_signal_audit",
    "install_ui_action_audit",
]
