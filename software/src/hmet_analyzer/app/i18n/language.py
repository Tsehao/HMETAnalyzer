"""Supported UI languages and the one place that normalises language codes."""

from __future__ import annotations

from enum import StrEnum

from PySide6.QtCore import QLocale


class AppLanguage(StrEnum):
    """UI languages.  Values are the persisted ``general.ui_language`` codes."""

    ENGLISH = "en"
    CHINESE = "zh_CN"


# Used when nothing usable is saved and the system locale is undetermined.
FALLBACK_LANGUAGE = AppLanguage.CHINESE


def normalize_language(
    value: object, default: AppLanguage = FALLBACK_LANGUAGE
) -> AppLanguage:
    """Map any accepted spelling to an :class:`AppLanguage`.

    Accepts the enum itself, ``"zh_CN"``, ``"zh"``, ``"zh-CN"``, ``"zh_Hans"``,
    ``"en"``, ``"en_US"`` … (case-insensitive).  Anything else gives ``default``.
    """
    if isinstance(value, AppLanguage):
        return value
    code = str(getattr(value, "value", value) or "").strip().lower().replace("-", "_")
    if code.startswith("zh"):
        return AppLanguage.CHINESE
    if code.startswith("en"):
        return AppLanguage.ENGLISH
    return default


def system_language() -> AppLanguage:
    """First-run language: follow the OS locale.

    Chinese locales give Chinese, any other identified language gives English
    (the source language), and an undetermined ``C`` locale gives the fallback.
    """
    locale = QLocale.system()
    language = locale.language()
    if language == QLocale.Language.Chinese:
        return AppLanguage.CHINESE
    if language in (QLocale.Language.C, QLocale.Language.AnyLanguage):
        return FALLBACK_LANGUAGE
    return AppLanguage.ENGLISH
