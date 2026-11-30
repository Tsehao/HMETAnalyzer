"""Process-wide on/off switch for the onboarding tours.

The Settings page runs in its own QML engine, and its view-model cannot see the
``GuideController``.  The controller binds itself here (:meth:`OnboardingSwitch.bind`),
and the Settings view-model reads and writes the switch through
:func:`onboarding_switch`, the same way ``_navigation.py`` carries page requests.
Until a controller binds, tours count as enabled and writes are ignored.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Signal


class OnboardingSwitch(QObject):
    enabledChanged = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._getter: Callable[[], bool] = lambda: True
        self._setter: Callable[[bool], None] = lambda _flag: None

    def bind(self, getter: Callable[[], bool], setter: Callable[[bool], None]) -> None:
        self._getter = getter
        self._setter = setter

    def enabled(self) -> bool:
        return bool(self._getter())

    def set_enabled(self, flag: bool) -> None:
        self._setter(bool(flag))


_SWITCH: OnboardingSwitch | None = None


def onboarding_switch() -> OnboardingSwitch:
    global _SWITCH
    if _SWITCH is None:
        _SWITCH = OnboardingSwitch()
    return _SWITCH
