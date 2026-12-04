"""Section-first aggregation for the Epoch V2 statistics workflow.

The plan's rule (section 3.3) is: build section-level basic facts first, then
summarize ``recording × condition``.  Averaging per-section means is not a
valid summary; event-level statistics are computed from the pooled event
durations of every section belonging to the condition, and durations come
from the union of the section intervals instead of per-frame extrapolation.

Input rows are the normalized observation rows produced by
``StatisticsService`` for snapshots pinned to an Epoch V2 section revision.
They carry ``section_id``/``section_condition_id`` frame membership plus
``fixation_section_pairs`` from the MAX_OVERLAP membership layer.  The output
rows keep the legacy cell-summary field names (``epoch_label_id`` carries the
condition identity, marked by ``epoch_identity_kind="v2_condition"``) so the
dataset compiler can consume both paths without a second schema.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from headgaze_v01.application.statistics_metric_calculations import (
    composite_event_identity,
    compute_condition_metrics,
)


def _composite_event_id(row: dict[str, Any], event_id: str) -> str:
    """Stable event identity across recordings, sources and event runs."""
    return composite_event_identity(row, event_id)


#: Effective fixation AOI of a valid fixation that hit no defined AOI
#: (see ``artifact_membership``).  Frames whose gaze lies outside every AOI
#: carry no frame-level AOI, so they form this cell.
OUTSIDE_AOI = "Outside_AOI"

#: Cell fields that describe one AOI.  Every other field of an AOI cell is a
#: condition-level fact shared by all AOI cells of the condition.
AOI_SCOPED_FIELDS = frozenset({
    "fixation_count",
    "fixation_duration_mean_ms",
    "fixation_duration_median_ms",
    "fixation_duration_sd_ms",
    "fixation_rate_hz",
    "first_fixation_latency_ms",
    "aoi_dwell_time_ms",
    "aoi_dwell_proportion",
    "aoi_entry_count",
    "aoi_transition_count",
    "aoi_transition_probability",
})
_AOI_SCOPED_SUFFIXES = (
    "_status",
    "_missing_reason",
    "_numerator_value",
    "_denominator_value",
    "_sample_count",
)


def _is_aoi_scoped_field(key: str) -> bool:
    if key in AOI_SCOPED_FIELDS or key in {"aoi_transition_edges", "n_fixations"}:
        return True
    return any(
        key.endswith(suffix) and key[: -len(suffix)] in AOI_SCOPED_FIELDS
        for suffix in _AOI_SCOPED_SUFFIXES
    )


def _row_epoch_factor(row: dict[str, Any]) -> str:
    """Epoch factor of the section a row was tagged with ("" when unknown)."""
    assignments = tuple(row.get("section_factor_assignments") or ())
    if len(assignments) == 1 and len(tuple(assignments[0])) >= 1:
        return str(tuple(assignments[0])[0])
    return ""


def _event_section_attribution(
    rows: Any,
) -> tuple[dict[str, str], dict[str, int]]:
    """Assign every event to exactly one section (MAX_OVERLAP, reproducible).

    The assignment is a property of the *event*, not of the cell that happens
    to contain one of its frames: an event whose frames straddle two sections
    must be counted in the section the membership rule picked.  Largest overlap
    wins; ties use earlier saved Epoch start then stable section ID, so the
    result does not depend on row order.
    """

    assigned: dict[str, str] = {}
    overlaps: dict[str, int] = {}
    rank: dict[str, tuple[int, int, str]] = {}
    for row in tuple(rows or ()):
        pairs = row.get("event_section_pairs") or row.get("fixation_section_pairs") or ()
        span = row.get("section_interval_us") or (None, None)
        section_start = row.get("section_start_time_us")
        if section_start is None and len(tuple(span)) >= 2:
            section_start = tuple(span)[0]
        try:
            section_start_us = int(section_start)
        except (TypeError, ValueError, OverflowError):
            section_start_us = 2**63 - 1
        for pair_event, pair_section, overlap in tuple(pairs):
            identity = _composite_event_id(row, str(pair_event))
            section_id = str(pair_section or "").strip()
            if not section_id:
                continue
            candidate = (int(overlap or 0), section_start_us, section_id)
            previous = rank.get(identity)
            if previous is None or (-candidate[0], candidate[1], candidate[2]) < (
                -previous[0], previous[1], previous[2]
            ):
                rank[identity] = candidate
                assigned[identity] = candidate[2]
                overlaps[identity] = candidate[0]
    return assigned, overlaps


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _sample_sd(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def _merged_interval_length_us(intervals) -> int:
    total = 0
    current_start: int | None = None
    current_end: int | None = None
    for start, end in sorted((int(a), int(b)) for a, b in intervals if int(b) > int(a)):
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


def _section_interval_us(rows: list[dict[str, Any]]) -> tuple[int, int] | None:
    """Source-relative interval of one section from its rows' frame times."""

    frames = {
        (int(row["frame_idx"]), int(row.get("frame_time_us") or row.get("t_session_us") or 0))
        for row in rows
        if row.get("frame_time_us") is not None or row.get("t_session_us") is not None
    }
    if not frames:
        return None
    ordered = sorted(frames)
    start = ordered[0][1]
    end = ordered[-1][1]
    frame_duration = max(
        (int(row.get("frame_duration_us") or 0) for row in rows), default=0
    )
    if end <= start and frame_duration > 0:
        end = start + frame_duration
    return start, end


