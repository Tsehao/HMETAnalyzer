"""Application-level preference service: validate, persist, and load.

The service owns the CLEAN→DIRTY→SAVING contract of the future settings UI:
a candidate payload is fully validated before it touches the store, the store
write is atomic at the QSettings layer (sync + status check), and failures
propagate as exceptions so callers can keep the last committed configuration
and a retryable draft instead of showing a fake success.
"""

from __future__ import annotations

from dataclasses import dataclass

from hmet_analyzer.application.dto.app_preferences import (
    AppPreferences,
    PreferenceValidationResult,
    normalize_preferences,
    validate_preferences,
)
from hmet_analyzer.infrastructure.qsettings_preferences_store import (
    PreferenceStoreError,
    QSettingsAppPreferencesStore,
)


@dataclass(frozen=True)
class AppSettingsLoadResult:
    """Loaded preferences plus how they were recovered."""

    preferences: AppPreferences
    legacy_migrated: bool = False
    load_error: str | None = None


class AppSettingsService:
    """Application-level settings facade (plan §5: not tied to any project engine)."""

    def __init__(self, store: QSettingsAppPreferencesStore) -> None:
        self._store = store

    def builtin_defaults(self) -> AppPreferences:
        return AppPreferences()

    def load(self) -> AppSettingsLoadResult:
        preferences, legacy_migrated = self._store.load()
        return AppSettingsLoadResult(
            preferences=preferences,
            legacy_migrated=legacy_migrated,
            load_error=self._store.last_load_error,
        )

    def validate(self, prefs: AppPreferences) -> PreferenceValidationResult:
        return validate_preferences(normalize_preferences(prefs))

    def save(self, prefs: AppPreferences) -> AppPreferences:
        """Validate, normalize, and persist.  Raises on any blocking problem.

        The committed value is the normalized payload, so reloads always see
        exactly what was validated.
        """
        normalized = normalize_preferences(prefs)
        result = validate_preferences(normalized)
        if not result.is_valid:
            raise PreferenceStoreError(
                "; ".join(f"{issue.field_path}: {issue.message}" for issue in result.issues)
            )
        self._store.save(normalized)
        return normalized

    def save_or_keep(self, prefs: AppPreferences) -> tuple[AppPreferences | None, str | None]:
        """Save and translate every failure into ``(None, error_message)``.

        Convenience for GUI callers that keep a retryable draft; the store is
        never left with a partially written payload.
        """
        try:
            return self.save(prefs), None
        except PreferenceStoreError as error:
            return None, str(error)
