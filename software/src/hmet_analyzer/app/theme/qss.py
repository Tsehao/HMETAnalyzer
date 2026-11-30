"""Resolve ``@{token-name}`` placeholders in QSS text from the generated tokens.

Hand-written (not generated). Used while Widgets pages still style via QSS.
Text without placeholders is returned unchanged.
"""

from __future__ import annotations

import re

from hmet_analyzer.app.theme import generated_tokens as _tokens

_PLACEHOLDER_RE = re.compile(r"@\{([A-Za-z0-9_-]+)\}")
DEFAULT_THEME = "light"


def _px(value: int) -> str:
    return f"{value}px"


def _font(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(f'"{family}"' if " " in family else family for family in value)
    return _px(int(value))


def _bezier(value: list[float]) -> str:
    return "cubic-bezier(" + ", ".join(repr(float(v)) for v in value) + ")"


def _resolve(name: str, theme: str) -> str:
    colors = _tokens.COLORS.get(theme)
    if colors is None:
        raise KeyError(f"unknown colour theme {theme!r} for placeholder '@{{{name}}}'")
    if name in colors:
        return colors[name]
    for table, render in (
        (_tokens.SPACE, _px),
        (_tokens.RADIUS, _px),
        (_tokens.SIZE, _px),
        (_tokens.FONT, _font),
        (_tokens.MOTION_MS, str),
        (_tokens.EASING, _bezier),
    ):
        if name in table:
            return render(table[name])
    raise KeyError(f"unknown design token '{name}' in QSS placeholder '@{{{name}}}'")


def apply_tokens(qss_text: str, theme: str = DEFAULT_THEME) -> str:
    """Replace every ``@{token}`` placeholder with its generated value.

    Colours render as hex, px tokens as ``16px``, motion durations as integer ms.
    Raises ``KeyError`` naming the token if a placeholder is unknown.
    """
    return _PLACEHOLDER_RE.sub(lambda match: _resolve(match.group(1), theme), qss_text)
