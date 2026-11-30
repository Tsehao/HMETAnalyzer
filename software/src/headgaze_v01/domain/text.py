"""User-facing text produced by the headless Core, kept translatable without Qt.

Core never depends on Qt, so it cannot translate.  It writes English text and
keeps the template and its fields with it:

    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Frame {frame} is missing."), frame=12)

``CoreText`` is a ``str`` (the English rendering), so every existing consumer
keeps working.  A UI layer that has a translation catalogue looks the template
up in context ``HeadGazeCore`` and formats it with ``params`` (see
``hmet_analyzer.application.core_text.translate_core``).  ``QT_TRANSLATE_NOOP``
here is a plain marker that ``pyside6-lupdate`` recognises by name, so the
templates are extracted into the catalogue like any other UI text.

Text written into files (exports, manifests) stays English and is not looked
up again.
"""

from __future__ import annotations

from typing import Any

CORE_CONTEXT = "HeadGazeCore"


def QT_TRANSLATE_NOOP(context: str, text: str) -> str:  # noqa: N802 - lupdate marker name
    """Mark ``text`` for extraction into the UI catalogue; returns it unchanged."""
    return text


class CoreText(str):
    """English text plus the template and fields it was formatted from."""

    template: str
    params: dict[str, Any]

    def __new__(cls, template: str, /, **params: Any) -> "CoreText":
        text = template.format(**params) if params else template
        obj = super().__new__(cls, text)
        obj.template = template
        obj.params = dict(params)
        return obj

    def __reduce__(self):  # pickles / copies as a plain string
        return (str, (str(self),))
