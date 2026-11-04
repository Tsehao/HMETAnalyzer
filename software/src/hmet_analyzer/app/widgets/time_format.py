"""Shared microsecond-duration formatting for playback/timeline labels.

Individual pages keep their exact display contracts; the variants that look
like formatting drift between pages are real per-page differences (label
width, legacy text) and are expressed through the keyword arguments below
rather than unified.
"""

from __future__ import annotations

from typing import Literal


def format_time_us(
    value_us: int | None,
    *,
    hours: Literal["auto", "always"] = "auto",
    subsecond: Literal["hundredths", "milliseconds", "none"] = "hundredths",
    none_text: str = "",
    negative_as_none: bool = False,
) -> str:
    """Format a microsecond duration.

    ``hours="auto"`` keeps the compact ``MM:SS`` form and switches to a plain
    ``HH:MM:SS`` (no subsecond part) once the value crosses one hour.
    ``hours="always"`` always emits the ``HH:MM:SS`` prefix plus the requested
    ``subsecond`` suffix.  ``negative_as_none`` mirrors the Page10 contract
    where a negative value is as unavailable as ``None``; otherwise negative
    values clamp to zero like every legacy call site.
    """
    if value_us is None or (negative_as_none and value_us < 0):
        return none_text
    total_ms = max(0, int(value_us)) // 1000
    hours_part, remainder = divmod(total_ms, 3_600_000)
    minutes, seconds_ms = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(seconds_ms, 1000)
    if hours == "auto":
        if hours_part:
            return f"{hours_part:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}.{milliseconds // 100:02d}"
    prefix = f"{hours_part:02d}:{minutes:02d}:{seconds:02d}"
    if subsecond == "none":
        return prefix
    if subsecond == "hundredths":
        return f"{prefix}.{milliseconds // 100:02d}"
    return f"{prefix}.{milliseconds:03d}"
