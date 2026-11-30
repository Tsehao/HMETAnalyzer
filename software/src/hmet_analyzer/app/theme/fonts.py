"""Bundled open-source font registration, FreeType setup, and CJK fallback binding.

Font family stacks are read single-source from ``generated_tokens.FONT`` (which
is generated from ``tokens.json``). Swapping fonts only requires updating
``tokens.json`` (plus ``mockups/tokens.css``), placing the TTF/OTF files under
``app/assets/fonts/``, and re-running ``hmet_analyzer.app.theme.generate``.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any

from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication, QTextLayout
from PySide6.QtQuick import QQuickWindow

from hmet_analyzer.app.theme.generated_tokens import FONT as _THEME_FONT
from hmet_analyzer.infrastructure.logging.logger import log_event

FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"

_GENERIC_CSS_FAMILIES: frozenset[str] = frozenset(
    {
        "sans-serif",
        "serif",
        "monospace",
        "system-ui",
        "ui-sans-serif",
        "ui-monospace",
    }
)
_LEGACY_SUBSTITUTION_ALIASES: tuple[str, ...] = (
    "Segoe UI",
    "Segoe UI Variable Text",
    "Segoe UI Variable Display",
    "Inter",
    "Inter Variable",
    "Inter Display",
    "Arial",
    "Consolas",
    "Courier New",
    "sans-serif",
    "monospace",
)
_CJK_SAFETY_FALLBACKS: tuple[str, ...] = (
    "Microsoft YaHei UI",
    "PingFang SC",
    "Noto Sans SC",
    "Noto Sans CJK SC",
)
_FREETYPE_PLATFORM = "windows:fontengine=freetype"

_registered_families: list[str] | None = None
_substitutions_installed = False


def configure_qt_font_engine() -> str:
    """Configure Windows Qt FreeType font engine before QApplication creation.

    Must run before ``QApplication`` / ``QGuiApplication`` is constructed so Qt
    loads the Windows FreeType QPA font engine instead of GDI/ClearType.
    Existing explicit values (for example ``QT_QPA_PLATFORM=offscreen`` in
    tests) are preserved untouched.
    """
    if sys.platform == "win32" and not os.environ.get("QT_QPA_PLATFORM"):
        os.environ["QT_QPA_PLATFORM"] = _FREETYPE_PLATFORM
    return os.environ.get("QT_QPA_PLATFORM", "")


def _configured_families(token_key: str) -> list[str]:
    raw = _THEME_FONT.get(token_key, ())
    if not isinstance(raw, (list, tuple)):
        return []
    result: list[str] = []
    for entry in raw:
        name = str(entry).strip()
        if not name or name.lower() in _GENERIC_CSS_FAMILIES or name in result:
            continue
        result.append(name)
    return result


def _all_configured_families() -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for key in ("font-sans", "font-display", "font-mono"):
        for name in _configured_families(key):
            lowered = name.lower()
            if lowered not in seen:
                seen.add(lowered)
                ordered.append(name)
    return ordered


def _supports_simplified_chinese(family: str) -> bool:
    systems = QFontDatabase.writingSystems(family)
    if QFontDatabase.WritingSystem.SimplifiedChinese in systems:
        return True
    if systems:
        return False
    probe_font = QFont(family)
    probe_font.setPixelSize(14)
    probe_font.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
    layout = QTextLayout("中设置", probe_font)
    layout.beginLayout()
    layout.createLine()
    layout.endLayout()
    for run in layout.glyphRuns():
        if run.rawFont().familyName().lower() == family.lower():
            return True
    return False


def _available_cjk_fallbacks() -> list[str]:
    installed = set(QFontDatabase.families())
    candidates = [fam for fam in _all_configured_families() if fam in installed]
    cjk = [fam for fam in candidates if _supports_simplified_chinese(fam)]
    if cjk:
        return cjk
    return [fam for fam in _CJK_SAFETY_FALLBACKS if fam in installed]


def _pick_installed(token_key: str, default: str) -> str:
    candidates = _configured_families(token_key)
    if QGuiApplication.instance() is None:
        return candidates[0] if candidates else default
    installed = set(QFontDatabase.families())
    for fam in candidates:
        if fam in installed:
            return fam
    return candidates[0] if candidates else default


def primary_sans_family() -> str:
    """Return the first installed UI sans family from ``generated_tokens.FONT``."""
    return _pick_installed("font-sans", "Nunito")


def primary_mono_family() -> str:
    """Return the first installed monospace family from ``generated_tokens.FONT``."""
    return _pick_installed("font-mono", "JetBrains Mono")


def make_ui_font(
    *,
    pixel_size: int | None = None,
    point_size: int | None = None,
    weight: QFont.Weight | None = None,
    mono: bool = False,
    family: str | None = None,
) -> QFont:
    """Construct a QFont pinned to the unified token stack and vertical hinting."""
    lead = (family or "").strip() or (primary_mono_family() if mono else primary_sans_family())
    fallbacks = _available_cjk_fallbacks() if QGuiApplication.instance() is not None else []
    stack = [lead, *[cjk for cjk in fallbacks if cjk.lower() != lead.lower()]]

    font = QFont()
    font.setFamilies(stack)
    if pixel_size is not None:
        font.setPixelSize(int(pixel_size))
    elif point_size is not None:
        font.setPointSize(int(point_size))
    if weight is not None:
        font.setWeight(weight)
    font.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
    return font


def register_bundled_fonts() -> list[str]:
    """Load bundled TTF/OTF font files into Qt's font database (idempotent)."""
    global _registered_families
    if _registered_families is not None:
        return list(_registered_families)

    families: list[str] = []
    if QGuiApplication.instance() is None:
        return families

    if FONTS_DIR.is_dir():
        font_files = sorted(
            p for p in FONTS_DIR.iterdir()
            if p.is_file() and p.suffix.lower() in (".ttf", ".otf", ".ttc")
        )
        for font_path in font_files:
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            if font_id < 0:
                log_event(
                    "ui.font_load_failed",
                    "Failed to register bundled font file",
                    level="WARNING",
                    path=str(font_path),
                )
                continue
            for fam in QFontDatabase.applicationFontFamilies(font_id):
                if fam and fam not in families:
                    families.append(fam)

    _registered_families = families
    return list(families)