def aggregate_condition_sections(
    rows,
    *,
    include_recording: bool = True,
    include_session: bool = False,
    include_aoi: bool = True,
    target_aois=None,
) -> list[dict[str, Any]]:
    """Summarize V2 observation rows into ``recording × condition`` cells.

    Grouping: participant × (session) × (recording) × condition × AOI.  AOI
    sequences are rebuilt inside each section before being concatenated, so
    transitions never cross section, recording or source boundaries.

    ``include_aoi=False`` is the overall-condition request: one cell per
    condition, with no AOI dimension at all.  A missing AOI mapping must never
    split (or drop) overall statistics, and overlap between several AOIs must
    not be counted twice.

    With an AOI dimension, frame rows without a frame-level AOI form the
    ``Outside_AOI`` cell when fixations carry a pinned effective AOI (the
    fixation-level identity the AOI metrics use).  ``target_aois`` adds a
    computed cell for every listed AOI a condition never looked at, so each
    condition has the same AOI rows (count 0, durations not applicable).
    Saccade and blink counts are condition-level, like their rates.
    """

    rows = [row for row in tuple(rows or ()) if row.get("section_id")]
    # Event -> section attribution per Epoch factor.  Computing it per cell
    # would see only that cell's rows and count a straddling event in every
    # condition it touches.  Sections of different factors may overlap, and
    # an event belongs to one section of *each* factor, so the attribution is
    # global within a factor and separate across factors.
    rows_by_factor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        rows_by_factor[_row_epoch_factor(row)].append(row)
    attribution_by_factor = {
        factor: _event_section_attribution(factor_rows)
        for factor, factor_rows in rows_by_factor.items()
    }
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    factor_names = sorted({key for row in rows for key in row if key.startswith("factor_")})
    # Rows grouped by effective fixation AOI already carry Outside_AOI; only
    # frame-level AOI rows need their AOI-less frames named.
    unmapped_key = "UNMAPPED"
    if include_aoi and any(
        str(row.get("event_aoi_assignment_source") or "").upper() == "PINNED_EFFECTIVE_FIXATION"
        for row in rows
    ) and not any(str(row.get("aoi_id") or "") == OUTSIDE_AOI for row in rows):
        unmapped_key = OUTSIDE_AOI
    for row in rows:
        key_parts: list[Any] = [str(row.get("participant_id", ""))]
        if include_session:
            key_parts.append(str(row.get("session_id") or row.get("recording_id") or ""))
        if include_recording:
            key_parts.append(str(row.get("recording_id", "")))
        key_parts.extend((
            str(row.get("section_condition_id") or row.get("section_id") or "UNMAPPED"),
            str(row.get("aoi_id") or unmapped_key) if include_aoi else "",
        ))
        key_parts.extend(row.get(name) for name in factor_names)
        grouped.setdefault(tuple(key_parts), []).append(row)

    # Per condition: its rows, event attribution and the AOI cells built.
    condition_contexts: dict[tuple[Any, ...], dict[str, Any]] = {}

    summaries: list[dict[str, Any]] = []
    for key, items in grouped.items():
        key_index = 0
        participant_id = key[key_index]; key_index += 1
        session_id = None
        if include_session:
            session_id = key[key_index]; key_index += 1
        recording_id = (
            str(items[0].get("recording_id", "")) if include_recording else None
        )
        if include_recording:
            key_index += 1
        condition_id, aoi_id = key[key_index:key_index + 2]
        key_index += 2
        factor_values = key[key_index:]

        assigned_section_by_event, overlap_by_event = attribution_by_factor[
            _row_epoch_factor(items[0])
        ]
        sections: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in items:
            sections[str(item.get("section_id"))].append(item)

        # ---- per-section basic facts ----
        pooled_events: dict[str, dict[str, Any]] = {}
        fixation_overlap_us_by_event: dict[str, int] = {}
        valid_frame_duration_us = 0
        represented_frame_us = 0
        section_interval_us: list[tuple[int, int]] = []
        for section_id in sorted(sections):
            section_rows = sections[section_id]
            distinct_frames: set[int] = set()
            ordered_rows = sorted(
                section_rows,
                key=lambda item: (
                    int(item.get("frame_idx") or 0),
                    str(item.get("analysis_source_id") or ""),
                ),
            )
            for row in ordered_rows:
                frame_index = int(row.get("frame_idx") or 0)
                first_occurrence = frame_index not in distinct_frames
                distinct_frames.add(frame_index)
                duration = int(row.get("frame_duration_us") or row.get("sample_interval_us") or 0)
                if first_occurrence:
                    represented_frame_us += duration
                    if bool(row.get("gaze_valid", True)):
                        valid_frame_duration_us += duration
                event_ids = row.get("event_ids") or ()
                event_types = row.get("event_types") or ()
                durations = row.get("event_durations_ms") or ()
                for index, event_id in enumerate(event_ids):
                    if event_id is None:
                        continue
                    identity = _composite_event_id(row, str(event_id))
                    assigned_section = assigned_section_by_event.get(identity)
                    if assigned_section is not None and assigned_section != section_id:
                        # The membership rule gave this event to another
                        # section, so it does not belong to this cell.
                        continue
                    record = {
                        "event_type": str(event_types[index]) if index < len(event_types) else "other",
                        "duration_ms": (
                            float(durations[index])
                            if index < len(durations) and durations[index] is not None
                            else None
                        ),
                    }
                    if identity not in pooled_events:
                        pooled_events[identity] = record
                    if identity in overlap_by_event:
                        fixation_overlap_us_by_event[identity] = overlap_by_event[identity]
            interval = _section_interval_us(section_rows)
            if interval is not None:
                section_interval_us.append(interval)

        # Section interval unions (from membership facts when present).
        section_spans: dict[str, tuple[int, int]] = {}
        for row in items:
            span = row.get("section_interval_us")
            if span:
                section_spans.setdefault(str(row.get("section_id")), (int(span[0]), int(span[1])))
        if section_spans:
            section_interval_us = sorted(section_spans.values())
        union_us = _merged_interval_length_us(section_interval_us)
        # Distinct frames across the whole cell (per-section distinct frames
        # can share boundaries only across sections, which never overlap).
        all_frames = {
            (str(item.get("section_id")), int(item.get("frame_idx") or 0))
            for item in items
        }

        # ---- pooled event statistics across sections ----
        fixation_records = [
            record for record in pooled_events.values()
            if record["event_type"].lower() == "fixation"
        ]
        fixation_durations = [
            record["duration_ms"] for record in fixation_records
            if record["duration_ms"] is not None
        ]
        saccade_records = [record for record in pooled_events.values() if record["event_type"].lower() == "saccade"]
        saccade_durations = [record["duration_ms"] for record in saccade_records if record["duration_ms"] is not None]
        blink_count = sum(1 for record in pooled_events.values() if record["event_type"].lower() == "blink")
        represented_seconds = union_us / 1_000_000.0 if union_us > 0 else (
            sum(int(item.get("frame_duration_us") or 0) for item in items) / 1_000_000.0
        )
        # ---- AOI sequences are rebuilt at condition level BEFORE the AOI
        # split, so entries/transitions come from the real ordered sequence
        # inside each section and never cross section boundaries ----
        condition_rows = [
            item for item in rows
            if str(item.get("participant_id", "")) == participant_id
            and (
                session_id is None
                or str(item.get("session_id") or item.get("recording_id") or "") == session_id
            )
            and (recording_id is None or str(item.get("recording_id", "")) == recording_id)
            and str(item.get("section_condition_id") or item.get("section_id") or "UNMAPPED") == condition_id
            and all(item.get(name) == value for name, value in zip(factor_names, factor_values))
        ]
        computed = compute_condition_metrics(
            condition_rows,
            target_aoi=str(aoi_id) if include_aoi else None,
            include_aoi=include_aoi,
            assigned_section_by_event=assigned_section_by_event,
        )
        condition_key = (participant_id, session_id, recording_id, condition_id, factor_values)
        context = condition_contexts.setdefault(
            condition_key,
            {
                "rows": condition_rows,
                "assigned": assigned_section_by_event,
                "cells": [],
            },
        )
        row_out: dict[str, Any] = {
            "participant_id": participant_id,
            "session_id": session_id,
            "recording_id": recording_id,
            "epoch_label_id": condition_id,
            "condition_id": condition_id,
            "epoch_identity_kind": "v2_condition",
            "section_count": len(sections),
            # Overall mode carries no AOI identity at all (None, not
            # "UNMAPPED"): the absence of an AOI dimension is not a missing
            # observation.
            "aoi_id": (aoi_id or None) if include_aoi else None,
            "aoi_assignment_status": (
                "UNMAPPED" if include_aoi and str(aoi_id).upper() == "UNMAPPED"
                else "ASSIGNED" if include_aoi
                else None
            ),
            "aoi_missing_reason": next(
                (
                    str(item.get("aoi_missing_reason"))
                    for item in items
                    if item.get("aoi_missing_reason")
                ),
                None,
            ),
            "cell_id": f"{condition_id}|{aoi_id if include_aoi else ''}",
            "n_frames": len(all_frames),
            "n_events": len(pooled_events),
            "n_fixations": len(fixation_records),
            "n_saccades": len(saccade_records),
            "n_blinks": blink_count,
            "n_valid_samples": sum(bool(item.get("gaze_valid", True)) for item in items),
            "valid_sample_count": sum(bool(item.get("gaze_valid", True)) for item in items),
            "coverage_ratio": (
                sum(bool(item.get("gaze_valid", True)) for item in items) / len(items)
                if items else 0.0
            ),
            "valid_gaze_duration_ms": valid_frame_duration_us / 1000.0,
            "fixation_count": len(fixation_records),
            "fixation_duration_mean_ms": (
                sum(fixation_durations) / len(fixation_durations)
                if fixation_durations else None
            ),
            "fixation_duration_median_ms": _median(fixation_durations),
            "fixation_duration_sd_ms": _sample_sd(fixation_durations),
            "fixation_rate_hz": (
                len(fixation_records) / represented_seconds
                if represented_seconds > 0 else None
            ),
            "saccade_duration_mean_ms": (
                sum(saccade_durations) / len(saccade_durations)
                if saccade_durations else None
            ),
            "blink_rate_hz": (
                blink_count / represented_seconds if represented_seconds > 0 else None
            ),
            "aoi_dwell_time_ms": sum(
                int(item.get("frame_duration_us") or item.get("sample_interval_us") or 0)
                * float(item.get("aoi_assignment_weight", 1.0) or 1.0)
                for item in items
                if item.get("aoi_id")
            ) / 1000.0,
            "aoi_entry_count": 0,
            "aoi_transition_count": None,
            "aoi_transition_probability": None,
            "event_rate_hz": (
                len(pooled_events) / represented_seconds
                if pooled_events and represented_seconds > 0 else None
            ),
            "fixation_section_overlap_duration_ms": (
                sum(fixation_overlap_us_by_event.values()) / 1000.0
                if fixation_overlap_us_by_event else None
            ),
            "membership_policy": "MAX_OVERLAP",
            "excluded_count": sum(1 for item in items if item.get("exclusion_reason")),
            "denominator_text": "section interval union (Epoch V2 sections)",
        }
        _apply_computed_metrics(
            row_out,
            computed,
            keep_frame_valid_duration=(
                row_out.get("valid_gaze_duration_ms") is not None and valid_frame_duration_us > 0
            ),
        )
        _apply_aoi_transitions(row_out, computed, aoi_id if include_aoi else None)
        # Saccades and blinks are condition-level events: count them over the
        # condition, like their rates, not over the frames of one AOI cell.
        for count_metric, count_field in (("saccade_count", "n_saccades"), ("blink_count", "n_blinks")):
            result = computed["metrics"].get(count_metric)
            if result is not None and result.status == "OBSERVED" and result.value is not None:
                row_out[count_field] = int(result.value)
        row_out["metric_calculation_version"] = "statistics-metric-calculations/v2"
        row_out["valid_viewing_time_ms"] = row_out["valid_gaze_duration_ms"]
        # Calculation context uses the saved Epoch union; the legacy
        # section_interval_us field may be extended for event membership.
        row_out["epoch_duration_ms"] = computed["represented_duration_ms"]
        for factor_name, factor_value in zip(factor_names, factor_values):
            row_out[factor_name] = factor_value
        summaries.append(row_out)
        context["cells"].append(row_out)

    if include_aoi and target_aois:
        summaries.extend(_missing_target_aoi_cells(condition_contexts, target_aois))
    return summaries


