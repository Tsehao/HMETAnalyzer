"""Dynamic-property helpers that repolish a widget only when its style state changes.

Qt stylesheet selectors that match on a dynamic property (``[stateKind="ok"]``)
only pick up a new value after the widget is unpolished and polished again.
Doing that unconditionally re-evaluates the whole application stylesheet for
every call, even when the property already holds the requested value.  These
helpers keep the repolish but skip it when nothing changed.
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtWidgets import QWidget


def _same_value(current: object, value: object) -> bool:
    # ``1 == True`` in Python, but ``[flag="1"]`` and ``[flag="true"]`` are
    # different selectors, so the type must match as well.
    return type(current) is type(value) and current == value


def set_style_property(widget: QWidget, name: str, value) -> bool:
    """Set a dynamic property used by stylesheet selectors and repolish only if it changed. Returns True if it changed."""
    if _same_value(widget.property(name), value):
        return False
    widget.setProperty(name, value)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    return True


def set_style_properties(widget: QWidget, values: Mapping[str, object]) -> bool:
    """Set several dynamic properties and repolish once if any of them changed. Returns True if any changed."""
    changed = False
    for name, value in values.items():
        if not _same_value(widget.property(name), value):
            widget.setProperty(name, value)
            changed = True
    if changed:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
    return changed
