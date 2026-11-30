"""Sample data for the QML component gallery (illustrative values only).

Each component batch may add a module ``gallery_models_<batch>.py`` next to
this file with an ``install(context, keep_alive)`` function; it sets its
context properties (e.g. ``galleryTableModel``) and appends created Python
objects to ``keep_alive`` so they outlive the call.
"""

from __future__ import annotations

import importlib

from PySide6.QtQml import QQmlContext

_BATCH_MODULES = ("controls", "structure", "data", "media")
_KEEP_ALIVE: list[object] = []


def install(context: QQmlContext) -> None:
    for batch in _BATCH_MODULES:
        try:
            module = importlib.import_module(f"hmet_analyzer.app.qml.gallery_models_{batch}")
        except ModuleNotFoundError as exc:
            if exc.name and exc.name.endswith(f"gallery_models_{batch}"):
                continue
            raise
        module.install(context, _KEEP_ALIVE)
