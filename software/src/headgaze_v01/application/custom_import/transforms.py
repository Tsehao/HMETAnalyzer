"""Preset conversions from raw device strings to canonical quantities.

Every conversion takes a raw string and returns ``None`` when the value is
missing or unusable, so callers can count skipped rows without exceptions.
Integers with a time unit of ``ns`` are parsed exactly before scaling, which
keeps 19-digit nanosecond clocks precise to the millisecond.
"""

from __future__ import annotations

import math
from typing import Mapping

from headgaze_v01.application.custom_import.rule import (
    CoordinateSpace,
    TimeUnit,
    Validity,
)


def parse_finite_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def to_ms(raw: str | None, unit: TimeUnit) -> float | None:
    """Convert a raw clock value in ``unit`` to milliseconds."""
    text = (raw or "").strip()
    if not text:
        return None
    if unit == "ns":
        try:
            return int(text) / 1_000_000
        except ValueError:
            pass
    number = parse_finite_float(text)
    if number is None:
        return None
    if unit == "s":
        return number * 1000.0
    if unit == "ms":
        return number
    if unit == "us":
        return number / 1000.0
    return number / 1_000_000.0


def gaze_to_px(
    x_raw: str | None,
    y_raw: str | None,
    space: CoordinateSpace,
    width: int,
    height: int,
) -> tuple[float | None, float | None]:
    """Map a raw gaze point to scene pixels with the origin at the top left.

    Each axis is converted on its own; an unparseable axis yields ``None``.
    ``normalized_bottom_left`` flips y: ``y_px = (1 - y) * height``.
    """
    x = parse_finite_float(x_raw)
    y = parse_finite_float(y_raw)
    if space == "px":
        return x, y
    x_px = None if x is None else x * width
    if y is None:
        y_px = None
    elif space == "normalized_top_left":
        y_px = y * height
    else:
        y_px = (1.0 - y) * height
    return x_px, y_px


def is_valid(
    record: Mapping[str, str],
    validity: Validity,
    x_px: float | None,
    y_px: float | None,
) -> bool:
    """Decide whether one row is a valid gaze sample.

    A row without a usable gaze point is never valid, whatever the validity
    rule says, because the canonical row would have no position to show.
    """
    if x_px is None or y_px is None:
        return False
    if validity.kind == "point_present":
        return True
    raw = str(record.get(validity.source or "", "") or "").strip()
    if validity.kind == "flag":
        allowed = {value.strip() for value in validity.valid_values}
        return raw in allowed
    number = parse_finite_float(raw)
    return number is not None and validity.min_value is not None and number >= validity.min_value


def pupil_mm(raw: str | None) -> float | None:
    """Parse a pupil diameter in millimetres; non-positive or non-finite is missing."""
    number = parse_finite_float(raw)
    if number is None or number <= 0:
        return None
    return number
