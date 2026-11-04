"""Frame-span index and selection rule for AOI Review fixation lookups.

This module must not import Qt so that it can be unit-tested without
PySide6.  ``AOIReviewPage._review_fixation_for_frame`` runs on every playback
frame.  The original implementation evaluated the timeline's span function for
every fixation on each call.  Here the spans are computed once per fixation
tuple (``build_fixation_frame_index``) and the selection rule only inspects the
candidates that the index returns (``select_fixation_for_frame``).

The index answers two questions:

* ``containing(frame)`` - every payload whose inclusive span contains the
  frame (the ``matching`` tuple of the original code);
* ``overlapping(low, high)`` - every payload whose inclusive span meets the
  inclusive range ``[low, high]`` (the +/-2 frame tolerance scans).

Both return payloads in ordinal order, which is the order of the original
linear scan over the fixation tuple, so the selection rule is unchanged.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import Callable, Generic, Iterable, Sequence, TypeVar

P = TypeVar("P")

# Tolerance used when the selected or context fixation is near, but not
# inside, the paused frame.  Kept identical to the original selection rule.
NEAR_FRAME_TOLERANCE = 2


class FixationFrameIndex(Generic[P]):
    """Immutable interval index over ``(ordinal, start, end, payload)`` entries.

    ``start`` and ``end`` are inclusive frame numbers.  An entry whose start or
    end is ``None`` has no span and is never returned, matching the original
    scan which skipped fixations whose span was None.
    """

    __slots__ = ("_starts", "_prefix_max_end", "_ends", "_ordinals", "_payloads")

    def __init__(self, entries: Iterable[tuple[int, int | None, int | None, P]]) -> None:
        rows = [
            (start, end, ordinal, payload)
            for ordinal, start, end, payload in entries
            if start is not None and end is not None
        ]
        # Sorting by start lets bisect bound the candidates.  The ordinal only
        # makes the construction deterministic; results are ordered by ordinal.
        rows.sort(key=lambda row: (row[0], row[2]))
        self._starts: list[int] = [row[0] for row in rows]
        self._ends: list[int] = [row[1] for row in rows]
        self._ordinals: list[int] = [row[2] for row in rows]
        self._payloads: list[P] = [row[3] for row in rows]
        # Non-decreasing running maximum of ``end``.  Every entry before the
        # first index whose running maximum reaches ``low`` ends before
        # ``low`` and cannot overlap the query.
        prefix: list[int] = []
        running: int | None = None
        for end in self._ends:
            running = end if running is None or end > running else running
            prefix.append(running)
        self._prefix_max_end: list[int] = prefix

    def __len__(self) -> int:
        return len(self._payloads)

    def overlapping(self, low: int, high: int) -> tuple[P, ...]:
        """Return payloads with ``start <= high`` and ``end >= low``, by ordinal."""
        # Entries at index >= k start after ``high`` and cannot match.
        k = bisect_right(self._starts, high)
        # Entries before i0 all end before ``low`` and cannot match.
        i0 = bisect_left(self._prefix_max_end, low, 0, k)
        ends = self._ends
        hits = [
            (self._ordinals[index], self._payloads[index])
            for index in range(i0, k)
            if ends[index] >= low
        ]
        hits.sort(key=lambda hit: hit[0])
        return tuple(payload for _ordinal, payload in hits)

    def containing(self, frame: int) -> tuple[P, ...]:
        """Return payloads whose inclusive span contains ``frame``, by ordinal."""
        return self.overlapping(frame, frame)


def build_fixation_frame_index(
    fixations: Sequence[P],
    span_of: Callable[[P], tuple[int, int] | None],
) -> FixationFrameIndex[P]:
    """Index ``fixations`` by the inclusive span ``span_of`` reports for each.

    ``span_of`` is called exactly once per fixation.  A None span leaves the
    fixation out of every query, as the original linear scan did.
    """
    entries: list[tuple[int, int | None, int | None, P]] = []
    for ordinal, fixation in enumerate(fixations):
        span = span_of(fixation)
        if span is None:
            entries.append((ordinal, None, None, fixation))
        else:
            entries.append((ordinal, span[0], span[1], fixation))
    return FixationFrameIndex(entries)


def fixation_identity(fixation: object) -> str:
    """Return the stripped ``fixation_id`` used for selection matching."""
    return str(getattr(fixation, "fixation_id", "") or "").strip()


def select_fixation_for_frame(
    index: FixationFrameIndex[P],
    frame: int,
    *,
    selected_ids: Sequence[str],
    context_fixation_id: str,
    fixation_id_of: Callable[[P], str] = fixation_identity,
) -> P | None:
    """Choose the fixation shown for ``frame``; same rule as the original scan.

    Priority order:

    1. a fixation containing the frame whose id is in ``selected_ids``;
    2. the first fixation within the near-frame tolerance whose id is in
       ``selected_ids``;
    3. the same two steps for ``context_fixation_id``;
    4. otherwise the single fixation containing the frame, or None when zero or
       several fixations contain it.
    """
    matching = index.containing(frame)
    if selected_ids:
        selected = next(
            (
                fixation
                for fixation in matching
                if fixation_id_of(fixation) in selected_ids
            ),
            None,
        )
        if selected is not None:
            return selected
        for fixation in index.overlapping(
            frame - NEAR_FRAME_TOLERANCE, frame + NEAR_FRAME_TOLERANCE
        ):
            if fixation_id_of(fixation) in selected_ids:
                return fixation
    if context_fixation_id:
        selected = next(
            (
                fixation
                for fixation in matching
                if fixation_id_of(fixation) == context_fixation_id
            ),
            None,
        )
        if selected is not None:
            return selected
        for fixation in index.overlapping(
            frame - NEAR_FRAME_TOLERANCE, frame + NEAR_FRAME_TOLERANCE
        ):
            if fixation_id_of(fixation) == context_fixation_id:
                return fixation
    # A paused frame that falls inside overlapping fixations is not a stable
    # fixation identity.  Stay unselected rather than picking one of the rows.
    return matching[0] if len(matching) == 1 else None
