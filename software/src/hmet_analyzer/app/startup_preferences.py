"""Startup-early preference reads (settings reconstruction plan step 2).

``main.py`` resolves the log directory before the QApplication, the engine,
and the settings service exist.  This module deliberately keeps that path
tiny: construct a throwaway QSettings handle, read the persisted general
preferences, and hand the log root to ``setup_logging``.

Precedence (plan §5): explicit environment override wins, then the saved
preference, then the logger's built-in per-user default.  Any read failure
silently falls back to the built-in behaviour — logging must never fail
because preferences are unreadable.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QSettings

from hmet_analyzer.application.dto.app_preferences import AppPreferences

_LOG_ENV_OVERRIDES = ("HMET_LOG_DIR", "HMET_ANALYZER_LOG_DIR")


def load_startup_preferences(settings: QSettings | None = None) -> AppPreferences:
    """Read the persisted preferences with full fallback to built-ins."""
    handle = settings or QSettings("HMET", "HMET Analyzer")
    from hmet_analyzer.infrastructure.qsettings_preferences_store import (
        QSettingsAppPreferencesStore,
    )

    try:
        return QSettingsAppPreferencesStore(handle).load()[0]
    except Exception:  # pragma: no cover - logging must survive any read error
        return AppPreferences()


def preferred_log_dir(prefs: AppPreferences) -> str | None:
    """Return the preferred log directory, honouring environment overrides."""
    for override in _LOG_ENV_OVERRIDES:
        if os.environ.get(override):
            return None
    preferred = prefs.general.log_root.strip()
    return preferred or None
