"""Small values shared by QML pages across engines.

Every page lives in its own QQuickWidget with its own engine, so QML singletons
are not shared between pages.  ``SharedState`` instances all read and write one
process-wide dictionary.  The Epoch mode switch uses it to remember which mode
the previous page showed, so the next page can animate from there.

    SharedState { id: memo }
    memo.write("epochMode", 2); memo.read("epochMode", 0)
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, Slot

_VALUES: dict[str, Any] = {}


class SharedState(QObject):
    @Slot(str, "QVariant", result="QVariant")
    def read(self, key: str, fallback: Any = None) -> Any:
        return _VALUES.get(str(key), fallback)

    @Slot(str, "QVariant")
    def write(self, key: str, value: Any) -> None:
        _VALUES[str(key)] = value
