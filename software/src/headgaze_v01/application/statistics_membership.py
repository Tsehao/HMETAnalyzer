"""Deterministic section membership for Statistics (Epoch V2 workflow).

This module implements the plan's default membership semantics on
source-relative microsecond half-open intervals:

- A fixation belongs to the section with the largest time overlap
  (``membership_policy="MAX_OVERLAP"``).
- Equal overlaps resolve by the earliest section start, then by the stable
  section ID, so the assignment never depends on dict insertion order.
- A fixation with zero overlap stays unassigned with a machine-readable
  reason; it is never force-fitted into a neighbouring section.
- Frame rows join their section by the section's inclusive frame range.
  Sections of one factor never overlap; callers pass one factor's sections
  at a time, since sections of different factors may overlap.

The functions are pure: they read immutable spans and return immutable
assignments without touching the filesystem or the GUI.
"""

from __future__ import annotations

from dataclasses import dataclass

MEMBERSHIP_POLICY_MAX_OVERLAP = "MAX_OVERLAP"
UNASSIGNED_NO_OVERLAP = "NO_SECTION_OVERLAP"
UNASSIGNED_TIME_UNRESOLVED = "SECTION_TIME_UNRESOLVED"


@dataclass(frozen=True)
class SectionSpan:
    """One immutable section interval in source-relative time and frames."""

    section_id: str
    condition_id: str
    start_frame_idx: int
    end_frame_idx: int
    start_time_us: int | None = None
    end_time_exclusive_us: int | None = None
    time_quality: str = "time_unresolved"

    @property
    def time_resolved(self) -> bool:
        return (
            self.start_time_us is not None
            and self.end_time_exclusive_us is not None
            and self.end_time_exclusive_us > self.start_time_us
        )


@dataclass(frozen=True)
class FixationSpan:
    """One fixation event interval (offset treated as inclusive boundary)."""

    event_id: str
    onset_us: int
    offset_us: int


@dataclass(frozen=True)
class FixationAssignment:
    """Membership result for one fixation under the selected policy."""

    event_id: str
    section_id: str | None
    condition_id: str | None
    overlap_us: int = 0
    # None when assigned; otherwise a machine-readable unassigned reason.
    reason: str | None = None


def _overlap_us(fixation: FixationSpan, section: SectionSpan) -> int:
    """Intersection length of a fixation with one half-open section interval."""

    start = max(fixation.onset_us, int(section.start_time_us or 0))
    end = min(fixation.offset_us, int(section.end_time_exclusive_us or 0))
    return max(0, end - start)


def assign_fixations_to_sections(
    fixations,
    sections,
    *,
    policy: str = MEMBERSHIP_POLICY_MAX_OVERLAP,
) -> tuple[FixationAssignment, ...]:
    """Assign every fixation to at most one section by maximum time overlap.

    Sections without resolved time boundaries cannot receive fixations; a
    fixation that reaches no usable section stays unassigned with
    ``SECTION_TIME_UNRESOLVED`` when unresolved sections exist for its span
    and ``NO_SECTION_OVERLAP`` otherwise.
    """

    if policy != MEMBERSHIP_POLICY_MAX_OVERLAP:
        raise ValueError(f"Unsupported membership policy: {policy}")
    all_sections = sections or ()
    resolved = tuple(section for section in all_sections if section.time_resolved)
    has_unresolved = len(all_sections) > len(resolved)
    ordered = sorted(resolved, key=lambda item: item.section_id)
    results: list[FixationAssignment] = []
    for fixation in tuple(fixations or ()):
        best: SectionSpan | None = None
        best_overlap = 0
        for section in ordered:
            overlap = _overlap_us(fixation, section)
            if overlap <= 0:
                continue
            if (
                best is None
                or overlap > best_overlap
                or (
                    overlap == best_overlap
                    and (
                        section.start_time_us < best.start_time_us
                        or (
                            section.start_time_us == best.start_time_us
                            and section.section_id < best.section_id
                        )
                    )
                )
            ):
                best = section
                best_overlap = overlap
        if best is None:
            results.append(
                FixationAssignment(
                    event_id=str(fixation.event_id),
                    section_id=None,
                    condition_id=None,
                    overlap_us=0,
                    reason=(
                        UNASSIGNED_TIME_UNRESOLVED
                        if has_unresolved
                        else UNASSIGNED_NO_OVERLAP
                    ),
                )
            )
            continue
        results.append(
            FixationAssignment(
                event_id=str(fixation.event_id),
                section_id=best.section_id,
                condition_id=best.condition_id,
                overlap_us=best_overlap,
                reason=None,
            )
        )
    return tuple(results)


