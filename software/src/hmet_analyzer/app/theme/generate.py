"""Generate QML, Python and check artefacts from ``app/theme/tokens.json``.

Usage::

    python -m hmet_analyzer.app.theme.generate            # write generated files
    python -m hmet_analyzer.app.theme.generate --check    # exit 1 if any file is stale
    python -m hmet_analyzer.app.theme.generate --css PATH # verify a CSS :root block 1:1

Generated files (do not edit by hand):
- app/qml/Theme/Theme.qml
- app/qml/Theme/qmldir
- app/theme/generated_tokens.py
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from hmet_analyzer.app.theme.loader import TOKENS_PATH, load_tokens

HEADER = "GENERATED from app/theme/tokens.json by hmet_analyzer.app.theme.generate — do not edit"

APP_DIR = Path(__file__).resolve().parents[1]
QML_THEME_DIR = APP_DIR / "qml" / "Theme"
QML_THEME_PATH = QML_THEME_DIR / "Theme.qml"
QMLDIR_PATH = QML_THEME_DIR / "qmldir"
PY_GENERATED_PATH = APP_DIR / "theme" / "generated_tokens.py"

DEFAULT_THEME = "light"


def _lit(value: Any) -> str:
    """Render a JSON scalar or list as a literal valid in both QML and Python."""
    return json.dumps(value)


def _qnum(value: float | int) -> str:
    return str(value) if isinstance(value, int) else repr(float(value))


def _rgba(hex_color: str, opacity: float) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return f"Qt.rgba({r:.4f}, {g:.4f}, {b:.4f}, {opacity:.4f})"


def _colors(tokens: dict[str, Any], theme: str) -> dict[str, dict[str, Any]]:
    return tokens["themes"][theme]["color"]


def render_qml(tokens: dict[str, Any]) -> str:
    themes = list(tokens["themes"])
    light = _colors(tokens, DEFAULT_THEME)
    out: list[str] = []
    add = out.append

    add(f"// {HEADER}")
    add("pragma Singleton")
    add("import QtQuick")
    add("")
    add("QtObject {")
    add("    id: root")
    add("")
    add(f"    property string themeName: {_lit(DEFAULT_THEME)}")
    add("")
    for theme in themes:
        add(f"    readonly property QtObject _{theme}: QtObject {{")
        for entry in _colors(tokens, theme).values():
            add(f"        readonly property color {entry['qml']}: {_lit(entry['value'])}")
        add("    }")
    add("")
    add("    // Colour set in use. Select a dark set here later (for example `_dark`);")
    add("    // components only read the flat colour properties below.")
    add(f"    readonly property QtObject _palette: _{DEFAULT_THEME}")
    add("")
    add("    // Colours")
    for entry in light.values():
        add(f"    readonly property color {entry['qml']}: _palette.{entry['qml']}")
    add("")

    font = tokens["font"]
    _FONT_LIST_TO_PROP = {
        "fontFamilies": "fontFamily",
        "fontDisplayFamilies": "fontDisplay",
        "fontMonoFamilies": "fontMono",
    }
    add("    // Typography")
    add(
        "    function _pickFont(candidates) {"
        " const installed = Qt.fontFamilies();"
        " for (const f of candidates) { if (installed.indexOf(f) >= 0) return f; }"
        " return candidates[0]; }"
    )
    for entry in font.values():
        if isinstance(entry["value"], list):
            add(f"    readonly property var {entry['qml']}: {_lit(entry['value'])}")
            resolved_prop = _FONT_LIST_TO_PROP.get(entry["qml"])
            if resolved_prop:
                add(f"    readonly property string {resolved_prop}: _pickFont({entry['qml']})")
        else:
            add(f"    readonly property int {entry['qml']}: {entry['value']}")
    add("")
    add("    // Language-aware semantic typography")
    add('    property string uiLanguage: "en"')
    add('    readonly property bool isChinese: uiLanguage.toLowerCase().indexOf("zh") === 0')
    add("    readonly property int fsMicro: isChinese ? 12 : 11")
    add("    readonly property int fsControl: isChinese ? 14 : 13")
    add("    readonly property int fsControlSm: isChinese ? 13 : 12")
    add("    readonly property int fsTableCell: isChinese ? 14 : 13")
    add("    readonly property int fsTableHeader: isChinese ? 13 : 12")
    add("    readonly property int fsHelper: isChinese ? 13 : 12")
    add("    readonly property int weightRegular: isChinese ? Font.Medium : Font.Normal")
    add("    readonly property int weightMedium: Font.Medium")
    add("    readonly property int weightSemibold: Font.DemiBold")
    add("    readonly property int weightBold: Font.Bold")
    add("    readonly property int weightPageTitle: isChinese ? Font.Bold : Font.DemiBold")
    add("    readonly property real lhTight: isChinese ? 1.35 : 1.25")
    add("    readonly property real lhNormal: isChinese ? 1.50 : 1.40")
    add("    readonly property real lhRelaxed: isChinese ? 1.60 : 1.45")
    add("    readonly property real trackingPageTitle: isChinese ? 0.2 : -0.35")
    add("    readonly property real trackingGroup: isChinese ? 0.3 : 0.7")
    add("    readonly property int groupCapitalization: isChinese ? Font.MixedCase : Font.AllUppercase")
    add("")

    for group, title in (("space", "Space"), ("radius", "Radius"), ("size", "Shell sizes")):
        add(f"    // {title}")
        for entry in tokens[group].values():
            add(f"    readonly property int {entry['qml']}: {entry['value']}")
        add("")

    add("    // Elevation (floating layers only) and focus ring")
    for name in ("shadow-popover", "shadow-dialog"):
        entry = tokens["shadow"][name]
        value = entry["value"]
        add(f"    readonly property QtObject {entry['qml']}: QtObject {{")
        add(f"        readonly property int x: {value['x']}")
        add(f"        readonly property int y: {value['y']}")
        add(f"        readonly property int blur: {value['blur']}")
        add(f"        readonly property int spread: {value['spread']}")
        add(f"        readonly property color color: {_rgba(value['color'], value['opacity'])}")
        add("    }")
    ring = tokens["shadow"]["focus-ring"]["value"]
    add(f"    readonly property QtObject {tokens['shadow']['focus-ring']['qml']}: QtObject {{")
    add(f"        readonly property int gap: {ring['gap']}")
    add(f"        readonly property int width: {ring['width']}")
    add(f"        readonly property color color: root.{ring['color_ref']}")
    add(f"        readonly property color gapColor: root.{ring['gap_color_ref']}")
    add("    }")
    add("")

    add("    // Motion. Optional decorative animations honour reduceMotion (see dur()).")
    default_reduce = "true" if tokens["reduce_motion_default"] else "false"
    add(f"    property bool reduceMotion: {default_reduce}")
    add("")
    add("    readonly property QtObject motion: QtObject {")
    for entry in tokens["motion"].values():
        add(f"        readonly property int {entry['qml']}: {entry['value']}")
    add("    }")
    add("")
    add("    readonly property QtObject easing: QtObject {")
    for entry in tokens["easing"].values():
        # QML Easing.Bezier bezierCurve takes [x1, y1, x2, y2, 1, 1].
        curve = list(entry["value"]) + [1, 1]
        add(f"        readonly property var {entry['qml']}: [{', '.join(_qnum(v) for v in curve)}]")
    add("    }")
    add("")
    add("    // Reduced motion keeps state changes and short fades but drops movement.")
    add("    // move(): position and scale; 0 when reduceMotion is on.")
    add("    function move(ms) { return reduceMotion ? 0 : ms }")
    add("    // fade(): opacity; at most motion.fadeReduced when reduceMotion is on.")
    add("    function fade(ms) { return reduceMotion ? Math.min(ms, motion.fadeReduced) : ms }")
    add("    // dur(): decorative animations that are simply switched off (same as")
    add("    // move()). Essential feedback (colour changes, progress values) must use")
    add("    // the raw motion values instead.")
    add("    function dur(ms) { return reduceMotion ? 0 : ms }")
    add("}")
    return "\n".join(out) + "\n"


def render_qmldir() -> str:
    return "module Theme\nsingleton Theme 1.0 Theme.qml\n"


def render_python(tokens: dict[str, Any]) -> str:
    out: list[str] = []
    add = out.append

    def dict_block(name: str, items: list[tuple[str, Any]]) -> None:
        add(f"{name} = {{")
        for key, value in items:
            add(f"    {_lit(key)}: {_lit(value)},")
        add("}")
        add("")

    def css_key(css: str) -> str:
        return css[2:]

    add(f"# {HEADER}")
    add('"""Token values keyed by CSS custom-property name (without the leading ``--``)."""')
    add("")
    add("from __future__ import annotations")
    add("")
    add("COLORS: dict[str, dict[str, str]] = {")
    for theme in tokens["themes"]:
        add(f"    {_lit(theme)}: {{")
        for entry in _colors(tokens, theme).values():
            add(f"        {_lit(css_key(entry['css']))}: {_lit(entry['value'])},")
        add("    },")
    add("}")
    add("")
    dict_block("FONT", [(css_key(e["css"]), e["value"]) for e in tokens["font"].values()])
    dict_block("SPACE", [(css_key(e["css"]), e["value"]) for e in tokens["space"].values()])
    dict_block("RADIUS", [(css_key(e["css"]), e["value"]) for e in tokens["radius"].values()])
    dict_block("SIZE", [(css_key(e["css"]), e["value"]) for e in tokens["size"].values()])
    dict_block("SHADOW", [(css_key(e["css"]), e["value"]) for e in tokens["shadow"].values()])
    dict_block("MOTION_MS", [(css_key(e["css"]), e["value"]) for e in tokens["motion"].values()])
    dict_block("EASING", [(css_key(e["css"]), e["value"]) for e in tokens["easing"].values()])
    return "\n".join(out).rstrip("\n") + "\n"


def build_outputs(tokens: dict[str, Any]) -> dict[Path, str]:
    return {
        QML_THEME_PATH: render_qml(tokens),
        QMLDIR_PATH: render_qmldir(),
        PY_GENERATED_PATH: render_python(tokens),
    }


def write_outputs(outputs: dict[Path, str]) -> None:
    for path, text in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)


def stale_outputs(outputs: dict[Path, str]) -> list[Path]:
    stale = []
    for path, text in outputs.items():
        if not path.is_file():
            stale.append(path)
            continue
        on_disk = path.read_bytes().decode("utf-8")
        if on_disk.replace("\r\n", "\n") != text:
            stale.append(path)
    return stale


# --- CSS 1:1 verification -------------------------------------------------

_PX_RE = re.compile(r"^(-?\d+(?:\.\d+)?)px$")
_MS_RE = re.compile(r"^(-?\d+(?:\.\d+)?)ms$")
_NUM_RE = re.compile(r"^(-?\d+(?:\.\d+)?)$")
_BEZIER_RE = re.compile(r"^cubic-bezier\(([^)]*)\)$")
_SHADOW_RE = re.compile(
    r"^(-?\d+)(?:px)?\s+(-?\d+)(?:px)?\s+(-?\d+)(?:px)?(?:\s+(-?\d+)(?:px)?)?\s+"
    r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([\d.]+)\s*\)$"
)
_FOCUS_PART_RE = re.compile(r"0\s+0\s+0\s+(\d+(?:\.\d+)?)px\s+var\(--([a-z0-9-]+)\)")


def _css_compare(css: str, raw: str, group: str, entry: dict[str, Any], tokens: dict[str, Any]) -> str | None:
    value = entry["value"]
    if group == "color":
        if raw.strip().upper() != value.upper():
            return f"colour {raw!r} != tokens {value}"
        return None
    if group == "font":
        if isinstance(value, list):
            families = [part.strip().strip("\"'").strip() for part in raw.split(",")]
            if families != value:
                return f"font families {families} != tokens {value}"
            return None
        match = _PX_RE.match(raw.strip())
        if not match or float(match.group(1)) != value:
            return f"{raw!r} != tokens {value}px"
        return None
    if group in ("space", "radius", "size"):
        match = _PX_RE.match(raw.strip())
        if not match or float(match.group(1)) != value:
            return f"{raw!r} != tokens {value}px"
        return None
    if group == "motion":
        if entry["unit"] == "ms":
            match = _MS_RE.match(raw.strip())
        else:
            match = _NUM_RE.match(raw.strip())
        if not match or abs(float(match.group(1)) - value) > 1e-9:
            return f"{raw!r} != tokens {value} ({entry['unit']})"
        return None
    if group == "easing":
        match = _BEZIER_RE.match(raw.strip())
        if not match:
            return f"{raw!r} is not cubic-bezier(...)"
        numbers = [float(part) for part in match.group(1).split(",")]
        if len(numbers) != 4 or any(abs(a - b) > 1e-9 for a, b in zip(numbers, value)):
            return f"{numbers} != tokens {value}"
        return None
    if group == "shadow":
        return _css_shadow(css, raw, value, tokens)
    return f"no comparator for group {group}"


def _css_shadow(css: str, raw: str, value: dict[str, Any], tokens: dict[str, Any]) -> str | None:
    raw = raw.strip()
    if css == "--focus-ring":
        parts = _FOCUS_PART_RE.findall(raw)
        if len(parts) != 2:
            return f"expected two ring layers, found {len(parts)}"
        ref_css = {
            entry["qml"]: entry["css"][2:] for entry in _colors(tokens, DEFAULT_THEME).values()
        }
        gap, gap_ref = parts[0]
        total, ring_ref = parts[1]
        expected_gap = value["gap"]
        expected_total = value["gap"] + value["width"]
        if float(gap) != expected_gap or ref_css[value["gap_color_ref"]] != gap_ref:
            return f"gap layer {parts[0]} != gap {expected_gap}px of {value['gap_color_ref']}"
        if float(total) != expected_total or ref_css[value["color_ref"]] != ring_ref:
            return f"ring layer {parts[1]} != {expected_total}px of {value['color_ref']}"
        return None
    match = _SHADOW_RE.match(raw)
    if not match:
        return f"unparsed shadow {raw!r}"
    x, y, blur, spread, r, g, b, alpha = match.groups()
    got_hex = "#{:02X}{:02X}{:02X}".format(int(r), int(g), int(b))
    problems = []
    if int(x) != value["x"] or int(y) != value["y"] or int(blur) != value["blur"]:
        problems.append("offset/blur")
    if int(spread or 0) != value["spread"]:
        problems.append("spread")
    if got_hex != value["color"].upper():
        problems.append(f"colour {got_hex}")
    if abs(float(alpha) - value["opacity"]) > 1e-9:
        problems.append(f"opacity {alpha}")
    return ", ".join(problems) + f" differ from tokens" if problems else None


def _expected_css(tokens: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    expected: dict[str, tuple[str, dict[str, Any]]] = {}
    for entry in _colors(tokens, DEFAULT_THEME).values():
        expected[entry["css"]] = ("color", entry)
    for group in ("font", "space", "radius", "shadow", "size", "motion", "easing"):
        for entry in tokens[group].values():
            expected[entry["css"]] = (group, entry)
    return expected


def check_css(css_path: Path, tokens: dict[str, Any]) -> list[str]:
    """Return human-readable mismatches between a CSS ``:root`` block and tokens.json."""
    text = Path(css_path).read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    root = re.search(r":root\s*\{(.*?)\}", text, flags=re.S)
    if root is None:
        return [f"{css_path}: no :root block found"]
    declared: dict[str, str] = {}
    problems: list[str] = []
    for match in re.finditer(r"(--[A-Za-z0-9_-]+)\s*:\s*([^;]+)", root.group(1)):
        name, raw = match.group(1), match.group(2).strip()
        if name in declared:
            problems.append(f"{name}: declared twice")
        declared[name] = raw
    expected = _expected_css(tokens)
    for name in sorted(set(expected) - set(declared)):
        problems.append(f"{name}: in tokens.json but missing from CSS")
    for name in sorted(set(declared) - set(expected)):
        problems.append(f"{name}: in CSS but missing from tokens.json")
    for name in sorted(set(expected) & set(declared)):
        group, entry = expected[name]
        reason = _css_compare(name, declared[name], group, entry, tokens)
        if reason:
            problems.append(f"{name}: {reason}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="fail if generated files are stale")
    parser.add_argument("--css", type=Path, metavar="PATH", help="verify a CSS :root block 1:1")
    parser.add_argument("--tokens", type=Path, default=TOKENS_PATH, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    tokens = load_tokens(args.tokens)
    exit_code = 0
    outputs = build_outputs(tokens)
    if args.check:
        stale = stale_outputs(outputs)
        if stale:
            print("Stale generated files (run without --check to regenerate):")
            for path in stale:
                print(f"  {path}")
            exit_code = 1
        else:
            print("Generated token files are up to date.")
    else:
        write_outputs(outputs)
        for path in outputs:
            print(f"wrote {path}")

    if args.css is not None:
        problems = check_css(args.css, tokens)
        if problems:
            print(f"CSS mismatches against tokens.json ({len(problems)}):")
            for problem in problems:
                print(f"  {problem}")
            exit_code = 1
        else:
            print(f"CSS {args.css} matches tokens.json 1:1 (0 mismatches).")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
