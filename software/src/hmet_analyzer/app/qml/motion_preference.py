"""Process-wide reduced-motion choice for every QML engine.

Each page host, the shell and the Settings page run their own ``QQmlEngine``,
and each engine holds its own ``Theme`` singleton.  The Settings choice is kept
here once and pushed to every engine that :func:`configure_engine` registered,
the same way the UI language reaches ``Theme.uiLanguage``.

Modes:

- ``"system"``  follow the Windows "Show animations in Windows" setting
- ``"reduce"``  always reduce motion
- ``"full"``    never reduce motion
"""

from __future__ import annotations

import sys
from typing import Any

MOTION_MODES: tuple[str, ...] = ("system", "reduce", "full")
DEFAULT_MOTION_MODE = "system"

# SystemParametersInfoW action: client-area animations on/off (BOOL).
_SPI_GETCLIENTAREAANIMATION = 0x1042

_mode: str = DEFAULT_MOTION_MODE
_system_reduce: bool | None = None
_engines: dict[int, Any] = {}


def normalize_motion_mode(value: object) -> str:
    text = str(value or "").strip().lower()
    return text if text in MOTION_MODES else DEFAULT_MOTION_MODE


def system_prefers_reduced_motion() -> bool:
    """True when Windows has client-area animations turned off.

    Anything unreadable (not Windows, API failure) counts as "do not reduce".
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        enabled = wintypes.BOOL(True)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0
        )
        if not ok:
            return False
        return not bool(enabled.value)
    except Exception:
        return False


def _system_value() -> bool:
    global _system_reduce
    if _system_reduce is None:
        _system_reduce = system_prefers_reduced_motion()
    return _system_reduce


def system_reduces_motion() -> bool:
    """Last read Windows value (cached; see :func:`refresh_system_motion`)."""
    return _system_value()


def motion_mode() -> str:
    return _mode


def effective_reduce_motion() -> bool:
    if _mode == "reduce":
        return True
    if _mode == "full":
        return False
    return _system_value()


def _apply(qml_engine: Any, flag: bool) -> None:
    # An engine already deleted on the C++ side raises RuntimeError: skip it.
    try:
        theme = qml_engine.singletonInstance("Theme", "Theme")
        if theme is not None and bool(theme.property("reduceMotion")) != flag:
            theme.setProperty("reduceMotion", flag)
    except Exception:
        return


def _apply_all() -> None:
    flag = effective_reduce_motion()
    for qml_engine in list(_engines.values()):
        _apply(qml_engine, flag)


def register_motion_engine(qml_engine: Any) -> None:
    """Remember the engine and give its Theme the current choice."""
    key = id(qml_engine)
    if key not in _engines:
        _engines[key] = qml_engine
        try:
            qml_engine.destroyed.connect(lambda *_args, k=key: _engines.pop(k, None))
        except Exception:
            pass
    _apply(qml_engine, effective_reduce_motion())


def set_motion_mode(mode: object) -> bool:
    """Store ``mode`` and update every engine; return the effective flag."""
    global _mode
    _mode = normalize_motion_mode(mode)
    _apply_all()
    return effective_reduce_motion()


def refresh_system_motion() -> bool:
    """Re-read the Windows setting (e.g. when the app becomes active again).

    Returns True when the effective flag changed.
    """
    global _system_reduce
    before = effective_reduce_motion()
    _system_reduce = system_prefers_reduced_motion()
    after = effective_reduce_motion()
    if after != before:
        _apply_all()
    return after != before