def resolve_frame_section(frame_index: int, sections) -> SectionSpan | None:
    """Return the section whose inclusive frame range contains the frame.

    Callers pass one factor's sections, which never overlap; the first matching
    section in ``(start_frame_idx, section_id)`` order is returned so a
    malformed payload still yields a deterministic answer.
    """

    index = int(frame_index)
    for section in sorted(sections or (), key=lambda item: (item.start_frame_idx, item.section_id)):
        if int(section.start_frame_idx) <= index <= int(section.end_frame_idx):
            return section
    return None


def merged_section_duration_us(sections) -> int:
    """Total duration of the union of section intervals (no double counting).

    Repeated sections of one condition may not overlap, but the union keeps
    the aggregation honest when a future policy allows overlapping sections.
    """

    intervals = sorted(
        (int(section.start_time_us), int(section.end_time_exclusive_us))
        for section in tuple(sections or ())
        if section.time_resolved
    )
    total = 0
    current_start: int | None = None
    current_end: int | None = None
    for start, end in intervals:
        if current_start is None:
            current_start, current_end = start, end
            continue
        if start <= current_end:
            current_end = max(current_end, end)
            continue
        total += current_end - current_start
        current_start, current_end = start, end
    if current_start is not None:
        total += current_end - current_start
    return total


def _row_factor(row) -> str:
    assignments = tuple(row.get("section_factor_assignments") or ())
    return str(tuple(assignments[0])[0]) if len(assignments) == 1 and tuple(assignments[0]) else ""


def validate_join_cardinality(rows) -> tuple[str, ...]:
    """Return violation codes for composite event identity across sections.

    A fixation assigned to a section must never appear under a second
    section, and a composite event identity
    (``recording|source|event_run|event``) must resolve to exactly one
    section per Epoch factor.  Sections of different factors may overlap, so
    rows tagged for different factors are checked separately.  Violations are reported as stable codes for the quality
    report; the aggregation layer refuses to silently merge them.
    """

    codes: list[str] = []
    identity_section: dict[str, str] = {}
    for row in tuple(rows or ()):
        recording_id = str(row.get("recording_id") or "")
        source_id = str(row.get("analysis_source_id") or "original_scene")
        event_run_id = str(row.get("event_run_id") or "")
        for event_id, section_id, _overlap in tuple(row.get("fixation_section_pairs") or ()):
            identity = f"{recording_id}|{source_id}|{event_run_id}|{event_id}|{_row_factor(row)}"
            if not section_id:
                continue
            previous = identity_section.get(identity)
            if previous is None:
                identity_section[identity] = str(section_id)
            elif previous != str(section_id) and "EVENT_IDENTITY_SECTION_CONFLICT" not in codes:
                codes.append("EVENT_IDENTITY_SECTION_CONFLICT")
    frame_section: dict[tuple[str, int, str], str] = {}
    for row in tuple(rows or ()):
        section_id = str(row.get("section_id") or "")
        if not section_id:
            continue
        key = (str(row.get("recording_id") or ""), int(row.get("frame_idx") or 0), _row_factor(row))
        previous = frame_section.get(key)
        if previous is None:
            frame_section[key] = section_id
        elif previous != section_id and "FRAME_SECTION_CONFLICT" not in codes:
            codes.append("FRAME_SECTION_CONFLICT")
    return tuple(codes)