def _apply_computed_metrics(
    row_out: dict[str, Any],
    computed: dict[str, Any],
    *,
    keep_frame_valid_duration: bool,
) -> None:
    for metric_id, result in computed["metrics"].items():
        if metric_id == "vendor_event_unknown_labels":
            row_out[metric_id] = result
            continue
        if metric_id == "valid_gaze_duration_ms" and keep_frame_valid_duration:
            continue
        row_out[metric_id] = result.value
        row_out[f"{metric_id}_status"] = result.status
        row_out[f"{metric_id}_missing_reason"] = result.reason
        if result.denominator is not None:
            row_out[f"{metric_id}_denominator_value"] = result.denominator
        if result.numerator is not None:
            row_out[f"{metric_id}_numerator_value"] = result.numerator
        if result.sample_count is not None:
            row_out[f"{metric_id}_sample_count"] = result.sample_count


def _apply_aoi_transitions(row_out: dict[str, Any], computed: dict[str, Any], aoi_id: Any) -> None:
    row_out["aoi_transition_edges"] = computed["transition_edges"]
    if not aoi_id:
        return
    # aoi_entry_count keeps the fixation-based value computed above.
    # Entries and transitions are NOT re-derived from the per-frame
    # aoi_id sequence: every saccade/blink gap would count as a
    # re-entry, and the registry defines both on fixation AOI runs.
    transitions_from_aoi = [
        edge for edge in computed.get("transition_edges") or ()
        if str(edge.get("from_aoi") or "") == str(aoi_id)
        and edge.get("transition_count") is not None
    ]
    if transitions_from_aoi:
        row_out["aoi_transition_count"] = sum(int(e.get("transition_count") or 0) for e in transitions_from_aoi)
        row_out["aoi_transition_count_status"] = "OBSERVED"
        row_out["aoi_transition_count_missing_reason"] = None
    elif computed["metrics"]["aoi_entry_count"].status == "OBSERVED":
        # Fixation AOI assignment is available, so an AOI without
        # outgoing fixation transitions has a real count of 0.
        row_out["aoi_transition_count"] = 0
        row_out["aoi_transition_count_status"] = "OBSERVED"
        row_out["aoi_transition_count_missing_reason"] = None
    # Otherwise keep the status/missing reason from compute_condition_metrics.


