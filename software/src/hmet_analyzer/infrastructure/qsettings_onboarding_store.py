"""Per-page "don't show again" state for the onboarding tours.

Stored under ``onboarding/<page_key>`` as the tour version the user dismissed,
in its own QSettings keys rather than the AppPreferences payload: the
Settings page saves that payload as a whole and could otherwise overwrite a
choice made while it was open.  A higher tour version shows the tour again.

The "Skip all tips" / Settings switch is the single flag ``onboarding_all/disabled``,
kept outside the ``onboarding`` group so that :meth:`reset` clears it explicitly.
"""

from __future__ import annotations

from PySide6.QtCore import QSettings

_GROUP = "onboarding"
_ALL_DISABLED_KEY = "onboarding_all/disabled"


class QSettingsOnboardingStore:
    def __init__(self, settings: QSettings) -> None:
        self._settings = settings

    def is_dismissed(self, page_key: str, version: int) -> bool:
        try:
            return int(self._settings.value(f"{_GROUP}/{page_key}", 0)) >= int(version)
        except (TypeError, ValueError):
            return False

    def set_dismissed(self, page_key: str, version: int) -> None:
        self._settings.setValue(f"{_GROUP}/{page_key}", int(version))
        self._settings.sync()

    def is_all_disabled(self) -> bool:
        raw = self._settings.value(_ALL_DISABLED_KEY, False)
        if isinstance(raw, str):  # QSettings may hand a stored bool back as text
            return raw.strip().lower() in ("true", "1")
        return bool(raw)

    def set_all_disabled(self, flag: bool) -> None:
        self._settings.setValue(_ALL_DISABLED_KEY, bool(flag))
        self._settings.sync()

    def reset(self) -> None:
        self._settings.remove(_GROUP)
        self._settings.remove(_ALL_DISABLED_KEY)
        self._settings.sync()
