"""Design-driven Epoch Factor/Level catalog for the Statistics page (Page9).

Each Epoch interval is exactly one Factor + one Level. Page9 therefore lists
each defined Factor-Level pair as an independent condition row; it must not
construct a Cartesian product across factors. Rows also indicate whether that
pair has a saved Epoch section, so missing pairs remain visible.

This module is a pure, IO-free domain helper: it duck-types the factor and
saved-condition views supplied by adapters/DTOs, never touches the filesystem
or Qt, never mutates its inputs and keeps no global state.  Combination
identity comes from ``factor_id``/``level_id`` pairs only, so display-name
edits can neither create nor destroy a match.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator, Mapping
from itertools import islice
from typing import Any

from pydantic import BaseModel, ConfigDict

from headgaze_v01.application.epoch_naming import format_condition_display_name
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

COMBINATION_KEY_PREFIX = "COND_"
DISPLAY_SEPARATOR = " · "
TRUNCATED_REASON = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Too many factor-level conditions to display"))

# ``condition_id``, ``section_count`` and ``recording_ids`` of a matched condition.
_SavedMatch = tuple[str, int, tuple[str, ...]]
_SavedIndex = dict[frozenset[tuple[str, str]], _SavedMatch]


class ConditionCombinationRow(BaseModel):
    """One design condition combination and its persisted match, if any."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    combination_key: str
    assignments: tuple[tuple[str, str], ...]
    display_name: str
    is_expected: bool = True
    is_saved: bool = False
    condition_id: str | None = None
    section_count: int = 0
    recording_ids: tuple[str, ...] = ()


