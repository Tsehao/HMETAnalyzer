"""UI language support.

- :mod:`.language`  — supported languages and code normalisation
- :mod:`.runtime`   — process-wide Qt translator + QML engine retranslation
- :mod:`.manager`   — ``LanguageManager`` (the application's language state)
- ``translations/hmet_zh_CN.ts`` — the English -> Simplified Chinese catalogue
  for ``qsTr()`` / ``tr()``; regenerate with ``software/scripts/i18n_update.py``.
"""

from hmet_analyzer.app.i18n.language import (
    FALLBACK_LANGUAGE,
    AppLanguage,
    normalize_language,
    system_language,
)
from hmet_analyzer.app.i18n.manager import LanguageManager
from hmet_analyzer.app.i18n.runtime import (
    activate_language,
    active_language,
    register_engine,
)

__all__ = [
    "FALLBACK_LANGUAGE",
    "AppLanguage",
    "LanguageManager",
    "activate_language",
    "active_language",
    "normalize_language",
    "register_engine",
    "system_language",
]