def _missing_target_aoi_cells(
    condition_contexts: dict[tuple[Any, ...], dict[str, Any]],
    target_aois,
) -> list[dict[str, Any]]:
    """Computed cells for target AOIs a condition has no frame rows for.

    The AOI metrics come from the condition's fixations (pinned effective
    AOI), so an AOI that was looked at only through fixation identity still
    gets its real counts; one never looked at gets a count of 0.  The
    condition-level facts are copied from the condition's largest cell.
    """

    output: list[dict[str, Any]] = []
    targets = [str(aoi).strip() for aoi in tuple(target_aois or ()) if str(aoi or "").strip()]
    for context in condition_contexts.values():
        cells = context["cells"]
        if not cells:
            continue
        present = {str(cell.get("aoi_id") or "") for cell in cells}
        proto = max(cells, key=lambda cell: int(cell.get("n_frames") or 0))
        for aoi_id in targets:
            if aoi_id in present or aoi_id.casefold() in {"unmapped", "n/a", "na", "none"}:
                continue
            computed = compute_condition_metrics(
                context["rows"],
                target_aoi=aoi_id,
                include_aoi=True,
                assigned_section_by_event=context["assigned"],
            )
            row_out = {
                key: value for key, value in proto.items() if not _is_aoi_scoped_field(key)
            }
            _apply_computed_metrics(
                row_out,
                {
                    **computed,
                    "metrics": {
                        metric_id: result
                        for metric_id, result in computed["metrics"].items()
                        if metric_id in AOI_SCOPED_FIELDS
                    },
                },
                keep_frame_valid_duration=True,
            )
            row_out["aoi_id"] = aoi_id
            row_out["aoi_assignment_status"] = "ASSIGNED"
            row_out["aoi_missing_reason"] = None
            row_out["cell_id"] = f"{row_out.get('epoch_label_id')}|{aoi_id}"
            fixation_result = computed["metrics"].get("fixation_count")
            row_out["n_fixations"] = (
                int(fixation_result.value)
                if fixation_result is not None and fixation_result.value is not None
                else 0
            )
            _apply_aoi_transitions(row_out, computed, aoi_id)
            output.append(row_out)
            present.add(aoi_id)
    return output
