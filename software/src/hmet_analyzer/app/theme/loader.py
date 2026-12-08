"""Load and validate ``tokens.json``. Pure Python, no Qt imports."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

TOKENS_PATH = Path(__file__).resolve().with_name("tokens.json")

_HEX_RE = re.compile(r"^#[0-9A-F]{6}$")
_CSS_RE = re.compile(r"^--[a-z0-9]+(-[a-z0-9]+)*$")
_QML_RE = re.compile(r"^[a-z][A-Za-z0-9]*$")
_THEME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_SCALAR_GROUPS = ("font", "space", "radius", "shadow", "size", "motion", "easing")
_ROOT_RESERVED = {
    "themeName",
    "reduceMotion",
    "motion",
    "easing",
    "dur",
    "move",
    "fade",
    "fontFamily",
    "fontDisplay",
    "fontMono",
    "_pickFont",
    "uiLanguage",
    "isChinese",
    "fsMicro",
    "fsControl",
    "fsControlSm",
    "fsTableCell",
    "fsTableHeader",
    "fsHelper",
    "weightRegular",
    "weightMedium",
    "weightSemibold",
    "weightBold",
    "weightPageTitle",
    "lhTight",
    "lhNormal",
    "lhRelaxed",
    "trackingPageTitle",
    "trackingGroup",
    "groupCapitalization",
    "root",
}
_SHADOW_KEYS = {"x", "y", "blur", "spread", "color", "opacity"}
_FOCUS_KEYS = {"gap", "width", "color_ref", "gap_color_ref"}


def _fail(message: str) -> None:
    raise ValueError(f"tokens.json: {message}")


def _check_entry(where: str, entry: Any) -> None:
    if not isinstance(entry, dict) or not {"value", "css", "qml"} <= entry.keys():
        _fail(f"{where} must be an object with value/css/qml")
    css, qml = entry["css"], entry["qml"]
    if not isinstance(css, str) or not _CSS_RE.match(css):
        _fail(f"{where}: invalid css name {css!r}")
    if not isinstance(qml, str) or not _QML_RE.match(qml):
        _fail(f"{where}: invalid qml name {qml!r}")


def _check_group_value(group: str, where: str, entry: dict[str, Any]) -> None:
    value = entry["value"]
    if group == "shadow":
        if entry["css"] == "--focus-ring":
            if not isinstance(value, dict) or set(value) != _FOCUS_KEYS:
                _fail(f"{where}: focus ring needs keys {sorted(_FOCUS_KEYS)}")
        elif not isinstance(value, dict) or set(value) != _SHADOW_KEYS:
            _fail(f"{where}: shadow needs keys {sorted(_SHADOW_KEYS)}")
    elif group == "easing":
        if not (isinstance(value, list) and len(value) == 4):
            _fail(f"{where}: easing needs exactly 4 numbers")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
            _fail(f"{where}: easing values must be numbers")
    elif group == "motion":
        if not isinstance(value, int) or entry.get("unit") not in ("ms", "count"):
            _fail(f"{where}: motion needs integer value and unit 'ms' or 'count'")
    elif group == "font":
        if isinstance(value, list):
            if not value or not all(isinstance(v, str) and v for v in value):
                _fail(f"{where}: font family list must be non-empty strings")
        elif not isinstance(value, int) or isinstance(value, bool):
            _fail(f"{where}: font size must be an integer px value")
    elif not isinstance(value, int) or isinstance(value, bool):
        _fail(f"{where}: {group} value must be an integer px value")


def validate_tokens(data: dict[str, Any]) -> None:
    """Raise ``ValueError`` if ``data`` does not satisfy the tokens.json contract."""
    if not isinstance(data, dict):
        _fail("top level must be an object")
    if data.get("schema") != 1:
        _fail("schema must be 1")
    if not isinstance(data.get("reduce_motion_default"), bool):
        _fail("reduce_motion_default must be a boolean")
    themes = data.get("themes")
    if not isinstance(themes, dict) or "light" not in themes:
        _fail("themes must be an object containing 'light'")

    css_names: set[str] = set()
    for group in _SCALAR_GROUPS:
        entries = data.get(group)
        if not isinstance(entries, dict) or not entries:
            _fail(f"group '{group}' must be a non-empty object")
        qml_names: set[str] = set()
        for key, entry in entries.items():
            where = f"{group}.{key}"
            _check_entry(where, entry)
            _check_group_value(group, where, entry)
            if entry["css"] in css_names:
                _fail(f"{where}: duplicate css name {entry['css']}")
            if entry["qml"] in qml_names:
                _fail(f"{where}: duplicate qml name {entry['qml']} in group {group}")
            css_names.add(entry["css"])
            qml_names.add(entry["qml"])

    root_qml_base = set()
    for group in ("font", "space", "radius", "shadow", "size"):
        root_qml_base |= {entry["qml"] for entry in data[group].values()}

    expected_theme_names: set[str] | None = None
    for theme_name, theme in themes.items():
        if not _THEME_RE.match(theme_name):
            _fail(f"invalid theme name {theme_name!r}")
        colors = theme.get("color") if isinstance(theme, dict) else None
        if not isinstance(colors, dict) or not colors:
            _fail(f"theme '{theme_name}' needs a non-empty 'color' object")
        qml_names: set[str] = set()
        for key, entry in colors.items():
            where = f"themes.{theme_name}.color.{key}"
            _check_entry(where, entry)
            if not isinstance(entry["value"], str) or not _HEX_RE.match(entry["value"]):
                _fail(f"{where}: colour must match #RRGGBB, got {entry['value']!r}")
            if entry["css"] in css_names:
                _fail(f"{where}: duplicate css name {entry['css']}")
            if entry["qml"] in qml_names:
                _fail(f"{where}: duplicate qml name {entry['qml']} in theme {theme_name}")
            if entry["qml"] in root_qml_base or entry["qml"] in _ROOT_RESERVED:
                _fail(f"{where}: qml name {entry['qml']} clashes with the Theme root namespace")
            qml_names.add(entry["qml"])
        names = set(colors)
        if expected_theme_names is None:
            expected_theme_names = names
        elif names != expected_theme_names:
            _fail(f"theme '{theme_name}' must define the same colour names as 'light'")
        # Colour CSS names are checked per theme (the same name repeats across themes).
        theme_css = {entry["css"] for entry in colors.values()}
        if theme_css & css_names:
            _fail(f"theme '{theme_name}' colour css name clashes with a non-colour token")
    for qml in root_qml_base:
        if qml in _ROOT_RESERVED:
            _fail(f"qml name {qml} is reserved")

    disables = data.get("reduce_motion_disables")
    if not isinstance(disables, list) or not all(isinstance(item, str) for item in disables):
        _fail("reduce_motion_disables must be a list of strings")


def load_tokens(path: Path | str = TOKENS_PATH) -> dict[str, Any]:
    """Return the validated token document loaded from ``path``."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"tokens.json is not valid JSON: {exc}") from exc
    validate_tokens(data)
    return data
