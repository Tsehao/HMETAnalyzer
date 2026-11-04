"""Fixation-weighted progress math for batch composite AOI mapping.

Kept free of Qt imports so it can be unit-tested without PySide6.
"""

from __future__ import annotations


def _weighted_fixation_progress(
    done_before: float,
    fraction: float,
    current: int,
    total: int,
) -> tuple[float, float]:
    """Return ``(global_done, percent)`` for the fixation-weighted batch.

    ``done_before`` is the fixation count of recordings already finished,
    ``fraction`` is the completed share (clamped to [0, 1]) of the current
    recording, ``current`` is that recording's fixation count and ``total`` is
    the fixation count across all selected recordings. ``percent`` is not
    capped here; callers decide how to present the last few tenths of a percent.
    """
    clamped = max(0.0, min(1.0, float(fraction)))
    global_done = float(done_before) + clamped * float(current)
    if total <= 0:
        return global_done, 0.0
    return global_done, global_done * 100.0 / float(total)
