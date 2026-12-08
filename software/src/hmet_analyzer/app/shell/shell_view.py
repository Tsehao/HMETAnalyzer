"""QML shell view hosting the shared QQmlEngine, sidebar, top bar and task popup."""

from __future__ import annotations


from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, QRect, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QRegion, QResizeEvent, QShortcut
from PySide6.QtQml import QQmlEngine
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from hmet_analyzer.app.qml.engine import QML_DIR, configure_engine
from hmet_analyzer.app.shell.guide_controller import GuideController
from hmet_analyzer.app.shell.shell_controller import ShellController
from hmet_analyzer.infrastructure.logging.logger import log_event

SIDEBAR_WIDTH = 176
SIDEBAR_WIDTH_COLLAPSED = 64
TOPBAR_HEIGHT = 52
_CARD_WIDTH = 360
_PANEL_PAD_X = 12
_PANEL_PAD_TOP = 6
_PANEL_GAP_Y = 12
_CLOSE_SAFETY_MS = 220
# Python-side guarantee that the batch fly-in overlay hides, even if the QML never reports back.
_LAUNCH_SAFETY_MS = 4000
_SURFACE_COLOR = QColor("#FFFFFF")
# AI bubble (AskBubble.qml): keep in step with its margin / panelW; max panel height.
_ASK_MARGIN = 24
_ASK_PANEL_W = 520
_ASK_MAX_PANEL_H = 560
_ASK_BOTTOM_GAP = 24
# Python-side guarantee that the bubble widget hides even if QML never reports the close.
_ASK_CLOSE_SAFETY_MS = 1200


