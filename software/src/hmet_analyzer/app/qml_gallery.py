"""QML component gallery (Phase Q2).

Shows every component of ``app/qml/components`` in every state, for review
against ``docs/ui/redesign-2026-11/mockups/components.html``.

Usage::

    python -m hmet_analyzer.app.qml_gallery
    python -m hmet_analyzer.app.qml_gallery --section controls --reduce-motion
    python -m hmet_analyzer.app.qml_gallery --screenshot TMP/tasks/<task>/gallery.png

``--screenshot`` renders, saves a PNG of the full window after a short settle
delay and exits (works with ``QT_QPA_PLATFORM=offscreen``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SECTIONS = ("controls", "structure", "data", "media")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="hmet_analyzer.app.qml_gallery")
    parser.add_argument("--section", choices=("all", *SECTIONS), default="all")
    parser.add_argument("--reduce-motion", action="store_true")
    parser.add_argument("--screenshot", type=Path, default=None)
    parser.add_argument("--settle-ms", type=int, default=900)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface

    from hmet_analyzer.app.qml.engine import QML_DIR, configure_engine, set_reduce_motion
    from hmet_analyzer.app.theme.fonts import (
        configure_qt_font_engine,
        install_application_fonts,
    )

    configure_qt_font_engine()
    if args.screenshot is not None:
        # Deterministic CPU rendering for headless captures.
        QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Software)

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    install_application_fonts(app)
    engine = QQmlApplicationEngine()
    configure_engine(engine)

    from hmet_analyzer.app.qml import gallery_models

    context = engine.rootContext()
    gallery_models.install(context)
    context.setContextProperty("gallerySection", args.section)
    context.setContextProperty("galleryWidth", args.width)
    context.setContextProperty("galleryHeight", args.height)

    engine.load(QUrl.fromLocalFile(str(QML_DIR / "gallery" / "Gallery.qml")))
    if not engine.rootObjects():
        print("qml_gallery: Gallery.qml failed to load", file=sys.stderr)
        return 1
    set_reduce_motion(engine, args.reduce_motion)

    if args.screenshot is not None:
        window = engine.rootObjects()[0]

        def _capture() -> None:
            image = window.grabWindow()
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            ok = image.save(str(args.screenshot))
            print(f"qml_gallery: screenshot {'saved' if ok else 'FAILED'}: {args.screenshot}")
            app.exit(0 if ok else 1)

        QTimer.singleShot(max(0, args.settle_ms), _capture)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