class ConditionCatalogPage(BaseModel):
    """A bounded, deterministic window over all individual Factor-Level pairs."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    rows: tuple[ConditionCombinationRow, ...] = ()
    offset: int = 0
    limit: int = 50
    total_combinations: int = 0
    has_more: bool = False
    truncated: bool = False
    reason: str = ""


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _level_id(level: Any) -> str:
    return _text(getattr(level, "level_id", None))


def _level_order(level: Any) -> int | None:
    try:
        return int(getattr(level, "order", None))
    except (TypeError, ValueError):
        return None


def _level_display(level: Any) -> str:
    name = _text(getattr(level, "display_name", None))
    return name if name.strip() else _level_id(level)


def _ordered_levels(levels: Iterable[Any]) -> tuple[Any, ...]:
    """Order levels by ``(order, level_id)`` when any level declares an order."""
    pairs = [(_level_order(level), level) for level in tuple(levels or ())]
    if any(order is not None for order, _ in pairs):
        # Undeclared orders sort last; ties always fall back to ``level_id``, so
        # the combination order never depends on the caller's input order.
        ordered = sorted(
            pairs, key=lambda pair: (pair[0] is None, pair[0] or 0, _level_id(pair[1]))
        )
    else:
        ordered = sorted(pairs, key=lambda pair: _level_id(pair[1]))
    return tuple(level for _, level in ordered)


def _iter_assignment_pairs(assignments: Any) -> Iterator[tuple[Any, Any]]:
    """Yield raw ``(factor_id, level_id)`` pairs from either accepted shape."""
    if assignments is None:
        return
    if isinstance(assignments, Mapping):
        yield from assignments.items()
        return
    for item in assignments:
        if isinstance(item, Mapping):
            yield item.get("factor_id"), item.get("level_id")
            continue
        if isinstance(item, str):
            continue
        factor_id, level_id = getattr(item, "factor_id", None), getattr(item, "level_id", None)
        if factor_id is None and level_id is None:
            try:
                factor_id, level_id = item
            except (TypeError, ValueError):
                continue
        yield factor_id, level_id


def _assignment_map(assignments: Any) -> dict[str, str]:
    """Normalise assignments to ``{factor_id: level_id}``; unusable ones drop."""
    normalised: dict[str, str] = {}
    for factor_id, level_id in _iter_assignment_pairs(assignments):
        factor, level = _text(factor_id), _text(level_id)
        if factor.strip() and level.strip():
            # IDs stay byte-exact: identity is an equality test, not a fuzzy one.
            normalised.setdefault(factor, level)
    return normalised


def stable_condition_key(assignments: Any) -> str:
    """Return the display-name-independent identity key of a condition.

    Pairs are hashed in the order given, so callers must pass design factor
    order for design combinations.
    """
    payload = "|".join(
        f"{_text(factor_id)}:{_text(level_id)}"
        for factor_id, level_id in _iter_assignment_pairs(assignments)
    )
    return f"{COMBINATION_KEY_PREFIX}{hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]}"


def _saved_index(saved_conditions: Iterable[Any]) -> _SavedIndex:
    """Index persisted conditions by exact, order-insensitive assignment set."""
    index: _SavedIndex = {}
    for condition in tuple(saved_conditions or ()):
        mapping = _assignment_map(getattr(condition, "assignments", ()))
        if not mapping:
            # A condition without usable assignments must never match anything.
            continue
        identity = frozenset(mapping.items())
        if identity in index:
            continue
        try:
            section_count = max(0, int(getattr(condition, "section_count", 0) or 0))
        except (TypeError, ValueError):
            section_count = 0
        recordings = tuple(_text(item) for item in (getattr(condition, "recording_ids", ()) or ()))
        condition_id = _text(getattr(condition, "condition_id", None))
        index[identity] = (condition_id, section_count, recordings)
    return index


def _build_row(
    factor_id: str,
    factor_name: str,
    level: Any,
    saved: _SavedIndex,
) -> ConditionCombinationRow:
    assignments = ((factor_id, _level_id(level)),)
    match = saved.get(frozenset(assignments))
    return ConditionCombinationRow(
        combination_key=stable_condition_key(assignments),
        assignments=assignments,
        display_name=format_condition_display_name(factor_name, _level_display(level)),
        is_expected=True,
        is_saved=match is not None,
        condition_id=match[0] if match else None,
        section_count=match[1] if match else 0,
        recording_ids=match[2] if match else (),
    )


def build_condition_catalog_preview(
    factors: Iterable[Any],
    saved_conditions: Iterable[Any] = (),
    *,
    offset: int = 0,
    limit: int = 50,
    max_combinations: int = 5000,
) -> ConditionCatalogPage:
    """Build one paginated page of individual Factor-Level conditions.

    Only the requested window is enumerated, so a large design remains
    bounded without multiplying levels across unrelated factors.
    """
    ordered_factors: list[tuple[str, str, tuple[Any, ...]]] = []
    for factor in tuple(factors or ()):
        levels = getattr(factor, "levels", ()) or ()
        factor_id = _text(getattr(factor, "factor_id", None))
        factor_name = _text(getattr(factor, "display_name", None)).strip() or factor_id
        ordered_levels = _ordered_levels(levels)
        if factor_id and ordered_levels:
            ordered_factors.append((factor_id, factor_name, ordered_levels))

    total = sum(len(levels) for _, _, levels in ordered_factors)

    cap = max(0, int(max_combinations))
    start = max(0, int(offset))
    window_limit = max(0, int(limit))
    stop = min(start + window_limit, total, cap)

    rows: tuple[ConditionCombinationRow, ...] = ()
    if stop > start:
        saved = _saved_index(saved_conditions)
        flattened = tuple(
            (factor_id, factor_name, level)
            for factor_id, factor_name, levels in ordered_factors
            for level in levels
        )
        rows = tuple(
            _build_row(factor_id, factor_name, level, saved)
            for factor_id, factor_name, level in islice(flattened, start, stop)
        )

    truncated = total > cap
    return ConditionCatalogPage(
        rows=rows,
        offset=start,
        limit=window_limit,
        total_combinations=total,
        has_more=start + len(rows) < min(total, cap),
        truncated=truncated,
        reason=TRUNCATED_REASON if truncated else "",
    )