class _PopupHideWatcher(QObject):
    """Syncs standalone popup dismissal back to ShellController when unparented."""

    def __init__(self, on_hidden, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._on_hidden = on_hidden

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Hide:
            self._on_hidden()
        return False


class _ResizeFilter(QObject):
    """Calls ``on_resize`` whenever the watched widget is resized."""

    def __init__(self, on_resize, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._on_resize = on_resize

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize:
            self._on_resize()
        return False


class _OverlayEventFilter(QObject):
    """Dismisses the in-window task overlay on outside click, Escape, or deactivate."""

    def __init__(self, view: ShellView) -> None:
        super().__init__(view)
        self._view = view

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        view = getattr(self, "_view", None)
        if view is None:  # the window closed while the task panel was open
            return False
        etype = event.type()
        parent_widget = view._parent_widget

        if view.controller.alertOpen:
            if etype == QEvent.Type.Resize and parent_widget is not None and watched is parent_widget:
                view._resize_alert_overlay()
            elif etype == QEvent.Type.KeyPress:
                key_fn = getattr(event, "key", None)
                if callable(key_fn) and key_fn() == Qt.Key.Key_Escape:
                    view.controller.dismissAlert()
                    return True
            if not view.controller.taskCentreOpen:
                return False

        if not view.controller.taskCentreOpen:
            return False

        if etype == QEvent.Type.KeyPress:
            key_fn = getattr(event, "key", None)
            if callable(key_fn) and key_fn() == Qt.Key.Key_Escape:
                view.controller.dismissTaskCentre()
                return True
            return False

        if etype == QEvent.Type.MouseButtonPress:
            global_pos_fn = getattr(event, "globalPosition", None)
            if callable(global_pos_fn):
                gpos = global_pos_fn().toPoint()
            else:
                legacy_fn = getattr(event, "globalPos", None)
                if not callable(legacy_fn):
                    return False
                gpos = legacy_fn()
            if view._is_point_in_overlay_or_trigger(gpos):
                return False
            view.controller.dismissTaskCentre()
            return False

        top_win = parent_widget.window() if parent_widget is not None else None
        if etype == QEvent.Type.WindowDeactivate and top_win is not None and watched is top_win:
            view.controller.dismissTaskCentre()
            return False

        if etype == QEvent.Type.Resize and parent_widget is not None and watched is parent_widget:
            view._resize_and_position_task_popup()
        return False


class _AskEventFilter(QObject):
    """While the AI bubble is open: a press outside it, deactivating or resizing the window
    collapses it back into the top-bar field (the close animation plays, then it hides)."""

    def __init__(self, view: "ShellView") -> None:
        super().__init__(view)
        self._view = view

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        view = getattr(self, "_view", None)
        if view is None or not view.controller.askOpen:
            return False
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress:
            global_pos_fn = getattr(event, "globalPosition", None)
            if not callable(global_pos_fn):
                return False
            if not view._is_point_in_ask_bubble(global_pos_fn().toPoint()):
                view.controller.dismissAsk()
            return False
        parent_widget = view._parent_widget
        top_win = parent_widget.window() if parent_widget is not None else None
        if etype == QEvent.Type.WindowDeactivate and top_win is not None and watched is top_win:
            view.controller.dismissAsk()
        elif etype == QEvent.Type.Resize and parent_widget is not None and watched is parent_widget:
            view.controller.dismissAsk()
        return False


class ShellView(QObject):
    """Owns the shared QQmlEngine and the three QQuickWidgets of the shell."""

    def __init__(
        self,
        controller: ShellController,
        parent_widget: QWidget | None = None,
        guide: GuideController | None = None,
    ) -> None:
        super().__init__(parent_widget)
        self.controller = controller
        self._parent_widget = parent_widget
        self.guide = guide
        self.engine = configure_engine(QQmlEngine(self))
        self.engine.rootContext().setContextProperty("shell", controller)
        if guide is not None:
            self.engine.rootContext().setContextProperty("guide", guide)

        shell_dir = QML_DIR / "shell"

        self.sidebar = QQuickWidget(self.engine, parent_widget)
        self.sidebar.setObjectName("qmlShellSidebar")
        self.sidebar.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.sidebar.setClearColor(_SURFACE_COLOR)
        self.sidebar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sidebar.setSource(QUrl.fromLocalFile(str(shell_dir / "Sidebar.qml")))
        self._log_errors("Sidebar.qml", self.sidebar)
        self._apply_sidebar_width()

        self.top_bar = QQuickWidget(self.engine, parent_widget)
        self.top_bar.setObjectName("qmlShellTopBar")
        self.top_bar.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.top_bar.setClearColor(_SURFACE_COLOR)
        self.top_bar.setFixedHeight(TOPBAR_HEIGHT)
        self.top_bar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.top_bar.setSource(QUrl.fromLocalFile(str(shell_dir / "TopBar.qml")))
        self._log_errors("TopBar.qml", self.top_bar)

        self.task_popup = QQuickWidget(self.engine, parent_widget)
        self.task_popup.setObjectName("qmlShellTaskPopup")
        if parent_widget is None:
            self.task_popup.setWindowFlags(
                Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
            )
            self.task_popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self._popup_watcher = _PopupHideWatcher(self.controller.dismissTaskCentre, self)
            self.task_popup.installEventFilter(self._popup_watcher)
        else:
            self.task_popup.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, True)
            self._popup_watcher = None
        self.task_popup.setClearColor(Qt.GlobalColor.transparent)
        self.task_popup.setResizeMode(QQuickWidget.ResizeMode.SizeViewToRootObject)
        self.task_popup.setSource(QUrl.fromLocalFile(str(shell_dir / "TaskCentrePanel.qml")))
        self._log_errors("TaskCentrePanel.qml", self.task_popup)
        self.task_popup.hide()

        self.alert_overlay = QQuickWidget(self.engine, parent_widget)
        self.alert_overlay.setObjectName("qmlShellAlertOverlay")
        if parent_widget is not None:
            self.alert_overlay.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, True)
            self.alert_overlay.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.alert_overlay.setClearColor(Qt.GlobalColor.transparent)
        self.alert_overlay.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.alert_overlay.setSource(QUrl.fromLocalFile(str(shell_dir / "ShellAlertOverlay.qml")))
        self._log_errors("ShellAlertOverlay.qml", self.alert_overlay)
        self.alert_overlay.hide()

        # Batch fly-in: transparent to the mouse, never takes focus, hidden except while it runs.
        self.launch_overlay: QQuickWidget | None = None
        self._launch_rect: tuple[float, float, float, float] | None = None
        if parent_widget is not None:
            self.launch_overlay = QQuickWidget(self.engine, parent_widget)
            self.launch_overlay.setObjectName("qmlShellDownloadLaunch")
            self.launch_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.launch_overlay.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, True)
            self.launch_overlay.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.launch_overlay.setClearColor(Qt.GlobalColor.transparent)
            self.launch_overlay.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
            self.launch_overlay.setSource(QUrl.fromLocalFile(str(shell_dir / "DownloadLaunchOverlay.qml")))
            self._log_errors("DownloadLaunchOverlay.qml", self.launch_overlay)
            self.launch_overlay.hide()
        self._launch_safety = QTimer(self)
        self._launch_safety.setSingleShot(True)
        self._launch_safety.setInterval(_LAUNCH_SAFETY_MS)
        self._launch_safety.timeout.connect(self._finish_launch)

        self._overlay_filter = _OverlayEventFilter(self)
        self._overlay_filter_installed = False

        self._setup_ask_bubble(shell_dir)

        self._close_safety_timer = QTimer(self)
        self._close_safety_timer.setSingleShot(True)
        self._close_safety_timer.setInterval(_CLOSE_SAFETY_MS)
        self._close_safety_timer.timeout.connect(self._finish_hide_task_popup)

        self._alert_close_timer = QTimer(self)
        self._alert_close_timer.setSingleShot(True)
        self._alert_close_timer.setInterval(_CLOSE_SAFETY_MS)
        self._alert_close_timer.timeout.connect(self._finish_hide_alert_overlay)

        root_obj = self.task_popup.rootObject()
        if root_obj is not None:
            if hasattr(root_obj, "heightChanged"):
                root_obj.heightChanged.connect(self._resize_and_position_task_popup)
            if hasattr(root_obj, "widthChanged"):
                root_obj.widthChanged.connect(self._resize_and_position_task_popup)
            if hasattr(root_obj, "closeFinished"):
                root_obj.closeFinished.connect(self._finish_hide_task_popup)

        alert_root = self.alert_overlay.rootObject()
        if alert_root is not None and hasattr(alert_root, "closeFinished"):
            alert_root.closeFinished.connect(self._finish_hide_alert_overlay)
        launch_root = self.launch_overlay.rootObject() if self.launch_overlay is not None else None
        if launch_root is not None:
            if hasattr(launch_root, "labelDone"):
                launch_root.labelDone.connect(self._on_launch_label_done)
            if hasattr(launch_root, "finished"):
                launch_root.finished.connect(self._finish_launch)

        self.controller.collapsedChanged.connect(self._apply_sidebar_width)
        self.controller.taskCentreOpenChanged.connect(self._sync_task_popup)
        self.controller.alertChanged.connect(self._sync_alert_overlay)
        self.controller.topBarTooltipRequested.connect(self._show_top_bar_tooltip)
        self.controller.downloadLaunchRequested.connect(self._on_download_launch)

        self.guide_overlay: QQuickWidget | None = None
        if guide is not None:
            self._setup_guide_overlay(guide, shell_dir)

    # -- AI bubble (AI assist on) ------------------------------------------
    def _setup_ask_bubble(self, shell_dir) -> None:
        """The bubble gets its own transparent widget: the 52 px top bar cannot hold it.

        Not a Qt.Popup: a popup hides at once on an outside press, before the shrink animation
        could play. Outside presses are caught by an application event filter instead.
        """
        popup = QQuickWidget(self.engine, self._parent_widget)
        popup.setObjectName("qmlShellAskBubble")
        if self._parent_widget is None:
            popup.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
            popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        else:
            popup.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, True)
        popup.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        popup.setClearColor(Qt.GlobalColor.transparent)
        popup.setResizeMode(QQuickWidget.ResizeMode.SizeViewToRootObject)
        popup.setSource(QUrl.fromLocalFile(str(shell_dir / "AskBubble.qml")))
        self._log_errors("AskBubble.qml", popup)
        popup.hide()
        self.ask_popup = popup
        self._ask_filter = _AskEventFilter(self)
        self._ask_filter_installed = False
        self._ask_close_safety = QTimer(self)
        self._ask_close_safety.setSingleShot(True)
        self._ask_close_safety.setInterval(_ASK_CLOSE_SAFETY_MS)
        self._ask_close_safety.timeout.connect(self._finish_hide_ask)
        root_obj = popup.rootObject()
        if root_obj is not None:
            if hasattr(root_obj, "closeFinished"):
                root_obj.closeFinished.connect(self._finish_hide_ask)
            if hasattr(root_obj, "panelHChanged"):
                root_obj.panelHChanged.connect(self._update_ask_mask)
        self.controller.askOpenChanged.connect(self._sync_ask)
        self.controller.aiEnabledChanged.connect(self._on_ai_enabled_changed)
        # Ctrl K: with a conversation, open the bubble; otherwise put the caret in the ask field.
        self._ctrl_k: QShortcut | None = None
        if self._parent_widget is not None:
            self._ctrl_k = QShortcut(QKeySequence("Ctrl+K"), self._parent_widget)
            self._ctrl_k.setContext(Qt.ShortcutContext.WindowShortcut)
            self._ctrl_k.activated.connect(self._on_ctrl_k)

    def _ask_field_rect(self) -> QRect | None:
        """The top-bar ask field, in top-bar widget coordinates."""
        root_obj = self.top_bar.rootObject()
        field = root_obj.findChild(QObject, "askField") if root_obj is not None else None
        if field is None:
            return None
        rect = field.mapRectToScene(field.boundingRect())
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        return QRect(int(round(rect.x())), int(round(rect.y())), int(round(rect.width())), int(round(rect.height())))

    def _position_ask_popup(self) -> bool:
        field = self._ask_field_rect()
        root_obj = self.ask_popup.rootObject()
        if field is None or root_obj is None:
            return False
        offset = QPoint(_ASK_MARGIN + _ASK_PANEL_W - 6 - field.width(), _ASK_MARGIN + 6)
        if self._parent_widget is not None:
            field_top_left = self.top_bar.mapTo(self._parent_widget, field.topLeft())
            room = self._parent_widget.height() - field_top_left.y() - _ASK_BOTTOM_GAP
        else:
            field_top_left = self.top_bar.mapToGlobal(field.topLeft())
            screen = QGuiApplication.screenAt(field_top_left) or QGuiApplication.primaryScreen()
            room = (screen.availableGeometry().bottom() - field_top_left.y()) if screen else _ASK_MAX_PANEL_H
        root_obj.setProperty("fieldW", float(field.width()))
        root_obj.setProperty("fieldH", float(field.height()))
        root_obj.setProperty("maxPanelH", float(max(240, min(_ASK_MAX_PANEL_H, room))))
        self.ask_popup.move(field_top_left - offset)
        self._update_ask_mask()
        return True

    def _update_ask_mask(self) -> None:
        """Only the bubble (with its shadow) takes the mouse; the rest of the widget lets clicks through."""
        root_obj = self.ask_popup.rootObject()
        if root_obj is None:
            return
        panel_h = int(round(float(root_obj.property("panelH") or 0)))
        self.ask_popup.setMask(
            QRegion(QRect(_ASK_MARGIN - 14, _ASK_MARGIN - 8, _ASK_PANEL_W + 28, panel_h + 24))
        )

    def _is_point_in_ask_bubble(self, global_pos: QPoint) -> bool:
        if not self.ask_popup.isVisible():
            return False
        root_obj = self.ask_popup.rootObject()
        frame = root_obj.findChild(QObject, "askBubbleFrame") if root_obj is not None else None
        if frame is None:
            return False
        rect = frame.mapRectToScene(frame.boundingRect())
        local = self.ask_popup.mapFromGlobal(global_pos)
        return rect.adjusted(-2, -2, 2, 2).contains(QPointF(local))

    def _sync_ask(self) -> None:
        if not self.controller.askOpen:
            self._remove_ask_filter()
            if self.ask_popup.isVisible():
                self._ask_close_safety.start()
            return
        self._ask_close_safety.stop()
        if not self.ask_popup.isVisible() and not self._position_ask_popup():
            self.controller.dismissAsk()
            return
        self._install_ask_filter()
        self.controller.set_ask_shown(True)
        self.ask_popup.show()
        self.ask_popup.raise_()
        self.ask_popup.setFocus(Qt.FocusReason.PopupFocusReason)

    def _finish_hide_ask(self) -> None:
        self._ask_close_safety.stop()
        if self.controller.askOpen:
            return
        if self.ask_popup.isVisible():
            self.ask_popup.hide()
        self.controller.set_ask_shown(False)

    def _on_ai_enabled_changed(self) -> None:
        if not self.controller.aiEnabled:
            self._remove_ask_filter()
            self._ask_close_safety.stop()
            if self.ask_popup.isVisible():
                self.ask_popup.hide()
            self.controller.set_ask_shown(False)

    def _on_ctrl_k(self) -> None:
        if not self.controller.aiEnabled or not self.top_bar.isVisible():
            return
        ask = self.controller.ask
        if ask is not None and int(ask.property("count") or 0) > 0:
            self.controller.openAsk()
            return
        root_obj = self.top_bar.rootObject()
        if root_obj is not None:
            self.top_bar.setFocus(Qt.FocusReason.ShortcutFocusReason)
            QMetaObject.invokeMethod(root_obj, "focusAsk")

    def _install_ask_filter(self) -> None:
        if self._ask_filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._ask_filter)
            self._ask_filter_installed = True

    def _remove_ask_filter(self) -> None:
        if not self._ask_filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self._ask_filter)
        self._ask_filter_installed = False

    # -- onboarding tour ---------------------------------------------------
    def _setup_guide_overlay(self, guide: GuideController, shell_dir) -> None:
        overlay = QQuickWidget(self.engine, self._parent_widget)
        overlay.setObjectName("qmlShellGuideOverlay")
        if self._parent_widget is not None:
            overlay.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, True)
            overlay.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        overlay.setClearColor(Qt.GlobalColor.transparent)
        overlay.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        overlay.setSource(QUrl.fromLocalFile(str(shell_dir / "GuideOverlay.qml")))
        self._log_errors("GuideOverlay.qml", overlay)
        overlay.hide()
        self.guide_overlay = overlay

        guide.set_overlay_widget(overlay)
        guide.set_blocker(lambda: self.controller.alertOpen or self.controller.taskCentreOpen)
        # A page's first-visit tour opens ~0.5 s after the page: sidebar clicks wait for it.
        if hasattr(self.controller, "set_navigation_lock"):
            self.controller.set_navigation_lock(guide.navigation_locked)
        guide.activeChanged.connect(self._sync_guide_overlay)
        root_obj = overlay.rootObject()
        if root_obj is not None and hasattr(root_obj, "closeFinished"):
            root_obj.closeFinished.connect(self._finish_hide_guide_overlay)
        self.controller.currentKeyChanged.connect(
            lambda: guide.on_page_entered(self.controller.currentKey)
        )
        if self._parent_widget is not None:
            self._guide_resize_filter = _ResizeFilter(self._resize_guide_overlay, self)
            self._parent_widget.installEventFilter(self._guide_resize_filter)
        self._resize_guide_overlay()
        QTimer.singleShot(0, lambda: guide.on_page_entered(self.controller.currentKey))

    def _resize_guide_overlay(self) -> None:
        if self.guide_overlay is None:
            return
        if self._parent_widget is not None:
            self.guide_overlay.setGeometry(self._parent_widget.rect())
        else:
            self.guide_overlay.resize(1280, 800)

    def _sync_guide_overlay(self) -> None:
        overlay = self.guide_overlay
        if overlay is None or self.guide is None:
            return
        if self.guide.active:
            if not overlay.isVisible():
                # Hand focus back on close; otherwise Qt moves it to the next widget
                # in the tab chain and a page button shows its keyboard focus ring.
                focused = QApplication.focusWidget()
                self._guide_prev_focus = focused if focused is not overlay else None
            self._resize_guide_overlay()
            overlay.show()
            overlay.raise_()
            overlay.setFocus()

    def _finish_hide_guide_overlay(self) -> None:
        if self.guide_overlay is not None and self.guide is not None and not self.guide.active:
            previous = getattr(self, "_guide_prev_focus", None)
            self._guide_prev_focus = None
            if previous is not None:
                try:
                    previous.setFocus(Qt.FocusReason.OtherFocusReason)
                except RuntimeError:  # the widget was deleted meanwhile
                    pass
            self.guide_overlay.hide()

    def _log_errors(self, name: str, widget: QQuickWidget) -> None:
        errors = widget.errors()
        if errors:
            log_event(
                "ui.qml_shell_load_error",
                "QML shell component reported errors",
                level="ERROR",
                component=name,
                errors=[err.toString() for err in errors],
            )

    def _apply_sidebar_width(self) -> None:
        width = SIDEBAR_WIDTH_COLLAPSED if self.controller.collapsed else SIDEBAR_WIDTH
        self.sidebar.setFixedWidth(width)

    def _panel_dimensions(self) -> tuple[int, int, int, int]:
        root_obj = self.task_popup.rootObject()
        pad_x = int(round(float(root_obj.property("_padX") or _PANEL_PAD_X))) if root_obj else _PANEL_PAD_X
        pad_top = int(round(float(root_obj.property("_padTop") or _PANEL_PAD_TOP))) if root_obj else _PANEL_PAD_TOP
        width = int(round(float(root_obj.property("width") or (_CARD_WIDTH + 2 * pad_x)))) if root_obj else (_CARD_WIDTH + 2 * pad_x)
        height = int(round(float(root_obj.property("height") or 160))) if root_obj else 160
        return max(width, _CARD_WIDTH), max(height, 40), pad_x, pad_top

    def _resize_and_position_task_popup(self) -> None:
        if not self.controller.taskCentreOpen and not self.task_popup.isVisible():
            return
        popup_w, popup_h, pad_x, pad_top = self._panel_dimensions()
        self.task_popup.resize(popup_w, popup_h)
        self._sync_task_popup_surface()

        ax, ay, aw, ah = self.controller.task_anchor
        card_w = popup_w - 2 * pad_x

        if self._parent_widget is not None:
            anchor_bottom_right = self.top_bar.mapTo(
                self._parent_widget,
                QPoint(int(round(ax + aw)), int(round(ay + ah))),
            )
            target_x = anchor_bottom_right.x() - card_w - pad_x
            target_y = anchor_bottom_right.y() + _PANEL_GAP_Y - pad_top
            bounds = self._parent_widget.rect()
            max_x = max(0, bounds.width() - popup_w)
            max_y = max(0, bounds.height() - popup_h)
            target_x = max(0, min(target_x, max_x))
            target_y = max(0, min(target_y, max_y))
            self.task_popup.move(target_x, target_y)
            return

        anchor_bottom_right = self.top_bar.mapToGlobal(
            QPoint(int(round(ax + aw)), int(round(ay + ah + _PANEL_GAP_Y)))
        )
        target_x = anchor_bottom_right.x() - card_w - pad_x
        target_y = anchor_bottom_right.y() - pad_top
        screen = QGuiApplication.screenAt(anchor_bottom_right) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_x = max(avail.left() + 8, min(target_x, avail.right() - popup_w - 8))
            target_y = max(avail.top() + 8, target_y)
        self.task_popup.move(target_x, target_y)

    def _is_point_in_overlay_or_trigger(self, global_pos: QPoint) -> bool:
        if self.task_popup.isVisible():
            local_popup = self.task_popup.mapFromGlobal(global_pos)
            if self.task_popup.rect().contains(local_popup):
                return True
        ax, ay, aw, ah = self.controller.task_anchor
        if aw > 0 and ah > 0 and self.top_bar.isVisible():
            trigger_top_left = self.top_bar.mapToGlobal(QPoint(int(round(ax)), int(round(ay))))
            trigger_rect = QRect(trigger_top_left.x(), trigger_top_left.y(), int(round(aw)), int(round(ah)))
            if trigger_rect.contains(global_pos):
                return True
        return False

    def _install_overlay_filter(self) -> None:
        if self._overlay_filter_installed or self._parent_widget is None:
            return
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._overlay_filter)
            self._overlay_filter_installed = True

    def _remove_overlay_filter(self) -> None:
        if not self._overlay_filter_installed:
            return
        if self.controller.taskCentreOpen or self.controller.alertOpen:
            return
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self._overlay_filter)
        self._overlay_filter_installed = False

    def _finish_hide_task_popup(self) -> None:
        self._close_safety_timer.stop()
        if self.controller.taskCentreOpen:
            return
        self._remove_overlay_filter()
        if self.task_popup.isVisible():
            self.task_popup.hide()

    def _show_top_bar_tooltip(
        self, text: str, x: float, y: float, width: float, height: float
    ) -> None:
        """Native tooltip under a top-bar button (escapes the top-bar widget's bounds)."""
        if not text:
            QToolTip.hideText()
            return
        rect = QRect(int(round(x)), int(round(y)), int(round(width)), int(round(height)))
        below = self.top_bar.mapToGlobal(QPoint(rect.left(), rect.bottom() + 6))
        QToolTip.showText(below, text, self.top_bar, rect)

    def _sync_task_popup(self) -> None:
        if not self.controller.taskCentreOpen:
            self._remove_overlay_filter()
            if self.task_popup.isVisible():
                if self._parent_widget is None:
                    self.task_popup.hide()
                else:
                    self._close_safety_timer.start()
            return

        self._close_safety_timer.stop()
        self._resize_and_position_task_popup()
        self._install_overlay_filter()
        self.task_popup.show()
        self.task_popup.raise_()
        self._sync_task_popup_surface()

    def _sync_task_popup_surface(self) -> None:
        """Keep the popup's render surface the same size as the widget.

        The panel can grow while it is hidden (a batch adds many rows).  Its surface then kept
        the old size when the popup was shown, and Qt stretched the picture to fill the widget.
        """
        popup = self.task_popup
        if popup.isVisible() and popup.quickWindow().size() != popup.size():
            QCoreApplication.sendEvent(popup, QResizeEvent(popup.size(), popup.quickWindow().size()))
            popup.update()

    def _resize_alert_overlay(self) -> None:
        if self._parent_widget is not None:
            bounds = self._parent_widget.rect()
            self.alert_overlay.setGeometry(0, 0, max(320, bounds.width()), max(240, bounds.height()))
        else:
            self.alert_overlay.resize(640, 360)

    def _finish_hide_alert_overlay(self) -> None:
        self._alert_close_timer.stop()
        if self.controller.alertOpen:
            return
        self._remove_overlay_filter()
        if self.alert_overlay.isVisible():
            self.alert_overlay.hide()

    def _sync_alert_overlay(self) -> None:
        if not self.controller.alertOpen:
            self._remove_overlay_filter()
            if self.alert_overlay.isVisible():
                if self._parent_widget is None:
                    self.alert_overlay.hide()
                else:
                    self._alert_close_timer.start()
            return
        self._alert_close_timer.stop()
        self._resize_alert_overlay()
        self._install_overlay_filter()
        self.alert_overlay.show()
        self.alert_overlay.raise_()
        self.alert_overlay.setFocus()

    # -- batch download fly-in ---------------------------------------------
    def _reduce_motion(self) -> bool:
        theme = self.engine.singletonInstance("Theme", "Theme")
        return bool(theme.property("reduceMotion")) if theme is not None else False

    def _task_button_rect(self) -> tuple[float, float, float, float] | None:
        """The task button in top-bar coordinates (the same frame toggleTaskCentre uses)."""
        root_obj = self.top_bar.rootObject()
        if root_obj is None:
            return None
        button = root_obj.findChild(QObject, "taskCentreButton")
        if button is None:
            return None
        rect = button.mapRectToScene(button.boundingRect())
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        return (rect.x(), rect.y(), rect.width(), rect.height())

    def _on_download_launch(self, count: int, gx: float, gy: float) -> None:
        """Fly the batch label to the task button, then open the task panel.

        The top bar hidden: nothing happens. No parent view, reduce motion, or no button: the panel
        opens at once, without animation.
        """
        # With a parent window, a top bar that is not visible means the chrome is hidden: do nothing.
        if self._parent_widget is not None and not self.top_bar.isVisible():
            return
        rect = self._task_button_rect()
        if rect is None:
            self.controller.openTaskCentre(*self.controller.task_anchor)
            return
        if self.launch_overlay is None or self._parent_widget is None or self._reduce_motion():
            self.controller.openTaskCentre(*rect)
            return
        root_obj = self.launch_overlay.rootObject()
        if root_obj is None:
            self.controller.openTaskCentre(*rect)
            return

        overlay = self.launch_overlay
        overlay.setGeometry(self._parent_widget.rect())
        bx, by, bw, bh = rect
        top_left = self.top_bar.mapToGlobal(QPoint(int(round(bx)), int(round(by))))
        target = overlay.mapFromGlobal(top_left)
        start = overlay.mapFromGlobal(QPoint(int(round(gx)), int(round(gy))))
        self._launch_rect = rect
        root_obj.setProperty("count", int(count))
        root_obj.setProperty("startX", float(start.x()))
        root_obj.setProperty("startY", float(start.y()))
        root_obj.setProperty("targetX", float(target.x()))
        root_obj.setProperty("targetY", float(target.y()))
        root_obj.setProperty("targetW", float(bw))
        root_obj.setProperty("targetH", float(bh))
        self._launch_safety.start()
        overlay.show()
        overlay.raise_()
        QMetaObject.invokeMethod(root_obj, "play")

    def _on_launch_label_done(self) -> None:
        if self._launch_rect is None:
            return
        self.controller.openTaskCentre(*self._launch_rect)
        if self.launch_overlay is not None:
            self.launch_overlay.raise_()

    def _finish_launch(self) -> None:
        self._launch_safety.stop()
        self._launch_rect = None
        if self.launch_overlay is not None and self.launch_overlay.isVisible():
            self.launch_overlay.hide()

    def set_chrome_visible(self, visible: bool) -> None:
        self.sidebar.setVisible(visible)
        self.top_bar.setVisible(visible)
        if not visible:
            self._close_safety_timer.stop()
            self._alert_close_timer.stop()
            self._finish_launch()
            self.controller.dismissTaskCentre()
            self.controller.dismissAlert()
            self.controller.dismissAsk()
            self._remove_overlay_filter()
            if self.task_popup.isVisible():
                self.task_popup.hide()
            if self.alert_overlay.isVisible():
                self.alert_overlay.hide()
