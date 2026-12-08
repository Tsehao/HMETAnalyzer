"""QQuickWidget host for one QML page and its view-model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QUrl
from PySide6.QtGui import QColor, QHideEvent, QKeyEvent, QShowEvent, QWindow
from PySide6.QtQml import QQmlEngine
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from hmet_analyzer.app.i18n.runtime import language_notifier, refresh_text_properties
from hmet_analyzer.app.qml import page_motion
from hmet_analyzer.app.qml.engine import QML_DIR, configure_engine
from hmet_analyzer.infrastructure.logging.logger import log_event

QML_PAGES_DIR = QML_DIR / "pages"
_CANVAS_COLOR = QColor("#F6F7F9")
_TEXT_INPUT_WIDGETS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


class QmlPageHost(QQuickWidget):
    """Hosts one QML page and forwards Python setter/signal access to its VM."""

    def __init__(
        self,
        engine: QQmlEngine | None,
        qml_path: Path | str,
        view_model: Any,
        parent: QWidget | None = None,
    ) -> None:
        if engine is None:
            super().__init__(parent)
            configure_engine(self.engine())
        else:
            super().__init__(engine, parent)
        self.vm = view_model
        self._key_filter_app: QObject | None = None
        self.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.setClearColor(_CANVAS_COLOR)
        hold = getattr(view_model, "hold_notifies_while_hidden", None)
        if callable(hold):
            # Opt-in view-models keep a hidden page's QML still (viewmodels/_base.py).
            hold()
        self.setInitialProperties({"vm": view_model})
        language_notifier().changed.connect(self._on_language_changed)
        self.setSource(QUrl.fromLocalFile(str(qml_path)))
        errors = self.errors()
        if errors:
            log_event(
                "ui.qml_page_load_error",
                "QML page reported load errors",
                level="ERROR",
                qml_path=str(qml_path),
                errors=[err.toString() for err in errors],
            )

    def _on_language_changed(self, _language: object = None) -> None:
        """Refresh Python-built text after a language switch.

        QML ``qsTr()`` bindings are retranslated by the engine; text the
        view-model builds with ``tr()`` is re-read here.  A view-model that
        caches translated text rebuilds it in an optional ``retranslate()``.
        """
        vm = self.__dict__.get("vm")
        if vm is None:
            return
        retranslate = getattr(vm, "retranslate", None)
        if callable(retranslate):
            retranslate()
        if isinstance(vm, QObject):
            refresh_text_properties(vm)

    def _install_page_key_filter(self) -> None:
        vm = self.__dict__.get("vm")
        if not callable(getattr(vm, "handle_page_key_press", None)):
            return
        app = QApplication.instance()
        if app is not None and self._key_filter_app is not app:
            if self._key_filter_app is not None:
                self._key_filter_app.removeEventFilter(self)
            app.installEventFilter(self)
            self._key_filter_app = app

    def _remove_page_key_filter(self) -> None:
        if self._key_filter_app is not None:
            self._key_filter_app.removeEventFilter(self)
            self._key_filter_app = None

    def _is_text_input_focused(self) -> bool:
        focus_widget = QApplication.focusWidget()
        if isinstance(focus_widget, _TEXT_INPUT_WIDGETS):
            return True
        if focus_widget is self:
            quick_win = self.quickWindow()
            focus_item = quick_win.activeFocusItem() if quick_win is not None else None
            if focus_item is not None:
                if focus_item.property("selectByMouse") is True:
                    return True
                meta = focus_item.metaObject()
                cls_name = meta.className() if meta is not None else ""
                if "TextInput" in cls_name or "TextEdit" in cls_name:
                    return True
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if isinstance(event, QEvent) and event.type() == QEvent.Type.KeyPress:
            vm = self.__dict__.get("vm")
            handler = getattr(vm, "handle_page_key_press", None)
            if callable(handler) and self.isVisible() and QApplication.activeModalWidget() is None:
                win = self.window()
                same_window = False
                if isinstance(watched, QWidget):
                    same_window = win is None or watched.window() is win
                elif isinstance(watched, QWindow):
                    same_window = win is not None and watched == win.windowHandle()
                if same_window and isinstance(event, QKeyEvent) and not self._is_text_input_focused():
                    if handler(event.key(), event.modifiers()):
                        event.accept()
                        return True
        return super().eventFilter(watched, event)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        # A4 page enter: starts at its first-frame values before anything is drawn.
        page_motion.play_enter(self, spontaneous=event.spontaneous())
        self._notify_page_visible(True)
        self._install_page_key_filter()
        # A window restore is spontaneous; only real navigation counts as entering.
        entered = getattr(self.__dict__.get("vm"), "page_entered", None)
        if callable(entered) and not event.spontaneous():
            entered()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        super().hideEvent(event)
        # Leaving mid-motion: back at rest, so the next visit starts cleanly.
        page_motion.reset(self)
        self._notify_page_visible(False)
        self._remove_page_key_filter()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._remove_page_key_filter()
        super().closeEvent(event)

    def _notify_page_visible(self, visible: bool) -> None:
        """QML cannot see QQuickWidget visibility; let pages pause decorative motion."""
        setter = getattr(self.__dict__.get("vm"), "set_page_visible", None)
        if callable(setter):
            setter(visible)

    def __getattr__(self, name: str) -> Any:
        vm = self.__dict__.get("vm")
        if vm is None:
            raise AttributeError(name)
        return getattr(vm, name)