def install_font_substitutions() -> list[str]:
    """Attach CJK sans-serif fallbacks to configured UI/mono families and aliases."""
    global _substitutions_installed
    if QGuiApplication.instance() is None:
        return []
    register_bundled_fonts()
    cjk_fallbacks = _available_cjk_fallbacks()
    if _substitutions_installed:
        return cjk_fallbacks
    if not cjk_fallbacks:
        _substitutions_installed = True
        return []

    targets: list[str] = []
    seen_targets: set[str] = set()
    for fam in (*_all_configured_families(), *_LEGACY_SUBSTITUTION_ALIASES):
        lowered = fam.lower()
        if lowered not in seen_targets:
            seen_targets.add(lowered)
            targets.append(fam)

    for fam in targets:
        existing = {s.lower() for s in QFont.substitutes(fam)}
        missing = [
            cjk
            for cjk in cjk_fallbacks
            if cjk.lower() != fam.lower() and cjk.lower() not in existing
        ]
        if missing:
            QFont.insertSubstitutions(fam, missing)

    _substitutions_installed = True
    return cjk_fallbacks


def _is_chinese_language(language: object) -> bool:
    raw = getattr(language, "value", language)
    return str(raw or "").strip().lower().startswith("zh")


def apply_language_font_weight(
    language: object,
    app: QGuiApplication | None = None,
) -> QFont.Weight:
    """Keep Qt application base weight synced with UI language (500 in zh, 400 in en)."""
    weight = QFont.Weight.Medium if _is_chinese_language(language) else QFont.Weight.Normal
    target_app = app or QGuiApplication.instance()
    if isinstance(target_app, QGuiApplication):
        updated = QFont(target_app.font())
        updated.setWeight(weight)
        updated.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
        target_app.setFont(updated)
    return weight


def verify_active_font_resolution(
    sample_text: str = "设置 存储 界面 视频解码 Settings 1234",
) -> dict[str, Any]:
    """Inspect real QTextLayout glyph runs across weights to detect serif fallbacks."""
    by_weight: dict[str, list[tuple[str, str]]] = {}
    has_simsun = False

    if QGuiApplication.instance() is not None:
        weights = (
            ("normal", QFont.Weight.Normal),
            ("medium", QFont.Weight.Medium),
            ("demibold", QFont.Weight.DemiBold),
            ("bold", QFont.Weight.Bold),
        )
        for label, weight in weights:
            font = make_ui_font(pixel_size=14, weight=weight)
            layout = QTextLayout(sample_text, font)
            layout.beginLayout()
            while layout.createLine().isValid():
                pass
            layout.endLayout()
            runs: list[tuple[str, str]] = []
            for run in layout.glyphRuns():
                raw_font = run.rawFont()
                entry = (raw_font.familyName(), raw_font.styleName())
                if entry not in runs:
                    runs.append(entry)
                if "simsun" in entry[0].lower():
                    has_simsun = True
            by_weight[label] = runs

    return {
        "primary_sans": primary_sans_family(),
        "primary_mono": primary_mono_family(),
        "cjk_fallbacks": _available_cjk_fallbacks() if QGuiApplication.instance() is not None else [],
        "by_weight": by_weight,
        "has_simsun": has_simsun,
    }


def install_application_fonts(
    app: QGuiApplication | None = None,
    *,
    enable_native_rendering: bool = True,
) -> dict[str, Any]:
    """Register bundled fonts, bind CJK fallbacks, and configure FreeType hinting."""
    target_app = app or QGuiApplication.instance()
    registered = register_bundled_fonts()
    cjk_fallbacks = install_font_substitutions()

    native_enabled = False
    qt_platform = os.environ.get("QT_QPA_PLATFORM", "")
    if (
        enable_native_rendering
        and sys.platform == "win32"
        and qt_platform.lower() != "offscreen"
    ):
        QQuickWindow.setTextRenderType(QQuickWindow.TextRenderType.NativeTextRendering)
        native_enabled = True

    primary_sans = primary_sans_family()
    primary_mono = primary_mono_family()
    if isinstance(target_app, QGuiApplication):
        target_app.setFont(make_ui_font(pixel_size=14, weight=QFont.Weight.Normal))

    resolution = verify_active_font_resolution()
    has_simsun = bool(resolution["has_simsun"])
    log_event(
        "ui.fonts_installed" if not has_simsun else "ui.fonts_simsun_fallback_detected",
        "Configured application font stack and FreeType rendering",
        level="WARNING" if has_simsun else "INFO",
        qt_qpa_platform=qt_platform or "default",
        registered_families=registered,
        primary_sans=primary_sans,
        primary_mono=primary_mono,
        cjk_fallbacks=cjk_fallbacks,
        native_rendering=native_enabled,
        has_simsun=has_simsun,
    )

    return {
        "registered_families": registered,
        "cjk_fallbacks": cjk_fallbacks,
        "primary_sans": primary_sans,
        "primary_mono": primary_mono,
        "native_rendering": native_enabled,
        "qt_qpa_platform": qt_platform or "default",
        "has_simsun": has_simsun,
        "resolution": resolution,
    }
