"""Whether the user is in the middle of something the GUI thread must keep smooth.

Large background reads (the gaze tail of a synced source) run pure-Python row
loops. While they run, the GUI thread waits for the interpreter lock every time
QML calls into Python, so an onboarding tour stepped in 1-1.5 s jumps
(gui_stalls.log, 2026-12-03 20:06). Deferrable background work checks
``is_busy()`` and starts once the tour is closed.

GUI thread only; no Qt or Core imports, so the shell and the flows can share it.
"""

from __future__ import annotations

_holds: set[str] = set()


def hold(reason: str) -> None:
    _holds.add(str(reason))


def release(reason: str) -> None:
    _holds.discard(str(reason))


def is_busy() -> bool:
    return bool(_holds)


def reset() -> None:
    """Drop every hold (tests)."""
    _holds.clear()
