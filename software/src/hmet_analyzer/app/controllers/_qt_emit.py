"""Shared Qt signal emission guard for controllers.

``safe_emit`` carries the epoch controller's teardown contract: never emit
after shutdown started, and swallow the ``RuntimeError`` raised when the
receiver's C++ object is already gone.  Only owners that actually maintain a
``_shutting_down`` flag may use it; controllers without that lifecycle state
keep their bare ``emit`` calls.
"""

from __future__ import annotations

from typing import Any


def safe_emit(owner: Any, signal: Any, *args: Any) -> None:
    if getattr(owner, "_shutting_down", False):
        return
    try:
        signal.emit(*args)
    except RuntimeError:
        return
