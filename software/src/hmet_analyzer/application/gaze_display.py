"""Display-only steadying of synced (action-video) gaze.

Each synced gaze sample gets its own local transform, so inside one fixation the
drawn point can jump although the eye did not move (measured on AIS-SUB6: the
largest 1 % of frame-to-frame jumps inside fixations were about 3x those of the
eye-tracker view). For drawing only, the points of one fixation are replaced by
a centred running median of the fixation's own samples. Samples outside a
fixation, and the stored results used for AOI mapping and statistics, are not
changed.

Standard library only (Bridge layer).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from statistics import median
from typing import Any, Optional, TypeVar

T = TypeVar("T")

# 9 samples is about 75 ms at 120 Hz; it removed most single-sample jumps while
# moving points by about 3 px (median) on the measured recording.
FIXATION_SMOOTHING_WINDOW = 9

_NO_FIXATION = {"", "-1", "-1.0", "nan", "none"}


def fixation_key(value: Any) -> Optional[str]:
    """Normalised fixation id, or None for samples that are not in a fixation."""
    if value is None:
        return None
    text = str(value).strip()
    if text.casefold() in _NO_FIXATION:
        return None
    try:
        number = float(text)
    except ValueError:
        return text
    if not math.isfinite(number) or number < 0:
        return None
    return str(int(number)) if number.is_integer() else text


def _finite(value: Any) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def smoothed_fixation_points(
    items: Sequence[T],
    *,
    key: Callable[[T], Optional[str]],
    xy: Callable[[T], tuple[Any, Any]],
    order: Callable[[T], Any],
    window: int = FIXATION_SMOOTHING_WINDOW,
) -> list[Optional[tuple[float, float]]]:
    """Return, per item (input order), its steadied point or None to keep it as is.

    Items of one fixation are the time-ordered run of consecutive items that
    share a ``key`` and have finite coordinates; each gets the median of the
    ``window`` run members centred on it (fewer at the run's ends).
    """
    result: list[Optional[tuple[float, float]]] = [None] * len(items)
    if window < 2 or not items:
        return result
    half = window // 2
    ordered = sorted(range(len(items)), key=lambda index: order(items[index]))
    run: list[tuple[int, float, float]] = []
    run_key: Optional[str] = None

    def flush() -> None:
        if len(run) >= 2:
            xs = [x for _i, x, _y in run]
            ys = [y for _i, _x, y in run]
            for position, (index, _x, _y) in enumerate(run):
                low = max(0, position - half)
                high = min(len(run), position + half + 1)
                result[index] = (float(median(xs[low:high])), float(median(ys[low:high])))
        run.clear()

    for index in ordered:
        item = items[index]
        item_key = key(item)
        x, y = xy(item)
        if item_key is None or not (_finite(x) and _finite(y)):
            flush()
            run_key = None
            continue
        if item_key != run_key:
            flush()
            run_key = item_key
        run.append((index, float(x), float(y)))
    flush()
    return result


def review_blocks(
    samples: Sequence[Any],
    *,
    max_gap_ms: float = 100.0,
) -> list[list[float]]:
    """Time ranges (seconds) where the synced gaze needs manual review.

    ``samples`` are gaze sample views with ``timestamp_ms`` and
    ``manual_review_required``. Neighbouring review samples less than
    ``max_gap_ms`` apart form one block, so the lane shows stretches, not dots.
    """
    times = sorted(
        float(getattr(sample, "timestamp_ms"))
        for sample in samples
        if getattr(sample, "manual_review_required", False)
        and _finite(getattr(sample, "timestamp_ms", None))
    )
    blocks: list[list[float]] = []
    for time_ms in times:
        if blocks and time_ms - blocks[-1][1] * 1000.0 <= max_gap_ms:
            blocks[-1][1] = time_ms / 1000.0
        else:
            blocks.append([time_ms / 1000.0, time_ms / 1000.0])
    return blocks
