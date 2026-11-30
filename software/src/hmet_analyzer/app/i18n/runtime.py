"""Process-wide Qt translator and QML engine retranslation.

English is the source language of every ``qsTr()`` / ``tr()`` string.  The
English catalogue ``translations/hmet_en.qm`` only carries plural forms
(``%n task(s)`` -> ``1 task`` / ``2 tasks``); ``hmet_zh_CN.qm`` carries the full
Chinese text.  The active language's catalogue is installed on the
``QCoreApplication``.  Every QML engine configured through
``hmet_analyzer.app.qml.engine.configure_engine`` is registered here and
re-evaluates its ``qsTr()`` bindings when the language changes.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QTranslator, Signal
from PySide6.QtQml import QQmlEngine

from hmet_analyzer.app.i18n.language import AppLanguage, normalize_language
from hmet_analyzer.infrastructure.logging.logger import log_event

TRANSLATIONS_DIR = Path(__file__).resolve().parent / "translations"
CATALOGUE_BASENAME = "hmet"

# Strong references: an engine owned by a QQuickWidget is C++-owned, so its
# Python wrapper may be collected while the engine lives.  Entries leave on
# ``destroyed``.
_engines: dict[int, QQmlEngine] = {}
_translator: QTranslator | None = None
_active: AppLanguage = AppLanguage.ENGLISH
_installed_for: AppLanguage | None = None  # language of the installed catalogue


class _LanguageNotifier(QObject):
    """Emits ``changed`` after a new catalogue is active and QML is retranslated."""

    changed = Signal(object)


_notifier: _LanguageNotifier | None = None


def language_notifier() -> _LanguageNotifier:
    """Process-wide signal source for Python-built text (view-models, models)."""
    global _notifier
    if _notifier is None:
        _notifier = _LanguageNotifier()
    return _notifier


def refresh_text_properties(obj: QObject) -> None:
    """Re-emit every argument-free notify signal of ``obj``'s Qt properties.

    QML re-reads each property, so getters that call ``tr()`` return the new
    language.  Text cached in attributes must be rebuilt by the owner first.
    """
    meta = obj.metaObject()
    emitted: set[bytes] = set()
    for index in range(meta.propertyCount()):  # base-class properties included
        prop = meta.property(index)
        if not prop.hasNotifySignal():
            continue
        signal = prop.notifySignal()
        name = bytes(signal.name().data())
        if signal.parameterCount() or name in emitted:
            continue
        emitted.add(name)
        getattr(obj, name.decode()).emit()


def catalogue_path(language: AppLanguage) -> Path:
    return TRANSLATIONS_DIR / f"{CATALOGUE_BASENAME}_{language.value}.qm"


def active_language() -> AppLanguage:
    """The language whose catalogue is currently installed."""
    return _active


def _sync_engine_theme_language(qml_engine: QQmlEngine, language: AppLanguage) -> None:
    """Keep ``Theme.uiLanguage`` in sync with the active application language."""
    try:
        theme = qml_engine.singletonInstance("Theme", "Theme")
    except Exception:
        return
    if theme is not None:
        theme.setProperty("uiLanguage", language.value)


def register_engine(qml_engine: QQmlEngine) -> None:
    """Retranslate ``engine`` on every later language change."""
    key = id(qml_engine)
    if key in _engines:
        _sync_engine_theme_language(qml_engine, _active)
        return
    _engines[key] = qml_engine
    qml_engine.destroyed.connect(lambda *_args, k=key: _engines.pop(k, None))
    _sync_engine_theme_language(qml_engine, _active)


def activate_language(language: object) -> AppLanguage:
    """Install the catalogue for ``language`` and retranslate live QML engines.

    Idempotent: activating the active language does nothing.  Without a
    ``QCoreApplication`` the choice is remembered and nothing is installed;
    call again once the application exists.
    """
    global _translator, _active, _installed_for
    selected = normalize_language(language)
    app = QCoreApplication.instance()
    if app is None:
        _active = selected
        return selected
    if selected == _installed_for:
        return selected

    if _translator is not None:
        app.removeTranslator(_translator)
        _translator = None
    translator = QTranslator(app)
    path = catalogue_path(selected)
    if translator.load(str(path)):
        app.installTranslator(translator)
        _translator = translator
    else:
        # English still works without its (plural-only) catalogue.
        if selected != AppLanguage.ENGLISH:
            log_event(
                "i18n.catalogue_missing",
                "UI translation catalogue could not be loaded; showing source text",
                level="WARNING",
                language=selected.value,
                path=str(path),
            )
    _installed_for = selected
    _active = selected
    from hmet_analyzer.app.theme.fonts import apply_language_font_weight

    apply_language_font_weight(selected)
    for key, qml_engine in list(_engines.items()):
        try:
            _sync_engine_theme_language(qml_engine, selected)
            qml_engine.retranslate()
        except RuntimeError:  # the C++ engine was already destroyed
            _engines.pop(key, None)
    language_notifier().changed.emit(selected)
    return selected
