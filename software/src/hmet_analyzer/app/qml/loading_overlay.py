"""Project-open loading card that keeps moving while the GUI thread works.

The welcome page is a ``QQuickWidget``, which renders on the GUI thread, so
its orbit stops whenever result callbacks or Python work hold that thread
while a project opens.  This overlay shows the same card in its own
``QQuickView`` embedded over the page with ``QWidget.createWindowContainer``.
A ``QQuickView`` uses the threaded render loop where the platform allows it,
and the orbit there is a shader moved by a ``UniformAnimator``, which runs on
the render thread without the GUI thread or Python.

The page behind the card is a still image grabbed when the card appears;
the welcome page does not change while a project opens.  When the view cannot
load, :meth:`ProjectOpenOverlay.show_over` returns ``False`` and the caller
keeps the page's own card.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QUrl, Property, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtQuick import QQuickImageProvider, QQuickView
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QWidget

from hmet_analyzer.app.qml.engine import QML_DIR, configure_engine
from hmet_analyzer.infrastructure.logging.logger import log_event

OVERLAY_QML = QML_DIR / "overlays" / "ProjectOpenOverlay.qml"
_PROVIDER_ID = "projectopenbg"
_CANVAS_COLOR = QColor("#F6F7F9")


class _BackgroundProvider(QQuickImageProvider):
    """Serve the one grabbed page image to the overlay."""

    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.image = QImage()

    def requestImage(self, _image_id: str, size: QSize, _requested: QSize) -> QImage:  # noqa: N802
        if size is not None:
            size.setWidth(self.image.width())
            size.setHeight(self.image.height())
        return self.image


class ProjectOpenOverlay(QObject):
    """Owns the overlay view; created lazily on the first project open."""

    stageTextChanged = Signal()
    backgroundUrlChanged = Signal()

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self._page: QWidget | None = None
        self._view: QQuickView | None = None
        self._container: QWidget | None = None
        self._provider: _BackgroundProvider | None = None
        self._broken = False
        self._stage_text = ""
        self._background_url = ""
        self._grab_count = 0
        self._active = False

    # QML properties -------------------------------------------------------
    def _get_stage_text(self) -> str:
        return self._stage_text

    def _get_background_url(self) -> str:
        return self._background_url

    stageText = Property(str, _get_stage_text, notify=stageTextChanged)
    backgroundUrl = Property(str, _get_background_url, notify=backgroundUrlChanged)

    # Public API -------------------------------------------------------------
    @property
    def is_shown(self) -> bool:
        return self._container is not None and self._container.isVisible()

    def show_over(self, page: QWidget, stage_text: str) -> bool:
        """Cover *page* with the card; ``False`` means the caller keeps its own."""
        if self._broken or not page.isVisible() or not self._ensure_view():
            return False
        self.set_stage_text(stage_text)
        self._grab_background(page)
        if self._page is not page:
            if self._page is not None:
                self._page.removeEventFilter(self)
            self._page = page
            page.installEventFilter(self)
        self._active = True
        self._place()
        assert self._container is not None
        self._container.show()
        self._container.raise_()
        return True

    def set_stage_text(self, text: str) -> None:
        text = str(text or "")
        if text and text != self._stage_text:
            self._stage_text = text
            self.stageTextChanged.emit()

    def hide(self) -> None:
        self._active = False
        if self._container is not None:
            self._container.hide()
        if self._page is not None:
            self._page.removeEventFilter(self)
            self._page = None
        if self._provider is not None:
            self._provider.image = QImage()

    # Internals --------------------------------------------------------------
    def _ensure_view(self) -> bool:
        if self._view is not None:
            return True
        try:
            view = QQuickView()
            view.setFlag(Qt.WindowType.WindowTransparentForInput, True)
            view.setFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
            view.setColor(_CANVAS_COLOR)
            view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
            engine = view.engine()
            configure_engine(engine)
            provider = _BackgroundProvider()
            engine.addImageProvider(_PROVIDER_ID, provider)
            view.setInitialProperties({"overlay": self})
            view.setSource(QUrl.fromLocalFile(str(OVERLAY_QML)))
            if view.status() != QQuickView.Status.Ready:
                raise RuntimeError("; ".join(e.toString() for e in view.errors()) or "not ready")
            container = QWidget.createWindowContainer(view, self._host)
            container.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            container.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            container.hide()
        except Exception as error:  # the page's own card still works
            self._broken = True
            log_event(
                "ui.project_open_overlay_failed",
                "Project-open overlay could not be created; the page card is used",
                level="WARNING",
                error=str(error),
                error_type=type(error).__name__,
            )
            return False
        self._view = view
        self._provider = provider
        self._container = container
        return True

    def _grab_background(self, page: QWidget) -> None:
        image = QImage()
        if isinstance(page, QQuickWidget):
            image = page.grabFramebuffer()
        if image.isNull():
            image = page.grab().toImage()
        assert self._provider is not None
        self._provider.image = image
        self._grab_count += 1
        self._background_url = f"image://{_PROVIDER_ID}/{self._grab_count}"
        self.backgroundUrlChanged.emit()

    def _place(self) -> None:
        if self._page is None or self._container is None:
            return
        top_left = self._page.mapTo(self._host, QPoint(0, 0))
        self._container.setGeometry(QRect(top_left, self._page.size()))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self._page:
            kind = event.type()
            if kind in (QEvent.Type.Resize, QEvent.Type.Move):
                self._place()
            elif kind == QEvent.Type.Hide and self._container is not None:
                # The page left the screen (route change or minimise).
                self._container.hide()
            elif kind == QEvent.Type.Show and self._active and self._container is not None:
                self._place()
                self._container.show()
                self._container.raise_()
        return False
