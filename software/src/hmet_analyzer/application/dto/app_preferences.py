"""Versioned application-level preferences shared by every workspace.

These DTOs are the typed contract behind the future Settings workspace.
They deliberately contain *no* Qt types so they can be validated, persisted,
and consumed from any layer.  Consumers are wired incrementally:

- ``video.decode_mode`` is consumed today by the four video decoders via
  ``bootstrap`` (previously a bare ``QSettings`` key).
- The remaining groups are forward-declared so later batches can wire real
  consumers without another schema migration.  A field without a consumer
  must not appear in the visible settings UI (reconstruction plan §1).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from PySide6.QtCore import QCoreApplication

# ---------------------------------------------------------------------------
# Schema version.  Bump when a persisted payload changes shape and add the
# corresponding migration in the preferences store.
# ---------------------------------------------------------------------------
APP_PREFERENCES_SCHEMA_VERSION = 1

# External-video discovery fallbacks that shipped with the original
# per-consumer hardcoding (plan §4.2).  Stored as extension-less basenames.
DEFAULT_EXTERNAL_VIDEO_NAMES: tuple[str, ...] = (
    "sceneaction",
    "actionview",
    "action",
    "external",
    "external_camera",
)

DEFAULT_EXTERNAL_VIDEO_LABEL = "外部相机"

# New Sync runs default to lightweight previews; explicit saved profiles win.
# Cross-fixation keyframe reuse is the fastest mode (adjacent fixations within
# 1 s reuse the MASt3R match via bidirectional optical-flow validation).
SYNC_DEFAULT_MAPPING_PHASE = "P0"
SYNC_DEFAULT_MAPPING_MODE = "cross_fixation_keyframe_mast3r"
SYNC_DEFAULT_OUTPUT_PROFILE = "preview"
SYNC_DEFAULT_RANSAC_THRESHOLD_NORM = 0.025
SYNC_RANSAC_THRESHOLD_NORM_MIN = 0.010
SYNC_RANSAC_THRESHOLD_NORM_MAX = 0.050
# MASt3R matching (2026-12-03): 384 px + FP16 halves the cost per match, so the
# adaptive budget makes about twice as many matches at the same run time.
SYNC_MAST3R_INPUT_SIZES = (256, 384, 512)
SYNC_DEFAULT_MAST3R_INPUT_SIZE = 384
SYNC_MAST3R_PRECISIONS = ("fp16", "fp32")
SYNC_DEFAULT_MAST3R_PRECISION = "fp16"

# AOI V3 defaults mirror Page6's current production values (plan §4.4).
AOI_DEFAULT_COVERAGE_MODE = "slow"  # 25% -> slow, 50% -> medium, 100% -> fast
AOI_DEFAULT_SHORTLIST_MAX_PER_FRAME = 4
# 0.60: Frame-AOI matches scoring 0.40-0.60 were mostly gazes on the road /
# mirror / cluster (recording 790 audit, 2026-11-03).
AOI_DEFAULT_MATCHED_SCORE_MINIMUM = 0.60
AOI_DEFAULT_MATCHED_MARGIN_MINIMUM = 0.06

# Keep in sync with infrastructure.ffmpeg.video_decoder.VideoDecodeMode
# (duplicated as literals: application DTOs must not import infrastructure)
# and with app.i18n.AppLanguage (Qt-dependent module).
_SUPPORTED_DECODE_MODES = {"auto", "software_only"}
_SUPPORTED_LANGUAGES = {"zh_CN", "en"}
_SUPPORTED_COVERAGE_MODES = {"slow", "medium", "fast"}
# Keep in sync with app.qml.motion_preference.MOTION_MODES.
_SUPPORTED_MOTION_MODES = {"system", "reduce", "full"}


def normalize_motion_mode(value) -> str:
    text = str(value or "").strip().lower()
    return text if text in _SUPPORTED_MOTION_MODES else "system"


@dataclass(frozen=True)
class GeneralPreferences:
    """Paths and UI language.  Empty string means "use the built-in default"."""

    default_workspace_root: str = ""
    log_root: str = ""
    export_root: str = ""
    # Values are AppLanguage.value ("zh_CN" / "en").
    ui_language: str = "zh_CN"
    gps_basemap_root: str = ""
    # "system" follows the Windows animation setting; "reduce" / "full" override it.
    motion_mode: str = "system"
    # AI assist master switch (top-bar chat, assisted custom import, local model, docs search).
    # Off by default: the app then has no AI entry points and creates no AI services.
    ai_assist_enabled: bool = False
    # Outside AI tools over local HTTP MCP (Settings > AI assistant > External connection).
    # Off by default; runs only while AI assist is on. Port 0 = not chosen yet. The access
    # key is made on first use and kept, so a client's saved configuration stays valid.
    external_mcp_enabled: bool = False
    external_mcp_port: int = 0
    external_mcp_key: str = ""


@dataclass(frozen=True)
class VideoPreferences:
    decode_mode: str = "auto"
    auto_discover_external_video: bool = True
    external_video_names: tuple[str, ...] = field(
        default_factory=lambda: DEFAULT_EXTERNAL_VIDEO_NAMES
    )
    external_video_label: str = DEFAULT_EXTERNAL_VIDEO_LABEL


@dataclass(frozen=True)
class SyncPreferences:
    mapping_phase: str = SYNC_DEFAULT_MAPPING_PHASE
    mapping_mode: str = SYNC_DEFAULT_MAPPING_MODE
    mapping_output_profile: str = SYNC_DEFAULT_OUTPUT_PROFILE
    enable_cotracker: bool = False
    local_homography_ransac_threshold_norm: float = SYNC_DEFAULT_RANSAC_THRESHOLD_NORM
    mast3r_input_size: int = SYNC_DEFAULT_MAST3R_INPUT_SIZE
    mast3r_precision: str = SYNC_DEFAULT_MAST3R_PRECISION
    initial_window_sec: float = 15.0
    enable_checkpoints: bool = True
    checkpoint_interval_sec: float = 120.0
    min_motion_sigma: float = 2.0


@dataclass(frozen=True)
class AoiPreferences:
    coverage_mode: str = AOI_DEFAULT_COVERAGE_MODE
    spatial_shortlist_max_per_frame: int = AOI_DEFAULT_SHORTLIST_MAX_PER_FRAME
    matched_score_minimum: float = AOI_DEFAULT_MATCHED_SCORE_MINIMUM
    matched_margin_minimum: float = AOI_DEFAULT_MATCHED_MARGIN_MINIMUM


@dataclass(frozen=True)
class ResourcePreferences:
    """Optional VRAM planning budget in MiB.  ``None`` means automatic."""

    vram_budget_mib: int | None = None


# Settings "model import" group schema (plan §7): one record per verified
# local checkpoint link, keyed by the stable ``<manifest>:<path>`` asset key.
# Kept inside the outer payload schema v1: the group is additive and old
# payloads without it deserialize to empty links.
MODEL_IMPORT_LINKS_SCHEMA_VERSION = 1
DEFAULT_LLM_VRAM_CAP_MIB_PREF = 3072
LLM_VRAM_CAP_MIB_MAX = 65536
LLM_DOWNLOAD_SOURCES = ("auto", "huggingface", "modelscope")
LLM_CTX_TOKEN_CHOICES = (2048, 4096, 8192, 16384, 32768)
DEFAULT_LLM_CTX_TOKENS = 8192


@dataclass(frozen=True)
class ModelImportLink:
    """One verified checkpoint link persisted by the import page."""

    path: str = ""
    sha256_verified: bool = False
    linked_at_utc: str = ""


@dataclass(frozen=True)
class ThirdPartySourceLink:
    """One installed third-party GitHub source tree link persisted by settings."""

    path: str = ""
    revision: str = ""
    installed_at_utc: str = ""


@dataclass(frozen=True)
class ModelImportPreferences:
    """Runtime resolver links; empty means "fall back to bundled defaults"."""

    schema_version: int = MODEL_IMPORT_LINKS_SCHEMA_VERSION
    links: dict[str, ModelImportLink] = field(default_factory=dict)
    download_root: str = ""
    third_party_links: dict[str, ThirdPartySourceLink] = field(default_factory=dict)
    # AI assistant: graphics memory limit for the local model (MiB) and download site.
    llm_vram_cap_mib: int = DEFAULT_LLM_VRAM_CAP_MIB_PREF
    llm_download_source: str = "auto"
    # Models the Start button loads: chat model key ("" = the recommended one), whether the
    # docs search (embedding) model is loaded too, and the chat context size in tokens.
    llm_chat_model: str = ""
    llm_load_embedding: bool = True
    llm_ctx_tokens: int = DEFAULT_LLM_CTX_TOKENS


@dataclass(frozen=True)
class AppPreferences:
    """Complete, immutable application preference payload."""

    general: GeneralPreferences = field(default_factory=GeneralPreferences)
    video: VideoPreferences = field(default_factory=VideoPreferences)
    sync: SyncPreferences = field(default_factory=SyncPreferences)
    aoi: AoiPreferences = field(default_factory=AoiPreferences)
    resources: ResourcePreferences = field(default_factory=ResourcePreferences)
    model_import: ModelImportPreferences = field(default_factory=ModelImportPreferences)
    schema_version: int = APP_PREFERENCES_SCHEMA_VERSION

    def with_general(self, **changes) -> AppPreferences:
        return replace(self, general=replace(self.general, **changes))

    def with_video(self, **changes) -> AppPreferences:
        return replace(self, video=replace(self.video, **changes))

    def with_sync(self, **changes) -> AppPreferences:
        return replace(self, sync=replace(self.sync, **changes))

    def with_aoi(self, **changes) -> AppPreferences:
        return replace(self, aoi=replace(self.aoi, **changes))

    def with_model_import(self, **changes) -> AppPreferences:
        return replace(self, model_import=replace(self.model_import, **changes))


# ---------------------------------------------------------------------------
# Validation results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PreferenceValidationIssue:
    """One blocking problem with a candidate preference payload."""

    field_path: str
    message: str


@dataclass(frozen=True)
class PreferenceValidationResult:
    issues: tuple[PreferenceValidationIssue, ...] = field(default_factory=tuple)

    @property
    def is_valid(self) -> bool:
        return not self.issues


# ---------------------------------------------------------------------------
# Normalization + validation
# ---------------------------------------------------------------------------


def _as_int(value: object, fallback: int) -> int:
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return fallback


def _normalize_port(value: object) -> int:
    """0 (not chosen) or an unprivileged TCP port."""
    number = _as_int(value, 0)
    return number if 1024 <= number <= 65535 else 0


def _normalize_llm_source(value: object) -> str:
    clean = str(value or "").strip().lower()
    return clean if clean in LLM_DOWNLOAD_SOURCES else "auto"


def _normalize_llm_ctx(value: object) -> int:
    number = _as_int(value, DEFAULT_LLM_CTX_TOKENS)
    return number if number in LLM_CTX_TOKEN_CHOICES else DEFAULT_LLM_CTX_TOKENS


def _normalize_optional_directory(value: str) -> str:
    """Trim a directory preference; empty stays empty (built-in default)."""
    return str(value or "").strip()


def _validate_optional_directory(
    issues: list[PreferenceValidationIssue],
    field_path: str,
    value: str,
) -> None:
    if not value:
        return
    candidate = Path(value)
    if not candidate.is_absolute():
        issues.append(
            PreferenceValidationIssue(
                field_path=field_path,
                message=QCoreApplication.translate("GeneralPreferences", "Must be an absolute path (current value: {value})").format(value=value),
            )
        )
    if ".." in candidate.parts:
        issues.append(
            PreferenceValidationIssue(
                field_path=field_path,
                message=QCoreApplication.translate("GeneralPreferences", "The path must not contain “..”"),
            )
        )


def normalize_video_names(raw_names) -> tuple[str, ...]:
    """Clean the external-video basename list: strip, dedupe, keep order.

    Entries with path separators or ``..`` are dropped here; they are also
    reported as validation issues by :func:`validate_preferences` when the
    caller needs the blocking report.
    """
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw_name in raw_names or ():
        name = str(raw_name or "").strip()
        if not name:
            continue
        lowered = name.lower()
        if any(separator in lowered for separator in ("/", "\\", ":")):
            continue
        if ".." in lowered:
            continue
        if lowered not in seen:
            seen.add(lowered)
            cleaned.append(lowered)
    return tuple(cleaned)


def normalize_mast3r_input_size(value) -> int:
    """A supported MASt3R input size; anything else (old or hand-edited settings) uses the default."""
    try:
        size = int(value)
    except (TypeError, ValueError):
        return SYNC_DEFAULT_MAST3R_INPUT_SIZE
    return size if size in SYNC_MAST3R_INPUT_SIZES else SYNC_DEFAULT_MAST3R_INPUT_SIZE


def normalize_mast3r_precision(value) -> str:
    precision = str(value or "").strip().lower()
    return precision if precision in SYNC_MAST3R_PRECISIONS else SYNC_DEFAULT_MAST3R_PRECISION


def normalize_preferences(prefs: AppPreferences) -> AppPreferences:
    """Return a trimmed, canonical copy of ``prefs`` (no validation)."""
    general = replace(
        prefs.general,
        default_workspace_root=_normalize_optional_directory(
            prefs.general.default_workspace_root
        ),
        log_root=_normalize_optional_directory(prefs.general.log_root),
        export_root=_normalize_optional_directory(prefs.general.export_root),
        gps_basemap_root=_normalize_optional_directory(prefs.general.gps_basemap_root),
        ui_language=str(prefs.general.ui_language or "zh_CN").strip(),
        motion_mode=normalize_motion_mode(prefs.general.motion_mode),
        ai_assist_enabled=bool(prefs.general.ai_assist_enabled),
        external_mcp_enabled=bool(prefs.general.external_mcp_enabled),
        external_mcp_port=_normalize_port(prefs.general.external_mcp_port),
        external_mcp_key=str(prefs.general.external_mcp_key or "").strip(),
    )
    label = str(prefs.video.external_video_label or "").strip()
    video = replace(
        prefs.video,
        decode_mode=str(prefs.video.decode_mode or "auto").strip().lower(),
        external_video_names=normalize_video_names(prefs.video.external_video_names),
        external_video_label=label or DEFAULT_EXTERNAL_VIDEO_LABEL,
    )
    sync = replace(
        prefs.sync,
        mapping_phase=str(prefs.sync.mapping_phase or "P0").strip().upper(),
        mapping_mode=str(prefs.sync.mapping_mode or SYNC_DEFAULT_MAPPING_MODE).strip().lower(),
        mapping_output_profile=str(prefs.sync.mapping_output_profile or "").strip(),
        enable_cotracker=(
            str(prefs.sync.mapping_mode or SYNC_DEFAULT_MAPPING_MODE).strip().lower()
            in {"visual_control_cotracker", "legacy_anchor_tracking"}
        ),
        mast3r_input_size=normalize_mast3r_input_size(prefs.sync.mast3r_input_size),
        mast3r_precision=normalize_mast3r_precision(prefs.sync.mast3r_precision),
    )
    aoi = replace(
        prefs.aoi,
        coverage_mode=str(prefs.aoi.coverage_mode or AOI_DEFAULT_COVERAGE_MODE)
        .strip()
        .lower(),
        spatial_shortlist_max_per_frame=int(prefs.aoi.spatial_shortlist_max_per_frame),
    )
    budget = prefs.resources.vram_budget_mib
    resources = replace(
        prefs.resources,
        vram_budget_mib=None if budget is None else int(budget),
    )
    links = {
        str(key).strip(): replace(
            link,
            path=str(link.path or "").strip(),
        )
        for key, link in dict(prefs.model_import.links or {}).items()
        if str(key).strip() and str(link.path or "").strip()
    }
    third_party_links = {
        str(key).strip(): replace(
            link,
            path=str(link.path or "").strip(),
            revision=str(getattr(link, "revision", "") or "").strip(),
        )
        for key, link in dict(getattr(prefs.model_import, "third_party_links", {}) or {}).items()
        if str(key).strip() and str(getattr(link, "path", "") or "").strip()
    }
    model_import = replace(
        prefs.model_import,
        links=links,
        download_root=_normalize_optional_directory(
            getattr(prefs.model_import, "download_root", "")
        ),
        third_party_links=third_party_links,
        llm_vram_cap_mib=min(LLM_VRAM_CAP_MIB_MAX, max(0, _as_int(getattr(prefs.model_import, "llm_vram_cap_mib", DEFAULT_LLM_VRAM_CAP_MIB_PREF), DEFAULT_LLM_VRAM_CAP_MIB_PREF))),
        llm_download_source=_normalize_llm_source(getattr(prefs.model_import, "llm_download_source", "auto")),
        llm_chat_model=str(getattr(prefs.model_import, "llm_chat_model", "") or "").strip(),
        llm_load_embedding=getattr(prefs.model_import, "llm_load_embedding", True) is not False,
        llm_ctx_tokens=_normalize_llm_ctx(getattr(prefs.model_import, "llm_ctx_tokens", DEFAULT_LLM_CTX_TOKENS)),
    )
    return replace(
        prefs,
        general=general,
        video=video,
        sync=sync,
        aoi=aoi,
        resources=resources,
        model_import=model_import,
    )


def validate_preferences(prefs: AppPreferences) -> PreferenceValidationResult:
    """Return every blocking problem with ``prefs``; empty tuple means valid."""
    issues: list[PreferenceValidationIssue] = []

    general = prefs.general
    for field_path, value in (
        ("general.default_workspace_root", general.default_workspace_root),
        ("general.log_root", general.log_root),
        ("general.export_root", general.export_root),
        ("general.gps_basemap_root", general.gps_basemap_root),
    ):
        _validate_optional_directory(issues, field_path, value)
    if general.ui_language not in _SUPPORTED_LANGUAGES:
        issues.append(
            PreferenceValidationIssue(
                field_path="general.ui_language",
                message=QCoreApplication.translate("GeneralPreferences", "Unsupported language ({ui_language})").format(ui_language=general.ui_language),
            )
        )

    if prefs.video.decode_mode not in _SUPPORTED_DECODE_MODES:
        issues.append(
            PreferenceValidationIssue(
                field_path="video.decode_mode",
                message=QCoreApplication.translate("GeneralPreferences", "Unsupported decoding preference ({decode_mode})").format(decode_mode=prefs.video.decode_mode),
            )
        )
    for raw_name in prefs.video.external_video_names:
        lowered = str(raw_name).lower()
        if any(separator in lowered for separator in ("/", "\\", ":")) or ".." in lowered:
            issues.append(
                PreferenceValidationIssue(
                    field_path="video.external_video_names",
                    message=QCoreApplication.translate("GeneralPreferences", "Search names must not contain path separators or “..” ({raw_name})").format(raw_name=raw_name),
                )
            )

    sync = prefs.sync
    if sync.mapping_phase not in {"P0", "P2"}:
        issues.append(
            PreferenceValidationIssue(
                field_path="sync.mapping_phase",
                message=QCoreApplication.translate("GeneralPreferences", "Unsupported mapping phase ({mapping_phase})").format(mapping_phase=sync.mapping_phase),
            )
        )
    if sync.mapping_mode not in {
        "samplewise_mast3r",
        "keyframe_mast3r",
        "cross_fixation_keyframe_mast3r",
        "visual_control_cotracker",
        "legacy_anchor_tracking",
    }:
        issues.append(
            PreferenceValidationIssue(
                field_path="sync.mapping_mode",
                message=QCoreApplication.translate("GeneralPreferences", "Unsupported spatial mapping mode ({mapping_mode})").format(mapping_mode=sync.mapping_mode),
            )
        )
    if not sync.mapping_output_profile:
        issues.append(
            PreferenceValidationIssue(
                field_path="sync.mapping_output_profile",
                message=QCoreApplication.translate("GeneralPreferences", "The output profile must not be empty"),
            )
        )
    threshold = float(sync.local_homography_ransac_threshold_norm)
    if not SYNC_RANSAC_THRESHOLD_NORM_MIN <= threshold <= SYNC_RANSAC_THRESHOLD_NORM_MAX:
        issues.append(
            PreferenceValidationIssue(
                field_path="sync.local_homography_ransac_threshold_norm",
                message=(
                    QCoreApplication.translate("GeneralPreferences", "The P2 RANSAC threshold must be between {SYNC_RANSAC_THRESHOLD_NORM_MIN} and {SYNC_RANSAC_THRESHOLD_NORM_MAX}").format(SYNC_RANSAC_THRESHOLD_NORM_MIN=SYNC_RANSAC_THRESHOLD_NORM_MIN, SYNC_RANSAC_THRESHOLD_NORM_MAX=SYNC_RANSAC_THRESHOLD_NORM_MAX)
                ),
            )
        )

    aoi = prefs.aoi
    if aoi.coverage_mode not in _SUPPORTED_COVERAGE_MODES:
        issues.append(
            PreferenceValidationIssue(
                field_path="aoi.coverage_mode",
                message=QCoreApplication.translate("GeneralPreferences", "Unsupported coverage mode ({coverage_mode})").format(coverage_mode=aoi.coverage_mode),
            )
        )
    if int(aoi.spatial_shortlist_max_per_frame) < 1:
        issues.append(
            PreferenceValidationIssue(
                field_path="aoi.spatial_shortlist_max_per_frame",
                message=QCoreApplication.translate("GeneralPreferences", "The candidate cap per frame must be at least 1"),
            )
        )
    for field_path, value in (
        ("aoi.matched_score_minimum", aoi.matched_score_minimum),
        ("aoi.matched_margin_minimum", aoi.matched_margin_minimum),
    ):
        if not 0.0 <= float(value) <= 1.0:
            issues.append(
                PreferenceValidationIssue(
                    field_path=field_path,
                    message=QCoreApplication.translate("GeneralPreferences", "The value must be between 0 and 1"),
                )
            )

    budget = prefs.resources.vram_budget_mib
    if budget is not None and int(budget) < 128:
        issues.append(
            PreferenceValidationIssue(
                field_path="resources.vram_budget_mib",
                message=QCoreApplication.translate("GeneralPreferences", "The VRAM budget must be at least 128 MiB"),
            )
        )

    for key, link in dict(prefs.model_import.links or {}).items():
        if not str(key).strip():
            issues.append(
                PreferenceValidationIssue(
                    field_path="model_import.links",
                    message=QCoreApplication.translate("GeneralPreferences", "The model link key must not be empty"),
                )
            )
            continue
        path = str(link.path or "").strip()
        if not path:
            issues.append(
                PreferenceValidationIssue(
                    field_path=f"model_import.links.{key}",
                    message=QCoreApplication.translate("GeneralPreferences", "The model link path must not be empty"),
                )
            )
        elif not Path(path).is_absolute() or ".." in Path(path).parts:
            issues.append(
                PreferenceValidationIssue(
                    field_path=f"model_import.links.{key}",
                    message=QCoreApplication.translate("GeneralPreferences", "A model link must be an absolute path (current value: {path})").format(path=path),
                )
            )

    cap = getattr(prefs.model_import, "llm_vram_cap_mib", DEFAULT_LLM_VRAM_CAP_MIB_PREF)
    if not isinstance(cap, int) or not 0 <= cap <= LLM_VRAM_CAP_MIB_MAX:
        issues.append(
            PreferenceValidationIssue(
                field_path="model_import.llm_vram_cap_mib",
                message=QCoreApplication.translate("GeneralPreferences", "The model graphics memory limit must be between 0 and 65536 MiB"),
            )
        )
    if getattr(prefs.model_import, "llm_download_source", "auto") not in LLM_DOWNLOAD_SOURCES:
        issues.append(
            PreferenceValidationIssue(
                field_path="model_import.llm_download_source",
                message=QCoreApplication.translate("GeneralPreferences", "The model download source must be auto, huggingface or modelscope"),
            )
        )

    _validate_optional_directory(
        issues,
        "model_import.download_root",
        getattr(prefs.model_import, "download_root", ""),
    )
    for key, link in dict(
        getattr(prefs.model_import, "third_party_links", {}) or {}
    ).items():
        if not str(key).strip():
            issues.append(
                PreferenceValidationIssue(
                    field_path="model_import.third_party_links",
                    message=QCoreApplication.translate("GeneralPreferences", "The model link key must not be empty"),
                )
            )
            continue
        path = str(getattr(link, "path", "") or "").strip()
        if not path:
            issues.append(
                PreferenceValidationIssue(
                    field_path=f"model_import.third_party_links.{key}",
                    message=QCoreApplication.translate("GeneralPreferences", "The model link path must not be empty"),
                )
            )
        elif not Path(path).is_absolute() or ".." in Path(path).parts:
            issues.append(
                PreferenceValidationIssue(
                    field_path=f"model_import.third_party_links.{key}",
                    message=QCoreApplication.translate("GeneralPreferences", "A model link must be an absolute path (current value: {path})").format(path=path),
                )
            )

    return PreferenceValidationResult(issues=tuple(issues))
