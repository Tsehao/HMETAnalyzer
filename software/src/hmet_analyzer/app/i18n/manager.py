"""Application UI language state."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.app.i18n.language import FALLBACK_LANGUAGE, AppLanguage, normalize_language
from hmet_analyzer.app.i18n.runtime import activate_language


class LanguageManager(QObject):
    """Own the active UI language.

    ``set_language`` installs the matching Qt catalogue (QML ``qsTr`` and
    Python ``tr``), retranslates every registered QML engine, then emits
    ``language_changed`` so Python-built text refreshes.
    """

    language_changed = Signal(object)

    def __init__(
        self,
        parent: QObject | None = None,
        language: object = FALLBACK_LANGUAGE,
    ) -> None:
        super().__init__(parent)
        self._language = normalize_language(language)

    @property
    def language(self) -> AppLanguage:
        return self._language

    @language.setter
    def language(self, value: object) -> None:
        # Tests and the sandbox assign directly; keep it a full switch.
        self.set_language(value)

    def set_language(self, language: AppLanguage | str) -> None:
        selected = normalize_language(language, default=self._language)
        # Always (re)activate: the catalogue is process-wide and may not be
        # installed yet for the initial language.
        activate_language(selected)
        if selected == self._language:
            return
        self._language = selected
        self.language_changed.emit(selected)

    def activate(self) -> None:
        """Install the catalogue for the current language without a change signal."""
        activate_language(self._language)
