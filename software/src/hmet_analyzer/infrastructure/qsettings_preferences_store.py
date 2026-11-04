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

from PySide6.QtCore import QSettings

from hmet_analyzer.application.dto.app_preferences import (
    AOI_DEFAULT_MATCHED_SCORE_MINIMUM,
    AoiPreferences,
    AppPreferences,
    GeneralPreferences,
    ModelImportLink,
    ModelImportPreferences,
    ResourcePreferences,
    SyncPreferences,
    VideoPreferences,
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
                self._last_load_error = f"偏好记录损坏，已回退内建默认值（{error}）"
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
        return AppPreferences(), False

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
            raise PreferenceStoreError("偏好写入失败（底层存储返回错误）")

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
                "links": {
                    str(key): {
                        "path": str(link.path),
                        "sha256_verified": bool(link.sha256_verified),
                        "linked_at_utc": str(link.linked_at_utc),
                    }
                    for key, link in dict(prefs.model_import.links or {}).items()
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

        return AppPreferences(
            general=GeneralPreferences(
                default_workspace_root=str(general.get("default_workspace_root", "")),
                log_root=str(general.get("log_root", "")),
                export_root=str(general.get("export_root", "")),
                ui_language=str(general.get("ui_language", "zh_CN")),
                gps_basemap_root=str(general.get("gps_basemap_root", "")),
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
            model_import=ModelImportPreferences(links=links),
        )
