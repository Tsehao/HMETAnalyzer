"""QSettings-backed persistence for the versioned application preferences.

The HMET ``QSettings("HMET", "HMET Analyzer")`` namespace stays the single
application-preference store.  The complete payload is kept as one versioned
JSON entry so future schema bumps have an explicit migration point.

Legacy compatibility: the decode preference used to live in the top-level
``video_decode_mode`` key written directly by ``bootstrap``.  The store reads
that key when no versioned payload exists and removes it on the next save so
the two storage shapes can never diverge (plan §5: no dual master storage).
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QCoreApplication, QLocale, QSettings

from hmet_analyzer.application.dto.app_preferences import (
    AOI_DEFAULT_MATCHED_SCORE_MINIMUM,
    AoiPreferences,
    AppPreferences,
    GeneralPreferences,
    ModelImportLink,
    ModelImportPreferences,
    ResourcePreferences,
    SyncPreferences,
    ThirdPartySourceLink,
    VideoPreferences,
    normalize_mast3r_input_size,
    normalize_mast3r_precision,
)
from hmet_analyzer.infrastructure.ffmpeg.video_decoder import VideoDecodeMode

_PREFERENCES_KEY = "app_preferences/payload"
_LEGACY_DECODE_KEY = "video_decode_mode"


class PreferenceStoreError(RuntimeError):
    """Raised when the preference payload cannot be read or persisted."""


def _decode_mode_from_legacy(raw: Any) -> str | None:
    value = str(raw or "").strip().lower()
    if value in {mode.value for mode in VideoDecodeMode}:
        return value
    return None


def _first_run_language() -> str:
    """``"zh_CN"`` for a Chinese system locale, ``"en"`` for any other known one.

    Mirrors ``hmet_analyzer.app.i18n.system_language`` (not imported here so
    the infrastructure layer does not depend on the app package).
    """
    language = QLocale.system().language()
    if language == QLocale.Language.Chinese:
        return "zh_CN"
    if language in (QLocale.Language.C, QLocale.Language.AnyLanguage):
        return GeneralPreferences().ui_language
    return "en"


def _first_run_preferences() -> AppPreferences:
    defaults = AppPreferences()
    return replace(
        defaults, general=replace(defaults.general, ui_language=_first_run_language())
    )


def _int_or(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


class QSettingsAppPreferencesStore:
    """Load/save the versioned preference payload through one QSettings handle."""

    def __init__(self, settings: QSettings) -> None:
        self._settings = settings

    # -- read --------------------------------------------------------------
    def load(self) -> tuple[AppPreferences, bool]:
        """Return ``(preferences, legacy_migrated)``.

        ``legacy_migrated`` is True when the payload was recovered from the
        old top-level ``video_decode_mode`` key.  Corrupt or unparseable
        payloads fall back to the built-in defaults; the caller surfaces the
        reason via :meth:`last_load_error`.
        """
        self._last_load_error: str | None = None
        raw = self._settings.value(_PREFERENCES_KEY)
        if raw:
            try:
                return self._deserialize(raw), False
            except (TypeError, ValueError, KeyError) as error:
                self._last_load_error = QCoreApplication.translate(
                    "QSettingsAppPreferencesStore",
                    "The saved preferences are corrupt; built-in defaults are used ({error})",
                ).format(error=error)
                return AppPreferences(), False

        legacy = self._settings.value(_LEGACY_DECODE_KEY)
        had_legacy = str(legacy or "").strip() != ""
        decode_mode = _decode_mode_from_legacy(legacy)
        if decode_mode is not None:
            return (
                AppPreferences(video=VideoPreferences(decode_mode=decode_mode)),
                True,
            )
        if had_legacy:
            # A legacy key with an unrecognized value still counts as a
            # migration source; the payload just falls back to the defaults.
            self._last_load_error = None
            return AppPreferences(), True
        self._last_load_error = None
        # Nothing saved yet (first run): the UI language follows the system.
        return _first_run_preferences(), False

    @property
    def last_load_error(self) -> str | None:
        return getattr(self, "_last_load_error", None)

    # -- write -------------------------------------------------------------
    def save(self, prefs: AppPreferences) -> None:
        payload = json.dumps(self._serialize(prefs), ensure_ascii=False)
        self._settings.setValue(_PREFERENCES_KEY, payload)
        # Keep the namespace single-source: once the versioned payload exists
        # the pre-migration top-level key must go away.
        if self._settings.contains(_LEGACY_DECODE_KEY):
            self._settings.remove(_LEGACY_DECODE_KEY)
        self._settings.sync()
        if self._settings.status() != QSettings.Status.NoError:
            raise PreferenceStoreError(
                QCoreApplication.translate(
                    "QSettingsAppPreferencesStore",
                    "Saving preferences failed (the storage backend returned an error)",
                )
            )

    # -- payload mapping ---------------------------------------------------
    def _serialize(self, prefs: AppPreferences) -> dict[str, Any]:
        return {
            "schema_version": int(prefs.schema_version),
            "general": {
                "default_workspace_root": prefs.general.default_workspace_root,
                "log_root": prefs.general.log_root,
                "export_root": prefs.general.export_root,
                "ui_language": prefs.general.ui_language,
                "gps_basemap_root": prefs.general.gps_basemap_root,
                "motion_mode": prefs.general.motion_mode,
                "ai_assist_enabled": bool(prefs.general.ai_assist_enabled),
                "external_mcp_enabled": bool(prefs.general.external_mcp_enabled),
                "external_mcp_port": int(prefs.general.external_mcp_port),
                "external_mcp_key": prefs.general.external_mcp_key,
            },
            "video": {
                "decode_mode": prefs.video.decode_mode,
                "auto_discover_external_video": prefs.video.auto_discover_external_video,
                "external_video_names": list(prefs.video.external_video_names),
                "external_video_label": prefs.video.external_video_label,
            },
            "sync": {
                "mapping_phase": prefs.sync.mapping_phase,
                "mapping_mode": prefs.sync.mapping_mode,
                "mapping_output_profile": prefs.sync.mapping_output_profile,
                "enable_cotracker": prefs.sync.enable_cotracker,
                "local_homography_ransac_threshold_norm": float(
                    prefs.sync.local_homography_ransac_threshold_norm
                ),
                "mast3r_input_size": int(prefs.sync.mast3r_input_size),
                "mast3r_precision": str(prefs.sync.mast3r_precision),
                "initial_window_sec": float(prefs.sync.initial_window_sec),
                "enable_checkpoints": bool(prefs.sync.enable_checkpoints),
                "checkpoint_interval_sec": float(prefs.sync.checkpoint_interval_sec),
                "min_motion_sigma": float(prefs.sync.min_motion_sigma),
            },
            "aoi": {
                "coverage_mode": prefs.aoi.coverage_mode,
                "spatial_shortlist_max_per_frame": int(
                    prefs.aoi.spatial_shortlist_max_per_frame
                ),
                "matched_score_minimum": float(prefs.aoi.matched_score_minimum),
                "matched_margin_minimum": float(prefs.aoi.matched_margin_minimum),
            },
            "resources": {
                "vram_budget_mib": prefs.resources.vram_budget_mib,
            },
            "model_import": {
                "schema_version": int(prefs.model_import.schema_version),
                "download_root": str(getattr(prefs.model_import, "download_root", "") or ""),
                "llm_vram_cap_mib": int(getattr(prefs.model_import, "llm_vram_cap_mib", 3072)),
                "llm_download_source": str(getattr(prefs.model_import, "llm_download_source", "auto") or "auto"),
                "llm_chat_model": str(getattr(prefs.model_import, "llm_chat_model", "") or ""),
                "llm_load_embedding": bool(getattr(prefs.model_import, "llm_load_embedding", True)),
                "llm_ctx_tokens": int(getattr(prefs.model_import, "llm_ctx_tokens", 8192)),
                "links": {
                    str(key): {
                        "path": str(link.path),
                        "sha256_verified": bool(link.sha256_verified),
                        "linked_at_utc": str(link.linked_at_utc),
                    }
                    for key, link in dict(prefs.model_import.links or {}).items()
                },
                "third_party_links": {
                    str(key): {
                        "path": str(link.path),
                        "revision": str(link.revision),
                        "installed_at_utc": str(link.installed_at_utc),
                    }
                    for key, link in dict(
                        getattr(prefs.model_import, "third_party_links", {}) or {}
                    ).items()
                },
            },
        }

    def _deserialize(self, raw: str) -> AppPreferences:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
        schema_version = int(payload.get("schema_version", -1))
        if schema_version != 1:
            raise ValueError(f"unsupported schema version {schema_version}")

        general = payload.get("general") or {}
        video = payload.get("video") or {}
        sync = payload.get("sync") or {}
        aoi = payload.get("aoi") or {}
        resources = payload.get("resources") or {}
        model_import = payload.get("model_import") or {}

        decode_mode = str(video.get("decode_mode", "auto")).lower()
        if decode_mode not in {mode.value for mode in VideoDecodeMode}:
            decode_mode = VideoDecodeMode.AUTO.value

        names = video.get("external_video_names")
        names_tuple = (
            tuple(str(item) for item in names)
            if isinstance(names, list)
            else None
        )

        budget = resources.get("vram_budget_mib")
        budget_value = int(budget) if isinstance(budget, int) else None
        mapping_mode = sync.get("mapping_mode")
        if not mapping_mode:
            # Pre-mode settings persisted only `enable_cotracker`; retain that
            # explicit older choice as the named compatibility algorithm.
            mapping_mode = (
                "legacy_anchor_tracking"
                if bool(sync.get("enable_cotracker", False))
                else "keyframe_mast3r"
            )

        # Additive group (schema v1): payloads written before the model-import
        # feature have no "model_import" key and deserialize to empty links.
        raw_links = (
            model_import.get("links")
            if isinstance(model_import, dict)
            else None
        )
        links: dict[str, ModelImportLink] = {}
        if isinstance(raw_links, dict):
            for key, record in raw_links.items():
                if not isinstance(record, dict):
                    continue
                links[str(key)] = ModelImportLink(
                    path=str(record.get("path", "") or ""),
                    sha256_verified=bool(record.get("sha256_verified", False)),
                    linked_at_utc=str(record.get("linked_at_utc", "") or ""),
                )

        raw_tp = (
            model_import.get("third_party_links")
            if isinstance(model_import, dict)
            else None
        )
        tp_links: dict[str, ThirdPartySourceLink] = {}
        if isinstance(raw_tp, dict):
            for key, record in raw_tp.items():
                if not isinstance(record, dict):
                    continue
                tp_links[str(key)] = ThirdPartySourceLink(
                    path=str(record.get("path", "") or ""),
                    revision=str(record.get("revision", "") or ""),
                    installed_at_utc=str(record.get("installed_at_utc", "") or ""),
                )
        download_root = (
            str(model_import.get("download_root", "") or "")
            if isinstance(model_import, dict)
            else ""
        )
        # Files saved before the AI assistant have neither key: the defaults apply.
        llm_cap = _int_or(model_import.get("llm_vram_cap_mib") if isinstance(model_import, dict) else None, 3072)
        llm_source = str(model_import.get("llm_download_source", "auto") if isinstance(model_import, dict) else "auto")
        mi = model_import if isinstance(model_import, dict) else {}
        llm_chat_model = str(mi.get("llm_chat_model", "") or "")
        llm_load_embedding = mi.get("llm_load_embedding", True) is not False
        llm_ctx_tokens = _int_or(mi.get("llm_ctx_tokens"), 8192)

        return AppPreferences(
            general=GeneralPreferences(
                default_workspace_root=str(general.get("default_workspace_root", "")),
                log_root=str(general.get("log_root", "")),
                export_root=str(general.get("export_root", "")),
                ui_language=str(general.get("ui_language", "zh_CN")),
                gps_basemap_root=str(general.get("gps_basemap_root", "")),
                # Older files have no motion_mode: follow the system setting.
                motion_mode=str(general.get("motion_mode", "system")),
                # Older files have no switch: AI assist stays off.
                ai_assist_enabled=general.get("ai_assist_enabled", False) is True,
                external_mcp_enabled=general.get("external_mcp_enabled", False) is True,
                external_mcp_port=_int_or(general.get("external_mcp_port"), 0),
                external_mcp_key=str(general.get("external_mcp_key", "") or ""),
            ),
            video=replace(
                VideoPreferences(decode_mode=decode_mode),
                auto_discover_external_video=bool(
                    video.get("auto_discover_external_video", True)
                ),
                external_video_names=names_tuple
                if names_tuple
                else VideoPreferences().external_video_names,
                external_video_label=str(
                    video.get("external_video_label", "")
                )
                or VideoPreferences().external_video_label,
            ),
            sync=SyncPreferences(
                mapping_phase=str(sync.get("mapping_phase", "P0")),
                mapping_mode=str(mapping_mode),
                mapping_output_profile=str(
                    sync.get("mapping_output_profile", "preview")
                ),
                enable_cotracker=(
                    str(mapping_mode)
                    in {"visual_control_cotracker", "legacy_anchor_tracking"}
                ),
                local_homography_ransac_threshold_norm=float(
                    sync.get(
                        "local_homography_ransac_threshold_norm",
                        SyncPreferences().local_homography_ransac_threshold_norm,
                    )
                ),
                # Missing in settings saved before 2026-12-03: the new defaults apply.
                mast3r_input_size=normalize_mast3r_input_size(sync.get("mast3r_input_size")),
                mast3r_precision=normalize_mast3r_precision(sync.get("mast3r_precision")),
                initial_window_sec=float(sync.get("initial_window_sec", 30.0)),
                enable_checkpoints=bool(sync.get("enable_checkpoints", True)),
                checkpoint_interval_sec=float(sync.get("checkpoint_interval_sec", 300.0)),
                min_motion_sigma=float(sync.get("min_motion_sigma", 2.0)),
            ),
            aoi=AoiPreferences(
                coverage_mode=str(aoi.get("coverage_mode", "slow")),
                spatial_shortlist_max_per_frame=int(
                    aoi.get("spatial_shortlist_max_per_frame", 4)
                ),
                matched_score_minimum=float(
                    aoi.get("matched_score_minimum", AOI_DEFAULT_MATCHED_SCORE_MINIMUM)
                ),
                matched_margin_minimum=float(
                    aoi.get("matched_margin_minimum", 0.06)
                ),
            ),
            resources=ResourcePreferences(vram_budget_mib=budget_value),
            model_import=ModelImportPreferences(
                links=links,
                download_root=download_root,
                third_party_links=tp_links,
                llm_vram_cap_mib=llm_cap,
                llm_download_source=llm_source,
                llm_chat_model=llm_chat_model,
                llm_load_embedding=llm_load_embedding,
                llm_ctx_tokens=llm_ctx_tokens,
            ),
        )
