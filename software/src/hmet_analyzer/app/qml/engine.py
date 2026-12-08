"""Shared QML engine setup for HMET Analyzer.

Every QML surface (gallery, shell pilot, pages) creates its engine through
:func:`configure_engine` so imports, the icon provider and Python-backed QML
types are registered in one place.

QML modules live next to this file:

- ``Theme``      generated token singleton (``app/theme/generate.py``)
- ``components`` reusable component library (Q2)
- ``icons/``     Lucide-style outline icons (stroke = ``currentColor``)
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQml import QQmlEngine
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtSvg import QSvgRenderer

QML_DIR = Path(__file__).resolve().parent
ICON_DIR = QML_DIR / "icons"
DEFAULT_ICON_SIZE = 18


class IconImageProvider(QQuickImageProvider):
    """Render ``image://icon/<name>?color=%23RRGGBB`` from ``icons/<name>.svg``.

    The SVG sources use ``currentColor`` for stroke/fill; the requested colour
    is substituted before rendering, so one file serves every state colour.
    """

    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._svg_cache: dict[str, bytes] = {}

    def _svg_bytes(self, name: str) -> bytes | None:
        cached = self._svg_cache.get(name)
        if cached is None:
            path = ICON_DIR / f"{name}.svg"
            if not path.is_file():
                return None
            cached = path.read_bytes()
            self._svg_cache[name] = cached
        return cached

    def requestImage(self, image_id: str, size: QSize, requested_size: QSize) -> QImage:  # noqa: N802
        name, _, query = image_id.partition("?")
        params = parse_qs(query)
        color = QColor(params.get("color", ["#475569"])[0])
        if not color.isValid():
            color = QColor("#475569")
        width = requested_size.width() if requested_size.width() > 0 else DEFAULT_ICON_SIZE
        height = requested_size.height() if requested_size.height() > 0 else width
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        svg = self._svg_bytes(name)
        if svg is not None:
            svg = svg.replace(b"currentColor", color.name(QColor.NameFormat.HexRgb).encode("ascii"))
            renderer = QSvgRenderer(QByteArray(svg))
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setOpacity(color.alphaF())
            renderer.render(painter, QRectF(0, 0, width, height))
            painter.end()
        if size is not None:
            size.setWidth(width)
            size.setHeight(height)
        return image


def configure_engine(engine: QQmlEngine) -> QQmlEngine:
    """Add the HMET import path, icon provider and Python QML types.

    Also registers the engine for language switches, so its ``qsTr()``
    bindings follow the Settings language choice, and for the reduced-motion
    choice, so its ``Theme.reduceMotion`` follows Settings and Windows.
    """
    from hmet_analyzer.app.i18n.runtime import register_engine
    from hmet_analyzer.app.qml.motion_preference import register_motion_engine
    from hmet_analyzer.app.theme.fonts import (
        install_font_substitutions,
        register_bundled_fonts,
    )

    register_bundled_fonts()
    install_font_substitutions()
    engine.addImportPath(str(QML_DIR))
    register_engine(engine)
    register_motion_engine(engine)
    if engine.imageProvider("icon") is None:
        engine.addImageProvider("icon", IconImageProvider())
    from hmet_analyzer.app.qml import items

    items.register_types()
    return engine


def set_reduce_motion(engine: QQmlEngine, enabled: bool) -> None:
    """Set ``Theme.reduceMotion`` on one engine only (gallery / tests).

    The app uses :func:`hmet_analyzer.app.qml.motion_preference.set_motion_mode`,
    which reaches every registered engine.
    """
    theme = engine.singletonInstance("Theme", "Theme")
    if theme is not None:
        theme.setProperty("reduceMotion", bool(enabled))
