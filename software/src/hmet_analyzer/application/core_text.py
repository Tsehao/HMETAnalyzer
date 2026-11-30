"""Translate text that comes from the headless Core into the active UI language.

Core text arrives as ``CoreText`` (English rendering + template + fields) or,
after string operations dropped the subclass, as plain English.  Both are
looked up in the Qt catalogue under context ``HeadGazeCore``; anything not in
the catalogue (user data, file paths, older stored Chinese text) is returned
unchanged.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QCoreApplication

from headgaze_v01.api.text import CORE_CONTEXT, CoreText


def translate_core(value: Any) -> Any:
    """Return ``value`` translated when it is Core text; other values pass through."""
    if isinstance(value, CoreText):
        translated = QCoreApplication.translate(CORE_CONTEXT, value.template)
        if not value.params:
            return translated
        params = {key: translate_core(item) for key, item in value.params.items()}
        try:
            return translated.format(**params)
        except (KeyError, IndexError, ValueError):  # a broken translation must not hide the error
            return str(value)
    if isinstance(value, str) and value:
        return QCoreApplication.translate(CORE_CONTEXT, value)
    return value


def translate_core_all(values: Any) -> list[Any]:
    """``translate_core`` over an iterable (e.g. a tuple of blocker messages)."""
    return [translate_core(value) for value in (values or ())]
