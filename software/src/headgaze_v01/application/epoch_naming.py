"""Condition coding & display naming helpers for Epoch V2 and exports.

Provides deterministic letter+number codes (``A1, A2, A3, B1, B2, B3, ...``)
across factors and levels while preserving descriptive/CJK names cleanly.
"""

from __future__ import annotations

import re
from typing import Any

_ASCII_FACTOR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_ASCII_DIGITS_RE = re.compile(r"^[0-9]+$")


def factor_letter_code(index: int) -> str:
    """Convert 0-based index into spreadsheet-style letters (0->A, 25->Z, 26->AA)."""
    n = max(0, int(index))
    chars: list[str] = []
    while True:
        n, rem = divmod(n, 26)
        chars.append(chr(ord("A") + rem))
        if n == 0:
            break
        n -= 1
    return "".join(reversed(chars))


def build_design_code_map(
    design: Any,
) -> tuple[dict[str, str], dict[tuple[str, str], tuple[str, str, str]]]:
    """Build ``factor_id -> factor_code`` and ``(factor_id, level_id) -> (factor_code, level_code, condition_code)``."""
    factor_codes: dict[str, str] = {}
    level_codes: dict[tuple[str, str], tuple[str, str, str]] = {}
    if design is None:
        return factor_codes, level_codes
    active_factors = sorted(
        [f for f in getattr(design, "factors", ()) or () if getattr(f, "active", True)],
        key=lambda f: (int(getattr(f, "order", 0)), str(getattr(f, "factor_id", ""))),
    )
    for f_idx, factor in enumerate(active_factors):
        fid = str(getattr(factor, "factor_id", "") or "")
        if not fid:
            continue
        f_code = factor_letter_code(f_idx)
        factor_codes[fid] = f_code
        active_levels = sorted(
            [lv for lv in getattr(factor, "levels", ()) or () if getattr(lv, "active", True)],
            key=lambda lv: (int(getattr(lv, "order", 0)), str(getattr(lv, "level_id", ""))),
        )
        for l_idx, level in enumerate(active_levels):
            lid = str(getattr(level, "level_id", "") or "")
            if not lid:
                continue
            l_code = str(l_idx + 1)
            level_codes[(fid, lid)] = (f_code, l_code, f"{f_code}{l_code}")
    return factor_codes, level_codes


def format_condition_display_name(factor_name: str, level_name: str) -> str:
    """Format compact ``A1`` style when ASCII factor+digit level, else ``Factor Level``."""
    f_clean = str(factor_name or "").strip()
    l_clean = str(level_name or "").strip()
    if not f_clean:
        return l_clean
    if not l_clean:
        return f_clean
    if _ASCII_FACTOR_RE.match(f_clean) and _ASCII_DIGITS_RE.match(l_clean):
        return f"{f_clean}{l_clean}"
    return f"{f_clean} {l_clean}"
