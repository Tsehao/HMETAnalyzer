"""Pure formula implementations for recording × Epoch-condition metrics.

Inputs are normalized, source-pinned observation rows.  This module performs
no I/O and has no Qt dependencies so it can run in the existing materializer
worker and be tested with synthetic observations.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import math
from statistics import median
from typing import Any, Iterable, Mapping

from headgaze_v01.application.statistics_interval_index import (
    IntervalIndex,
    TimeOrderedIndex,
    build_sample_time_index,
)


PUPIL_BLINK_MARGIN_US: int = 20_000


@dataclass(frozen=True)
class MetricValue:
    value: float | int | None
    status: str = "OBSERVED"
    reason: str | None = None
    numerator: float | int | None = None
    denominator: float | int | None = None
    sample_count: int | None = None


def composite_event_identity(row: Mapping[str, Any], event_id: str) -> str:
    """Return the stable event identity used across frame-expanded rows."""

    return "|".join((
        str(row.get("recording_id") or ""),
        str(row.get("analysis_source_id") or "original_scene"),
        str(row.get("event_run_id") or ""),
        str(event_id),
    ))


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _sequence(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        return (value,)
    try:
        return tuple(value)
    except TypeError:
        return (value,)


_EXPLICIT_INVALID_FIELDS: tuple[str, ...] = (
    "event_valid", "event_is_valid", "event_usable", "event_rejected", "event_status", "event_validity",
)

# Per-event array-like fields, in resolution order. The first non-empty value
# wins for each target.
_ARRAY_FIELDS: dict[str, tuple[str, ...]] = {
    "amplitude_deg": ("event_saccade_amplitude_deg", "event_amplitude_deg", "saccade_amplitude_deg"),
    "amplitude_unit": ("event_amplitude_unit", "saccade_amplitude_unit"),
    "centroid_x_px": ("event_centroid_x_px", "event_cx_px"),
    "centroid_y_px": ("event_centroid_y_px", "event_cy_px"),
    "start_x_px": ("event_start_x_px", "start_x_px"),
    "start_y_px": ("event_start_y_px", "start_y_px"),
    "end_x_px": ("event_end_x_px", "end_x_px"),
    "end_y_px": ("event_end_y_px", "end_y_px"),
    "start_ray": ("event_start_gaze_ray", "start_gaze_ray"),
    "end_ray": ("event_end_gaze_ray", "end_gaze_ray"),
    "camera_intrinsics": ("camera_intrinsics", "camera_intrinsic_matrix", "event_camera_intrinsics", "event_camera_intrinsic_matrix"),
    "event_origin": ("event_origin", "event_source_kind", "algorithm_id"),
    "vendor_raw_label": ("vendor_event_type_raw", "event_vendor_event_type_raw", "event_raw_label"),
    "vendor_native_id": ("vendor_event_id", "event_vendor_event_id", "vendor_native_event_id", "vendor_event_native_id", "event_vendor_native_event_id"),
}


def _fallback_name(name: str) -> str:
    return name.removeprefix("event_").removesuffix("s")


def _aligned_value(values: Any, fallback: Any, single_event_id: str, index: int, event_id: str) -> Any:
    """Resolve one field for one event index from already-fetched row values.

    ``values`` is ``row.get(name)`` and ``fallback`` is
    ``row.get(_fallback_name(name))``; ``single_event_id`` is
    ``str(row.get("event_id") or "")``. ``values`` may be a scalar (applies to
    every event), a sequence indexed by event position, or str/bytes (whole
    value). A non-empty Mapping (e.g. a camera intrinsics struct) is also a whole
    value: it has no event-position indexing, so it is never subscripted.
    """
    if isinstance(values, (str, bytes)):
        return values
    if isinstance(values, Mapping) and values:
        return values
    if values is not None:
        try:
            if index < len(values):
                return values[index]
        except (TypeError, IndexError):
            # A scalar validity/unit/provenance field applies to every event
            # carried by this observation row.
            return values
    if single_event_id == event_id:
        return fallback
    return None


# Flat (target, name, fallback_name) rows in resolution order, precomputed once.
_ARRAY_SPECS: tuple[tuple[str, str, str], ...] = tuple(
    (target, name, _fallback_name(name))
    for target, names in _ARRAY_FIELDS.items()
    for name in names
)
_INVALID_SPECS: tuple[tuple[str, str], ...] = tuple(
    (name, _fallback_name(name)) for name in _EXPLICIT_INVALID_FIELDS
)


def _field_plan(row: Mapping[str, Any], specs: tuple[tuple[str, str], ...]) -> list[tuple[str, Any, Any]]:
    """Fields of one row that can yield a value for some event.

    A field whose row value and fallback are both None always resolves to None,
    so it is dropped once per row instead of once per event.
    """
    get = row.get
    plan: list[tuple[str, Any, Any]] = []
    for name, fallback_name in specs:
        values = get(name)
        fallback = get(fallback_name)
        if values is None and fallback is None:
            continue
        plan.append((name, values, fallback))
    return plan


def _array_plan(row: Mapping[str, Any]) -> list[tuple[str, str, Any, Any]]:
    get = row.get
    plan: list[tuple[str, str, Any, Any]] = []
    for target, name, fallback_name in _ARRAY_SPECS:
        values = get(name)
        fallback = get(fallback_name)
        if values is None and fallback is None:
            continue
        plan.append((target, name, values, fallback))
    return plan


def _explicit_invalid(plan: list[tuple[str, Any, Any]], single_event_id: str, index: int, event_id: str) -> bool:
    for name, values, fallback in plan:
        value = _aligned_value(values, fallback, single_event_id, index, event_id)
        if value is None:
            continue
        normalized = str(value).strip().casefold()
        if name == "event_rejected" and normalized in {"true", "1", "yes", "rejected"}:
            return True
        if name != "event_rejected" and (
            normalized in {"invalid", "rejected", "false", "no", "0"}
        ):
            return True
    return False


def _parse_section_pairs(pairs: Iterable[Any]) -> dict[str, list[tuple[str, int]]]:
    """Group well-formed (event_id, section_id, overlap) pairs by event id.

    Malformed entries (wrong arity, non-int overlap) are skipped, as before.
    """
    by_event: dict[str, list[tuple[str, int]]] = {}
    for pair in pairs:
        try:
            pair_id, section_id, overlap = tuple(pair)[:3]
            key = str(pair_id)
            entry = (str(section_id), int(overlap or 0))
        except (TypeError, ValueError, OverflowError):
            continue
        by_event.setdefault(key, []).append(entry)
    return by_event


def _event_intervals(row: Mapping[str, Any]) -> dict[str, tuple[int, int]]:
    intervals: dict[str, tuple[int, int]] = {}
    for item in tuple(row.get("event_intervals_us") or ()):
        try:
            event_id, start, end = tuple(item)[:3]
            if event_id is None:
                continue
            start_us, end_us = int(start), int(end)
        except (TypeError, ValueError, OverflowError):
            continue
        intervals[str(event_id)] = (start_us, end_us)
    singular = str(row.get("event_id") or "")
    start = row.get("event_onset_us") or row.get("onset_us")
    end = row.get("event_offset_us") or row.get("offset_us")
    if singular and start is not None and end is not None:
        try:
            intervals.setdefault(singular, (int(start), int(end)))
        except (TypeError, ValueError, OverflowError):
            pass
    return intervals


def _event_records(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for row in rows:
        ids = row.get("event_ids")
        if ids is None:
            one = row.get("event_id")
            ids = (one,) if one not in (None, "") else ()
        ids = _sequence(ids)
        types = _sequence(row.get("event_types")) or ((row.get("event_type"),) if row.get("event_type") else ())
        durations = _sequence(row.get("event_durations_ms")) or ((row.get("event_duration_ms"),) if row.get("event_duration_ms") is not None else ())
        aoi_raw = row.get("event_aoi_ids")
        aoi_ids = _sequence(aoi_raw) if aoi_raw is not None else None
        intervals = _event_intervals(row)
        pairs = row.get("event_section_pairs") or row.get("fixation_section_pairs") or ()
        recording_id = str(row.get("recording_id") or "")
        source_id = str(row.get("analysis_source_id") or "original_scene")
        run_id = str(row.get("event_run_id") or "")
        # Same string as composite_event_identity(row, event_id) for every event.
        identity_prefix = f"{recording_id}|{source_id}|{run_id}|"
        vendor_context = (recording_id, source_id, run_id)
        single_event_id = str(row.get("event_id") or "")
        aoi_id_value = row.get("aoi_id")
        aoi_present_row = aoi_ids is not None or aoi_id_value is not None
        pinned_source = str(row.get("event_aoi_assignment_source") or "").upper() == "PINNED_EFFECTIVE_FIXATION"
        array_plan: list[tuple[str, str, Any, Any]] | None = None
        invalid_plan: list[tuple[str, Any, Any]] | None = None
        pairs_by_event: dict[str, list[tuple[str, int]]] | None = None
        for index, raw_id in enumerate(ids):
            if raw_id in (None, ""):
                continue
            event_id = str(raw_id)
            identity = identity_prefix + event_id
            if array_plan is None:
                array_plan = _array_plan(row)
                invalid_plan = _field_plan(row, _INVALID_SPECS)
            event_type = str(types[index] if index < len(types) else row.get("event_type") or "other").casefold()
            interval = intervals.get(event_id)
            start_us = interval[0] if interval else None
            end_us = interval[1] if interval else None
            duration = _number(durations[index]) if index < len(durations) else None
            if duration is None and start_us is not None and end_us is not None and end_us >= start_us:
                duration = (end_us - start_us) / 1000.0
            aoi_present = aoi_present_row
            raw_aoi = aoi_ids[index] if aoi_ids is not None and index < len(aoi_ids) else aoi_id_value
            aoi_value = str(raw_aoi).strip() if raw_aoi not in (None, "") else "UNMAPPED"
            if aoi_value.casefold() in {"unmapped", "n/a", "na", "none"}:
                aoi_value = "UNMAPPED"
            record = records.get(identity)
            if record is None:
                record = {
                    "event_id": event_id,
                    "identity": identity,
                    "event_type": event_type,
                    "duration_ms": duration,
                    "start_us": start_us,
                    "end_us": end_us,
                    "effective_aoi": aoi_value if aoi_present else None,
                    "aoi_pinned": bool(
                        aoi_present and (
                            pinned_source
                            or aoi_id_value is not None
                        )
                    ),
                    "valid": True,
                    "section_pairs": [],
                    "amplitude_deg": None,
                    "amplitude_is_verified_degrees": False,
                    "amplitude_unit": None,
                    "centroid_x_px": None,
                    "centroid_y_px": None,
                    "start_x_px": None,
                    "start_y_px": None,
                    "end_x_px": None,
                    "end_y_px": None,
                    "start_ray": None,
                    "end_ray": None,
                    "camera_intrinsics": None,
                    "event_origin": None,
                    "vendor_raw_label": None,
                    "vendor_native_id": None,
                    "vendor_context": vendor_context,
                }
                records[identity] = record
            if record["duration_ms"] is None and duration is not None:
                record["duration_ms"] = duration
            if record["start_us"] is None:
                record["start_us"] = start_us if start_us is not None else _number(
                    row.get("frame_time_us")
                    if row.get("frame_time_us") is not None
                    else row.get("t_session_us")
                )
            if record["end_us"] is None and end_us is not None:
                record["end_us"] = end_us
            if aoi_present and not record["aoi_pinned"] and pinned_source:
                record["effective_aoi"] = aoi_value
                record["aoi_pinned"] = True
            # `and` short-circuits: once invalid, later fields are not inspected.
            if record["valid"]:
                record["valid"] = not _explicit_invalid(invalid_plan, single_event_id, index, event_id)
            if pairs_by_event is None:
                pairs_by_event = _parse_section_pairs(pairs)
            matched_pairs = pairs_by_event.get(event_id)
            if matched_pairs:
                record["section_pairs"].extend(matched_pairs)
            for target, name, values, fallback in array_plan:
                if record[target] is not None:
                    continue
                value = _aligned_value(values, fallback, single_event_id, index, event_id)
                if value not in (None, ""):
                    record[target] = value
                    if target == "amplitude_deg" and name.casefold().endswith("_deg"):
                        record["amplitude_is_verified_degrees"] = True
    return records


def _section_ids(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    return {str(row.get("section_id")) for row in rows if row.get("section_id") not in (None, "")}


def _section_spans(rows: Iterable[Mapping[str, Any]]) -> dict[str, tuple[int, int]]:
    spans: dict[str, tuple[int, int]] = {}
    for row in rows:
        section_id = str(row.get("section_id") or "")
        if not section_id:
            continue
        start = row.get("section_start_time_us")
        end = row.get("section_end_exclusive_time_us")
        if start is None or end is None:
            span = row.get("section_interval_us")
            if span and len(tuple(span)) >= 2:
                start, end = tuple(span)[:2]
        try:
            bounds = (int(start), int(end))
        except (TypeError, ValueError, OverflowError):
            continue
        if bounds[1] > bounds[0]:
            spans[section_id] = bounds
    return spans


def _choose_pair_section(record: Mapping[str, Any], spans: Mapping[str, tuple[int, int]]) -> str | None:
    pairs = tuple(record.get("section_pairs") or ())
    candidates = [
        (int(overlap), spans.get(str(section_id), (2**63 - 1, 2**63 - 1))[0], str(section_id))
        for section_id, overlap in pairs
        if str(section_id)
    ]
    return min(candidates, key=lambda item: (-item[0], item[1], item[2]))[2] if candidates else None


def _choose_interval_section(record: Mapping[str, Any], spans: Mapping[str, tuple[int, int]]) -> str | None:
    start, end = record.get("start_us"), record.get("end_us")
    if start is None or end is None or int(end) < int(start):
        return None
    candidates = []
    for section_id, (section_start, section_end) in spans.items():
        overlap = max(0, min(int(end), section_end) - max(int(start), section_start))
        if overlap > 0:
            candidates.append((overlap, section_start, section_id))
    return min(candidates, key=lambda item: (-item[0], item[1], item[2]))[2] if candidates else None


def _attributed_events(
    rows: list[Mapping[str, Any]],
    *,
    assignments: Mapping[str, str] | None,
    allowed_sections: set[str],
) -> tuple[dict[str, dict[str, Any]], bool]:
    records = _event_records(rows)
    spans = _section_spans(rows)
    sectioned = bool(allowed_sections)
    output: dict[str, dict[str, Any]] = {}
    for identity, record in records.items():
        if not record["valid"]:
            continue
        assigned = str((assignments or {}).get(identity) or "")
        if not assigned and record["section_pairs"]:
            assigned = str(_choose_pair_section(record, spans) or "")
        if not assigned and record["start_us"] is not None and record["end_us"] is not None:
            assigned = str(_choose_interval_section(record, spans) or "")
        if sectioned and assigned not in allowed_sections:
            # A missing membership is not silently assigned by its repeated
            # frame rows. Exact event/section overlap is required.
            continue
        record["assigned_section"] = assigned
        output[identity] = record
    event_present = any(bool(row.get("event_channel_present")) for row in rows) or any(
        row.get("event_ids") is not None or row.get("event_id") is not None for row in rows
    )
    return output, event_present


def _sample_records(
    rows: list[Mapping[str, Any]],
    *,
    allowed_sections: set[str],
) -> list[dict[str, Any]]:
    spans = _section_spans(rows)
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        section_id = str(row.get("section_id") or "")
        if allowed_sections and section_id not in allowed_sections:
            continue
        timestamp = _number(
            row.get("t_session_us")
            if row.get("t_session_us") is not None
            else row.get("frame_time_us")
            if row.get("frame_time_us") is not None
            else row.get("scene_frame_time_us")
        )
        duration = _number(row.get("sample_interval_us") if row.get("sample_interval_us") is not None else row.get("frame_duration_us"))
        if timestamp is None:
            continue
        explicit_start = _number(row.get("sample_interval_start_us"))
        start = explicit_start if explicit_start is not None else (timestamp - duration if duration is not None and duration > 0 else timestamp)
        end = timestamp if explicit_start is not None else (timestamp if duration is not None and duration > 0 else timestamp)
        if explicit_start is not None and duration is not None and duration > 0:
            end = explicit_start + duration
        if end < start:
            continue
        overlap_us = max(0.0, end - start)
        clipped_interval: tuple[float, float] | None = (
            (start, end) if overlap_us > 0 else None
        )
        timestamp_in_section = False
        if allowed_sections:
            if section_id in spans:
                section_start, section_end = spans[section_id]
                clipped_start = max(start, section_start)
                clipped_end = min(end, section_end)
                overlap_us = max(0.0, clipped_end - clipped_start)
                clipped_interval = (
                    (clipped_start, clipped_end) if overlap_us > 0 else None
                )
                # A timestamped point sample remains usable by point-based
                # metrics even when its source has no interval duration.
                # Saved Epoch end is exclusive.
                timestamp_in_section = section_start <= timestamp < section_end
            else:
                timestamp_in_section = section_id in allowed_sections
                if duration is not None and duration > 0:
                    overlap_us = duration
                    clipped_interval = (start, end)
        if overlap_us <= 0 and not timestamp_in_section:
            continue
        source = str(row.get("analysis_source_id") or "original_scene")
        sample_id = row.get("sample_id")
        if sample_id not in (None, ""):
            key = (source, str(row.get("recording_id") or ""), str(sample_id))
        else:
            key = (source, str(row.get("recording_id") or ""), section_id, timestamp, row.get("frame_idx"), row.get("gaze_x_px"), row.get("gaze_y_px"))
        record = {
            "timestamp_us": timestamp,
            "duration_us": overlap_us,
            "represented_intervals": [clipped_interval] if clipped_interval else [],
            "section_id": section_id,
            "gaze_valid": row.get("gaze_valid") is True,
            "x_px": _number(row.get("gaze_x_px")),
            "y_px": _number(row.get("gaze_y_px")),
            "ray": _ray_from_row(row),
            "pupil_left_mm": _number(row.get("left_pupil_size_mm") if row.get("left_pupil_size_mm") is not None else row.get("pupil_left_mm")),
            "pupil_right_mm": _number(row.get("right_pupil_size_mm") if row.get("right_pupil_size_mm") is not None else row.get("pupil_right_mm")),
            "pupil_left_valid": _flag(row, ("pupil_left_valid", "left_pupil_valid", "pupil_valid_left")),
            "pupil_right_valid": _flag(row, ("pupil_right_valid", "right_pupil_valid", "pupil_valid_right")),
            "pupil_flags_present": any(name in row for name in ("pupil_left_valid", "left_pupil_valid", "pupil_valid_left", "pupil_right_valid", "right_pupil_valid", "pupil_valid_right")),
            # Gaze validity is not a proxy for pupil validity: a pupil can be
            # measurable while the gaze coordinate is invalid. Only an
            # explicit source-level invalid flag excludes the sample here.
            "source_valid": row.get("source_valid") is not False,
            "occluded": any(
                _flag(row, (name,)) is True
                for name in ("occluded", "pupil_occluded", "eye_occluded", "in_blink")
            ),
            "pupil_channel_present": bool(row.get("pupil_channel_present")) or any(name in row for name in ("left_pupil_size_mm", "right_pupil_size_mm", "pupil_left_mm", "pupil_right_mm")),
        }
        previous = seen.get(key)
        if previous is None:
            seen[key] = record
            continue
        # A source sample may be repeated by joins across multiple saved
        # sections. Its represented duration is the union of all clipped
        # intervals, not the longest individual section overlap and not the
        # sum (which would double-count overlapping sections).
        merged: list[tuple[float, float]] = []
        for interval_start, interval_end in sorted(
            (*previous["represented_intervals"], *record["represented_intervals"])
        ):
            if not merged or interval_start > merged[-1][1]:
                merged.append((interval_start, interval_end))
            else:
                merged[-1] = (
                    merged[-1][0], max(merged[-1][1], interval_end)
                )
        previous["represented_intervals"] = merged
        previous["duration_us"] = sum(
            interval_end - interval_start
            for interval_start, interval_end in merged
        )
    return sorted(seen.values(), key=lambda item: (item["timestamp_us"], item["section_id"]))


def _flag(row: Mapping[str, Any], names: tuple[str, ...]) -> bool | None:
    for name in names:
        if name in row:
            value = row.get(name)
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            if isinstance(value, str):
                lowered = value.strip().casefold()
                if lowered in {"true", "yes", "1", "valid"}:
                    return True
                if lowered in {"false", "no", "0", "invalid"}:
                    return False
    return None


def _ray_from_row(row: Mapping[str, Any]) -> tuple[float, float, float] | None:
    for names in (
        ("gaze_ray_x", "gaze_ray_y", "gaze_ray_z"),
        ("gaze_direction_x", "gaze_direction_y", "gaze_direction_z"),
        ("left_gaze_direction_x", "left_gaze_direction_y", "left_gaze_direction_z"),
        ("right_gaze_direction_x", "right_gaze_direction_y", "right_gaze_direction_z"),
        ("ray_x", "ray_y", "ray_z"),
    ):
        values = tuple(_number(row.get(name)) for name in names)
        if all(value is not None for value in values):
            return _normalize_vector(values)
    raw = (
        row.get("gaze_ray")
        or row.get("gaze_direction")
        or row.get("left_gaze_direction")
        or row.get("right_gaze_direction")
    )
    if isinstance(raw, (tuple, list)) and len(raw) == 3:
        values = tuple(_number(item) for item in raw)
        if all(value is not None for value in values):
            return _normalize_vector(values)
    return None


def _normalize_vector(vector: Iterable[float]) -> tuple[float, float, float] | None:
    values = tuple(float(item) for item in vector)
    norm = math.sqrt(sum(item * item for item in values))
    if not math.isfinite(norm) or norm <= 0:
        return None
    return tuple(item / norm for item in values)  # type: ignore[return-value]


def _angle_degrees(first: Iterable[float], second: Iterable[float]) -> float | None:
    a, b = _normalize_vector(first), _normalize_vector(second)
    if a is None or b is None:
        return None
    dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))
    return math.degrees(math.acos(dot))


def _union_duration_us(spans: Mapping[str, tuple[int, int]]) -> int:
    intervals = sorted(spans.values())
    total = 0
    current_start = current_end = None
    for start, end in intervals:
        if current_start is None:
            current_start, current_end = start, end
        elif start <= current_end:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    if current_start is not None:
        total += current_end - current_start
    return total


def _result(value: float | int | None, status: str = "OBSERVED", reason: str | None = None, **kwargs) -> MetricValue:
    return MetricValue(value=value if status == "OBSERVED" else None, status=status, reason=reason, **kwargs)


def _missing(reason: str) -> MetricValue:
    return _result(None, "MISSING", reason)


def _na(reason: str) -> MetricValue:
    return _result(None, "NOT_APPLICABLE", reason)


def _pinned_aoi_available(rows: Iterable[Mapping[str, Any]]) -> bool:
    return any(
        (
            str(row.get("event_aoi_assignment_source") or "").upper() == "PINNED_EFFECTIVE_FIXATION"
            and row.get("event_aoi_ids") is not None
        )
        or row.get("aoi_id") is not None
        for row in rows
    )


def _selected_fixations(events: Mapping[str, Mapping[str, Any]], target_aoi: str | None) -> list[dict[str, Any]]:
    fixations = [dict(item) for item in events.values() if item["event_type"] == "fixation"]
    if target_aoi is None:
        return fixations
    normalized_target = "UNMAPPED" if target_aoi.casefold() in {"unmapped", "n/a", "na"} else target_aoi
    return [item for item in fixations if item.get("effective_aoi") == normalized_target]


def _duration_metric(values: list[float], *, event_count: int, insufficient_reason: str) -> MetricValue:
    if event_count == 0:
        return _na("NO_FIXATION")
    if not values:
        return _missing("FIXATION_DURATION_UNAVAILABLE")
    return _result(sum(values) / len(values), numerator=sum(values), denominator=len(values), sample_count=len(values))


def _transition_edges(fixations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fixation in fixations:
        sec = str(fixation.get("assigned_section") or "")
        groups[sec].append(fixation)

    counts: Counter[tuple[str, str]] = Counter()
    aoi_ids: set[str] = set()

    for sec_fixations in groups.values():
        ordered = sorted(
            sec_fixations,
            key=lambda item: (
                item.get("start_us") if item.get("start_us") is not None else 2**63 - 1,
                item.get("end_us") if item.get("end_us") is not None else 2**63 - 1,
                str(item.get("event_id") or ""),
            ),
        )
        previous: str | None = None
        for fixation in ordered:
            current = fixation.get("effective_aoi")
            if current in (None, "UNMAPPED"):
                previous = None
                continue
            current = str(current)
            aoi_ids.add(current)
            if previous is not None and current != previous:
                counts[(previous, current)] += 1
            previous = current
    edges: list[dict[str, Any]] = []
    for source in sorted(aoi_ids):
        outgoing = sum(count for (origin, _destination), count in counts.items() if origin == source)
        for destination in sorted(aoi_ids):
            if source == destination:
                continue
            count = counts.get((source, destination), 0)
            edges.append({
                "from_aoi": source,
                "to_aoi": destination,
                "transition_count": count,
                "transition_probability": count / outgoing if outgoing else None,
                "transition_count_status": "OBSERVED",
                "transition_probability_status": "OBSERVED" if outgoing else "NOT_APPLICABLE",
                "transition_probability_reason": None if outgoing else "NO_OUTGOING_TRANSITION",
                "outgoing_transition_count": outgoing,
            })
    if not edges:
        edges.append({
            "from_aoi": None,
            "to_aoi": None,
            "transition_count": None,
            "transition_probability": None,
            "transition_count_status": "NOT_APPLICABLE",
            "transition_probability_status": "NOT_APPLICABLE",
            "transition_count_reason": "NO_MAPPED_TRANSITION_PAIR",
            "transition_probability_reason": "NO_OUTGOING_TRANSITION",
            "outgoing_transition_count": 0,
        })
    return edges


def _median_filter_three(values: list[float]) -> list[float]:
    return [median(values[max(0, index - 1):min(len(values), index + 2)]) for index in range(len(values))]


def _sorted_timestamps(samples: list[dict[str, Any]]) -> list[Any] | None:
    """Return the timestamp column if it is safe to bisect, else None.

    Safe means: every timestamp is an int/float (not NaN) and the sequence is
    non-decreasing. Anything else makes the caller use the original full scan.
    """

    try:
        timestamps = [sample["timestamp_us"] for sample in samples]
    except (KeyError, TypeError):
        return None
    for value in timestamps:
        if not isinstance(value, (int, float)) or value != value:
            return None
    if any(earlier > later for earlier, later in zip(timestamps, timestamps[1:])):
        return None
    return timestamps


class _SampleWindowLookup:
    """Per-call candidate lookup for per-event scans over ``samples``.

    ``candidates(start, end)`` returns a contiguous slice of ``samples`` that
    is guaranteed to contain every sample with ``start <= timestamp <= end``,
    in original list order. Callers still apply their original predicates to
    the slice, so the filtered result is identical to a full scan. The
    timestamp column is built lazily, once, and only if a fallback is needed.
    """

    __slots__ = ("_samples", "_timestamps", "_built")

    def __init__(self, samples: list[dict[str, Any]]) -> None:
        self._samples = samples
        self._timestamps: list[Any] | None = None
        self._built = False

    def candidates(self, start: Any, end: Any) -> list[dict[str, Any]]:
        if start is None or end is None:
            # The callers' predicates reject every sample when either bound
            # is missing, so no candidate can match.
            return []
        if not self._built:
            self._timestamps = _sorted_timestamps(self._samples)
            self._built = True
        if self._timestamps is None:
            return self._samples
        try:
            lower = bisect_left(self._timestamps, start)
            upper = bisect_right(self._timestamps, end)
        except TypeError:
            return self._samples
        return self._samples[lower:upper] if upper > lower else []


def _velocity_peak(
    event: Mapping[str, Any],
    samples: list[dict[str, Any]],
    median_dt_us: float | None,
    *,
    sample_time_index: TimeOrderedIndex | None = None,
) -> float | None:
    if median_dt_us is None or median_dt_us <= 0 or event.get("start_us") is None or event.get("end_us") is None:
        return None
    if sample_time_index is None:
        sample_time_index = build_sample_time_index(samples)
    # Window lookup returns sample positions in original list order.
    inside = [
        sample
        for sample in (samples[position] for position in sample_time_index.window_positions(event["start_us"], event["end_us"]))
        if sample.get("ray") is not None
        and sample.get("gaze_valid", True) is not False
    ]
    if len(inside) < 4:
        return None
    segments: list[list[float]] = []
    current: list[float] = []
    previous = None
    for sample in inside:
        if previous is None:
            previous = sample
            continue
        dt = sample["timestamp_us"] - previous["timestamp_us"]
        if dt <= 0 or dt > 2.5 * median_dt_us:
            if current:
                segments.append(current)
            current = []
            previous = sample
            continue
        angle = _angle_degrees(previous["ray"], sample["ray"])
        if angle is None:
            if current:
                segments.append(current)
            current = []
        else:
            current.append(angle / (dt / 1_000_000.0))
        previous = sample
    if current:
        segments.append(current)
    valid_peaks = [max(_median_filter_three(segment)) for segment in segments if len(segment) >= 3]
    return max(valid_peaks) if valid_peaks else None


def _pupil_samples_outside_blinks(
    samples: list[dict[str, Any]],
    events: Mapping[str, Mapping[str, Any]],
    *,
    blink_margin_us: int = PUPIL_BLINK_MARGIN_US,
) -> list[dict[str, Any]]:
    """Return pupil-valid samples outside any blink interval (±20 ms margin)."""

    blink_intervals = IntervalIndex(
        (event["start_us"] - blink_margin_us, event["end_us"] + blink_margin_us, None)
        for event in events.values()
        if event["event_type"] == "blink"
        and event.get("start_us") is not None
        and event.get("end_us") is not None
        and event["end_us"] >= event["start_us"]
    )
    return [
        sample
        for sample in samples
        if sample["pupil_channel_present"]
        and sample["pupil_flags_present"]
        and not sample["occluded"]
        and sample["source_valid"]
        and not blink_intervals.covered(sample["timestamp_us"])
    ]


def _inverse_intrinsic_ray(x: float, y: float, matrix: Any) -> tuple[float, float, float] | None:
    if isinstance(matrix, Mapping):
        fx, fy = _number(matrix.get("fx")), _number(matrix.get("fy"))
        cx, cy = _number(matrix.get("cx")), _number(matrix.get("cy"))
        if fx and fy and cx is not None and cy is not None:
            return _normalize_vector(((x - cx) / fx, (y - cy) / fy, 1.0))
    try:
        k = [[float(value) for value in row] for row in matrix]
        if len(k) != 3 or any(len(row) != 3 for row in k):
            return None
        a, b, c = k[0]
        d, e, f = k[1]
        g, h, i = k[2]
        determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
        if not math.isfinite(determinant) or abs(determinant) < 1e-12:
            return None
        inverse = (
            ((e * i - f * h) / determinant, (c * h - b * i) / determinant, (b * f - c * e) / determinant),
            ((f * g - d * i) / determinant, (a * i - c * g) / determinant, (c * d - a * f) / determinant),
            ((d * h - e * g) / determinant, (b * g - a * h) / determinant, (a * e - b * d) / determinant),
        )
        return _normalize_vector(tuple(row[0] * x + row[1] * y + row[2] for row in inverse))
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None


def _event_ray(value: Any) -> tuple[float, float, float] | None:
    if isinstance(value, (tuple, list)) and len(value) == 3:
        values = tuple(_number(item) for item in value)
        if all(item is not None for item in values):
            return _normalize_vector(values)
    return None


def compute_condition_metrics(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    target_aoi: str | None = None,
    include_aoi: bool = False,
    assigned_section_by_event: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Calculate metric values/statuses for one recording-condition cell.

    Repeated sections are pooled before formula evaluation. If AOI output is
    requested, fixation-only metrics are filtered using pinned effective AOI;
    all other event and gaze measures remain condition-level.
    """

    rows = [dict(row) for row in source_rows]
    section_ids = _section_ids(rows)
    events, event_channel = _attributed_events(
        rows,
        assignments=assigned_section_by_event,
        allowed_sections=section_ids,
    )
    samples = _sample_records(rows, allowed_sections=section_ids)
    sample_window = _SampleWindowLookup(samples)
    spans = _section_spans(rows)
    if not spans:
        for sample in samples:
            if sample["duration_us"] > 0:
                end = int(sample["timestamp_us"])
                spans.setdefault(str(sample["section_id"] or "__all__"), (end - int(sample["duration_us"]), end))
    represented_us = _union_duration_us(spans)
    represented_seconds = represented_us / 1_000_000.0
    results: dict[str, MetricValue] = {}

    gaze_channel = any(bool(row.get("gaze_channel_present")) for row in rows) or any(
        "gaze_valid" in row for row in rows
    )
    represented_sample_intervals = [item for item in samples if item["duration_us"] > 0]
    if not gaze_channel:
        results["valid_sample_count"] = _missing("NO_GAZE_SOURCE")
        results["valid_gaze_duration_ms"] = _missing("NO_GAZE_SOURCE")
        results["gaze_valid_rate"] = _missing("NO_GAZE_SOURCE")
    else:
        valid_samples = [item for item in samples if item["gaze_valid"]]
        total_interval_us = sum(item["duration_us"] for item in represented_sample_intervals)
        valid_interval_us = sum(item["duration_us"] for item in valid_samples if item["duration_us"] > 0)
        results["valid_sample_count"] = _result(len(valid_samples), numerator=len(valid_samples), sample_count=len(samples))
        results["valid_gaze_duration_ms"] = _result(valid_interval_us / 1000.0, numerator=valid_interval_us / 1000.0, denominator=total_interval_us / 1000.0, sample_count=len(valid_samples))
        results["gaze_valid_rate"] = (
            _result(valid_interval_us / total_interval_us, numerator=valid_interval_us, denominator=total_interval_us, sample_count=len(samples))
            if total_interval_us > 0 else _missing("NO_GAZE_INTERVAL")
        )

    if not event_channel:
        for metric_id in ("fixation_count", "saccade_count", "blink_count", "event_rate_hz"):
            results[metric_id] = _missing("NO_EVENT_SOURCE")
        for metric_id in ("fixation_duration_mean_ms", "fixation_duration_median_ms", "fixation_duration_sd_ms", "fixation_rate_hz", "saccade_duration_mean_ms", "blink_rate_hz"):
            results[metric_id] = _missing("NO_EVENT_SOURCE")
    else:
        all_fixations = [item for item in events.values() if item["event_type"] == "fixation"]
        aoi_pinned = _pinned_aoi_available(rows)
        if include_aoi and target_aoi is not None:
            if not aoi_pinned:
                selected_fixations = []
                results["fixation_count"] = _missing("EFFECTIVE_FIXATION_AOI_UNAVAILABLE")
            else:
                selected_fixations = _selected_fixations(events, target_aoi)
                results["fixation_count"] = _result(len(selected_fixations), numerator=len(selected_fixations), sample_count=len(selected_fixations))
        else:
            selected_fixations = all_fixations
            results["fixation_count"] = _result(len(selected_fixations), numerator=len(selected_fixations), sample_count=len(selected_fixations))
        durations = [float(item["duration_ms"]) for item in selected_fixations if _number(item.get("duration_ms")) is not None and float(item["duration_ms"]) >= 0]
        results["fixation_duration_mean_ms"] = _duration_metric(durations, event_count=len(selected_fixations), insufficient_reason="INSUFFICIENT_FIXATIONS")
        results["fixation_duration_median_ms"] = (
            _na("NO_FIXATION") if not selected_fixations else
            _result(float(median(durations)), numerator=len(durations), denominator=len(durations), sample_count=len(durations)) if durations else
            _missing("FIXATION_DURATION_UNAVAILABLE")
        )
        results["fixation_duration_sd_ms"] = (
            _na("NO_FIXATION") if not selected_fixations else
            _na("INSUFFICIENT_FIXATIONS") if len(durations) < 2 else
            _result(math.sqrt(sum((value - sum(durations) / len(durations)) ** 2 for value in durations) / (len(durations) - 1)), sample_count=len(durations))
        )
        results["fixation_rate_hz"] = (
            _result(len(selected_fixations) / represented_seconds, numerator=len(selected_fixations), denominator=represented_seconds, sample_count=len(selected_fixations))
            if represented_seconds > 0 else _missing("ZERO_EPOCH_DURATION")
        )
        saccades = [item for item in events.values() if item["event_type"] == "saccade"]
        blinks = [item for item in events.values() if item["event_type"] == "blink"]
        recognized = [item for item in events.values() if item["event_type"] not in {"", "unknown", "other", "none"}]
        results["saccade_count"] = _result(len(saccades), numerator=len(saccades), sample_count=len(saccades))
        results["blink_count"] = _result(len(blinks), numerator=len(blinks), sample_count=len(blinks))
        saccade_durations = [float(item["duration_ms"]) for item in saccades if _number(item.get("duration_ms")) is not None and float(item["duration_ms"]) >= 0]
        results["saccade_duration_mean_ms"] = (
            _na("NO_SACCADE") if not saccades else
            _result(sum(saccade_durations) / len(saccade_durations), numerator=sum(saccade_durations), denominator=len(saccade_durations), sample_count=len(saccade_durations)) if saccade_durations else
            _missing("SACCADE_DURATION_UNAVAILABLE")
        )
        results["blink_rate_hz"] = _result(len(blinks) / represented_seconds, numerator=len(blinks), denominator=represented_seconds, sample_count=len(blinks)) if represented_seconds > 0 else _missing("ZERO_EPOCH_DURATION")
        results["event_rate_hz"] = _result(len(recognized) / represented_seconds, numerator=len(recognized), denominator=represented_seconds, sample_count=len(recognized)) if represented_seconds > 0 else _missing("ZERO_EPOCH_DURATION")

    # AOI statistics always use the pinned fixation-level assignment. There is
    # deliberately no frame-AOI fallback here.
    aoi_applicable = include_aoi and target_aoi not in (None, "")
    pinned = _pinned_aoi_available(rows)
    fixations_all = [item for item in events.values() if item["event_type"] == "fixation"]
    if not aoi_applicable:
        aoi_status = _na("AOI_DIMENSION_REQUIRED")
        for metric_id in ("aoi_dwell_time_ms", "aoi_entry_count", "aoi_dwell_proportion"):
            results[metric_id] = aoi_status
    elif str(target_aoi).casefold() in {"unmapped", "n/a", "na"}:
        for metric_id in ("aoi_dwell_time_ms", "aoi_entry_count", "aoi_dwell_proportion"):
            results[metric_id] = _na("UNMAPPED_AOI_NOT_ANALYZED")
    elif not event_channel:
        for metric_id in ("aoi_dwell_time_ms", "aoi_entry_count", "aoi_dwell_proportion"):
            results[metric_id] = _missing("NO_EVENT_SOURCE")
    elif not pinned:
        for metric_id in ("aoi_dwell_time_ms", "aoi_entry_count", "aoi_dwell_proportion"):
            results[metric_id] = _missing("EFFECTIVE_FIXATION_AOI_UNAVAILABLE")
    else:
        mapped = [item for item in fixations_all if item.get("effective_aoi") not in (None, "UNMAPPED")]
        target = str(target_aoi)
        target_events = [item for item in fixations_all if item.get("effective_aoi") == target]
        missing_durations = [item for item in mapped if _number(item.get("duration_ms")) is None or float(item["duration_ms"]) < 0]
        dwell_by_aoi: dict[str, float] = defaultdict(float)
        for fixation in mapped:
            duration = _number(fixation.get("duration_ms"))
            if duration is not None and duration >= 0:
                dwell_by_aoi[str(fixation["effective_aoi"])] += duration
        denominator = sum(dwell_by_aoi.values())
        if any(item.get("effective_aoi") == target for item in missing_durations):
            results["aoi_dwell_time_ms"] = _missing("FIXATION_DURATION_UNAVAILABLE")
        else:
            results["aoi_dwell_time_ms"] = _result(dwell_by_aoi.get(target, 0.0), numerator=dwell_by_aoi.get(target, 0.0), sample_count=len(target_events))
        if not target_events:
            results["aoi_entry_count"] = _result(0, numerator=0, sample_count=0)
        elif any(item.get("start_us") is None for item in fixations_all):
            results["aoi_entry_count"] = _missing("FIXATION_TIMESTAMP_UNAVAILABLE")
        else:
            sec_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for fixation in fixations_all:
                sec = str(fixation.get("assigned_section") or "")
                sec_groups[sec].append(fixation)
            entries = 0
            for sec_fixations in sec_groups.values():
                ordered = sorted(sec_fixations, key=lambda item: (item["start_us"], item.get("end_us") if item.get("end_us") is not None else 2**63 - 1, item["event_id"]))
                previous = None
                for fixation in ordered:
                    current = fixation.get("effective_aoi")
                    if current in (None, "UNMAPPED"):
                        previous = None
                        continue
                    if current != previous and current == target:
                        entries += 1
                    previous = current
            results["aoi_entry_count"] = _result(entries, numerator=entries, sample_count=len(fixations_all))
        if denominator <= 0:
            results["aoi_dwell_proportion"] = _na("NO_MAPPED_FIXATION_DWELL")
        elif missing_durations:
            results["aoi_dwell_proportion"] = _missing("FIXATION_DURATION_UNAVAILABLE")
        else:
            results["aoi_dwell_proportion"] = _result(dwell_by_aoi.get(target, 0.0) / denominator, numerator=dwell_by_aoi.get(target, 0.0), denominator=denominator, sample_count=len(mapped))

    if not event_channel:
        results["first_fixation_latency_ms"] = _missing("NO_EVENT_SOURCE")
    else:
        sec_ids = [s for s in sorted(_section_ids(rows)) if s]
        if sec_ids:
            sec_latencies: list[float] = []
            sec_missing_onset = False
            for sec_id in sec_ids:
                sec_rows = [r for r in rows if str(r.get("section_id") or "") == sec_id]
                sec_onset_values: list[float] = []
                for field in ("stimulus_onset_us", "condition_onset_us", "condition_start_time_us"):
                    sec_onset_values = [
                        value
                        for row in sec_rows
                        if row.get(field) is not None
                        for value in (_number(row.get(field)),)
                        if value is not None
                    ]
                    if sec_onset_values:
                        break
                if not sec_onset_values and sec_id in spans:
                    sec_onset_values = [float(spans[sec_id][0])]
                if not sec_onset_values:
                    sec_missing_onset = True
                    break
                sec_onset = min(sec_onset_values)
                sec_fixations = [f for f in fixations_all if str(f.get("assigned_section") or "") == sec_id]
                candidates = [
                    (item["start_us"] - sec_onset) / 1000.0
                    for item in sec_fixations
                    if item.get("start_us") is not None
                    and item["start_us"] >= sec_onset
                    and (not include_aoi or target_aoi in (None, "") or item.get("effective_aoi") == target_aoi)
                ]
                if candidates:
                    sec_latencies.append(min(candidates))

            if sec_missing_onset:
                results["first_fixation_latency_ms"] = _missing("ONSET_REFERENCE_UNAVAILABLE")
            elif include_aoi and target_aoi not in (None, "") and not pinned:
                results["first_fixation_latency_ms"] = _missing("EFFECTIVE_FIXATION_AOI_UNAVAILABLE")
            elif not sec_latencies:
                results["first_fixation_latency_ms"] = _na("NO_POST_ONSET_FIXATION")
            else:
                mean_latency = sum(sec_latencies) / len(sec_latencies)
                results["first_fixation_latency_ms"] = _result(
                    mean_latency,
                    numerator=sum(sec_latencies),
                    denominator=len(sec_latencies),
                    sample_count=len(sec_latencies),
                )
        else:
            onset_values: list[float] = []
            for field in ("stimulus_onset_us", "condition_onset_us", "condition_start_time_us"):
                onset_values = [
                    value
                    for row in rows
                    if row.get(field) is not None
                    for value in (_number(row.get(field)),)
                    if value is not None
                ]
                if onset_values:
                    break
            if not onset_values:
                onset_values = [float(start) for start, _end in spans.values()]
            if not onset_values:
                results["first_fixation_latency_ms"] = _missing("ONSET_REFERENCE_UNAVAILABLE")
            elif include_aoi and target_aoi not in (None, "") and not pinned:
                results["first_fixation_latency_ms"] = _missing("EFFECTIVE_FIXATION_AOI_UNAVAILABLE")
            else:
                onset = min(onset_values)
                candidates = [
                    (item["start_us"] - onset) / 1000.0
                    for item in fixations_all
                    if item.get("start_us") is not None
                    and item["start_us"] >= onset
                    and (not include_aoi or target_aoi in (None, "") or item.get("effective_aoi") == target_aoi)
                ]
                results["first_fixation_latency_ms"] = _result(min(candidates), sample_count=len(candidates)) if candidates else _na("NO_POST_ONSET_FIXATION")

    if (
        event_channel
        and include_aoi
        and target_aoi not in (None, "")
        and not _pinned_aoi_available(rows)
    ):
        for metric_id in (
            "fixation_count",
            "fixation_duration_mean_ms",
            "fixation_duration_median_ms",
            "fixation_duration_sd_ms",
            "fixation_rate_hz",
        ):
            results[metric_id] = _missing("EFFECTIVE_FIXATION_AOI_UNAVAILABLE")

    # Scanpath uses every fixation, including UNMAPPED ones. If no explicit
    # event centroid exists, derive it only from valid samples inside the
    # fixation interval in the same scene-frame pixel coordinate space.
    points_by_sec: dict[str, list[tuple[int, str, float, float]]] = defaultdict(list)
    total_points = 0
    for fixation in fixations_all:
        sec = str(fixation.get("assigned_section") or "")
        x, y = _number(fixation.get("centroid_x_px")), _number(fixation.get("centroid_y_px"))
        if x is None or y is None:
            start, end = fixation.get("start_us"), fixation.get("end_us")
            inside = [
                sample
                for sample in sample_window.candidates(start, end)
                if sample.get("gaze_valid")
                and sample.get("x_px") is not None
                and sample.get("y_px") is not None
                and start is not None
                and end is not None
                and start <= sample["timestamp_us"] <= end
            ]
            if inside:
                x = sum(sample["x_px"] for sample in inside) / len(inside)
                y = sum(sample["y_px"] for sample in inside) / len(inside)
        if x is not None and y is not None:
            points_by_sec[sec].append((
                fixation.get("start_us") if fixation.get("start_us") is not None else 2**63 - 1,
                str(fixation.get("event_id") or ""),
                x,
                y,
            ))
            total_points += 1

    has_pixel_coordinates = any(sample.get("x_px") is not None and sample.get("y_px") is not None for sample in samples)
    if total_points == 0:
        results["scanpath_length_px"] = _na("NO_FIXATION_CENTROID") if not fixations_all else _missing("FIXATION_CENTROID_UNAVAILABLE")
    elif total_points == 1:
        results["scanpath_length_px"] = _result(0.0, numerator=0.0, sample_count=1)
    else:
        total_length = 0.0
        for pts in points_by_sec.values():
            pts.sort(key=lambda item: (item[0], item[1]))
            if len(pts) >= 2:
                total_length += sum(
                    math.hypot(pts[idx][2] - pts[idx - 1][2], pts[idx][3] - pts[idx - 1][3])
                    for idx in range(1, len(pts))
                )
        results["scanpath_length_px"] = _result(total_length, sample_count=total_points)

    gaze_points = [(sample["x_px"], sample["y_px"]) for sample in samples if sample["gaze_valid"] and sample.get("x_px") is not None and sample.get("y_px") is not None]
    if not has_pixel_coordinates:
        results["gaze_dispersion_px"] = _missing("SCENE_FRAME_GAZE_COORDINATES_UNAVAILABLE")
    elif len(gaze_points) < 2:
        results["gaze_dispersion_px"] = _missing("INSUFFICIENT_VALID_GAZE_SAMPLES")
    else:
        mean_x = sum(point[0] for point in gaze_points) / len(gaze_points)
        mean_y = sum(point[1] for point in gaze_points) / len(gaze_points)
        dispersion = math.sqrt(sum((x - mean_x) ** 2 + (y - mean_y) ** 2 for x, y in gaze_points) / len(gaze_points))
        results["gaze_dispersion_px"] = _result(dispersion, sample_count=len(gaze_points))

    # Angular amplitude is only computed from explicitly verified degrees,
    # 3D gaze rays, or scene pixels plus a pinned camera intrinsic matrix.
    amplitude_values: list[float] = []
    for saccade in (item for item in events.values() if item["event_type"] == "saccade"):
        amplitude = _number(saccade.get("amplitude_deg"))
        unit = str(saccade.get("amplitude_unit") or "").strip().casefold()
        if amplitude is not None and (
            saccade.get("amplitude_is_verified_degrees")
            or unit in {"deg", "degree", "degrees"}
        ):
            amplitude_values.append(amplitude)
            continue
        start_ray, end_ray = _event_ray(saccade.get("start_ray")), _event_ray(saccade.get("end_ray"))
        if start_ray is None or end_ray is None:
            inside = [
                sample
                for sample in sample_window.candidates(saccade.get("start_us"), saccade.get("end_us"))
                if sample.get("ray") is not None
                and sample.get("gaze_valid", True) is not False
                and saccade.get("start_us") is not None
                and saccade.get("end_us") is not None
                and saccade["start_us"] <= sample["timestamp_us"] <= saccade["end_us"]
            ]
            if len(inside) >= 2:
                start_ray, end_ray = inside[0]["ray"], inside[-1]["ray"]
        angle = _angle_degrees(start_ray, end_ray) if start_ray is not None and end_ray is not None else None
        if angle is None:
            x0, y0 = _number(saccade.get("start_x_px")), _number(saccade.get("start_y_px"))
            x1, y1 = _number(saccade.get("end_x_px")), _number(saccade.get("end_y_px"))
            matrix = saccade.get("camera_intrinsics")
            if None in (x0, y0, x1, y1) and saccade.get("start_us") is not None and saccade.get("end_us") is not None:
                inside = [
                    sample
                    for sample in sample_window.candidates(saccade.get("start_us"), saccade.get("end_us"))
                    if sample.get("x_px") is not None
                    and sample.get("y_px") is not None
                    and sample.get("gaze_valid", True) is not False
                    and saccade["start_us"] <= sample["timestamp_us"] <= saccade["end_us"]
                ]
                if len(inside) >= 2:
                    x0, y0 = inside[0]["x_px"], inside[0]["y_px"]
                    x1, y1 = inside[-1]["x_px"], inside[-1]["y_px"]
                    matrix = next((
                        row.get("camera_intrinsics")
                        or row.get("camera_intrinsic_matrix")
                        or row.get("event_camera_intrinsics")
                        or row.get("event_camera_intrinsic_matrix")
                        for row in rows
                        if row.get("camera_intrinsics")
                        or row.get("camera_intrinsic_matrix")
                        or row.get("event_camera_intrinsics")
                        or row.get("event_camera_intrinsic_matrix")
                    ), matrix)
            if None not in (x0, y0, x1, y1) and matrix is not None:
                angle = _angle_degrees(_inverse_intrinsic_ray(x0, y0, matrix) or (), _inverse_intrinsic_ray(x1, y1, matrix) or ())
        if angle is not None:
            amplitude_values.append(angle)
    saccades_all = [item for item in events.values() if item["event_type"] == "saccade"]
    if not event_channel:
        results["saccade_amplitude_mean_deg"] = _missing("NO_EVENT_SOURCE")
    elif not saccades_all:
        results["saccade_amplitude_mean_deg"] = _na("NO_SACCADE")
    elif amplitude_values:
        results["saccade_amplitude_mean_deg"] = _result(sum(amplitude_values) / len(amplitude_values), numerator=sum(amplitude_values), denominator=len(amplitude_values), sample_count=len(amplitude_values))
    else:
        results["saccade_amplitude_mean_deg"] = _missing("SACCADE_AMPLITUDE_INPUTS_UNAVAILABLE")

    sample_times = sorted({sample["timestamp_us"] for sample in samples})
    positive_dts = [later - earlier for earlier, later in zip(sample_times, sample_times[1:]) if later > earlier]
    median_dt_us = float(median(positive_dts)) if positive_dts else None
    sample_time_index = build_sample_time_index(samples)
    peaks = [peak for event in events.values() if event["event_type"] == "saccade" and (peak := _velocity_peak(event, samples, median_dt_us, sample_time_index=sample_time_index)) is not None]
    if not event_channel:
        results["saccade_peak_velocity_mean_deg_s"] = _missing("NO_EVENT_SOURCE")
    elif not saccades_all:
        results["saccade_peak_velocity_mean_deg_s"] = _na("NO_SACCADE")
    elif peaks:
        results["saccade_peak_velocity_mean_deg_s"] = _result(sum(peaks) / len(peaks), numerator=sum(peaks), denominator=len(peaks), sample_count=len(peaks))
    else:
        results["saccade_peak_velocity_mean_deg_s"] = _missing("GAZE_RAYS_OR_CONTIGUOUS_SACCADE_SAMPLES_UNAVAILABLE")

    pupil_fields_present = any(bool(row.get("pupil_channel_present")) or "left_pupil_size_mm" in row or "right_pupil_size_mm" in row or "pupil_left_mm" in row or "pupil_right_mm" in row for row in rows)
    eye_flags_present = any(sample["pupil_flags_present"] for sample in samples)
    valid_pupil_samples = _pupil_samples_outside_blinks(samples, events)
    combined_pupils: list[tuple[int, float, str]] = []
    validity_complete = True
    for sample in valid_pupil_samples:
        values = []
        eye_flags = []
        if sample.get("pupil_left_mm") is not None:
            if sample.get("pupil_left_valid") is None:
                validity_complete = False
            elif sample["pupil_left_valid"]:
                values.append(sample["pupil_left_mm"])
                eye_flags.append("L")
        if sample.get("pupil_right_mm") is not None:
            if sample.get("pupil_right_valid") is None:
                validity_complete = False
            elif sample["pupil_right_valid"]:
                values.append(sample["pupil_right_mm"])
                eye_flags.append("R")
        if values:
            combined_pupils.append((sample["timestamp_us"], sum(values) / len(values), "".join(eye_flags)))
    if not pupil_fields_present:
        for metric_id in ("pupil_mean_mm", "pupil_sd_mm", "pupil_change_rate_mean_mm_s"):
            results[metric_id] = _missing("NO_PUPIL_SOURCE")
    elif not eye_flags_present or not validity_complete:
        for metric_id in ("pupil_mean_mm", "pupil_sd_mm", "pupil_change_rate_mean_mm_s"):
            results[metric_id] = _missing("PUPIL_VALIDITY_UNAVAILABLE")
    elif not combined_pupils:
        for metric_id in ("pupil_mean_mm", "pupil_sd_mm", "pupil_change_rate_mean_mm_s"):
            results[metric_id] = _missing("NO_VALID_PUPIL_SAMPLE")
    else:
        pupil_values = [value for _time, value, _mode in combined_pupils]
        results["pupil_mean_mm"] = _result(sum(pupil_values) / len(pupil_values), sample_count=len(pupil_values))
        results["pupil_sd_mm"] = _na("INSUFFICIENT_PUPIL_SAMPLES") if len(pupil_values) < 2 else _result(math.sqrt(sum((value - sum(pupil_values) / len(pupil_values)) ** 2 for value in pupil_values) / (len(pupil_values) - 1)), sample_count=len(pupil_values))
        pupil_dts = [later[0] - earlier[0] for earlier, later in zip(combined_pupils, combined_pupils[1:]) if later[0] > earlier[0]]
        pupil_median_dt = float(median(pupil_dts)) if pupil_dts else None
        rates = [
            abs(later[1] - earlier[1]) / ((later[0] - earlier[0]) / 1_000_000.0)
            for earlier, later in zip(combined_pupils, combined_pupils[1:])
            if pupil_median_dt is not None
            and earlier[2] == later[2]
            and 0 < later[0] - earlier[0] <= 2.5 * pupil_median_dt
        ]
        results["pupil_change_rate_mean_mm_s"] = _result(sum(rates) / len(rates), sample_count=len(rates)) if rates else _missing("NO_CONTIGUOUS_PUPIL_PAIR")

    # Vendor-native event counts require a source-provided map, allowlist and
    # stable vendor-native IDs. Raw labels remain audit data otherwise.
    vendor_present = any(bool(row.get("vendor_event_channel_present")) for row in rows)
    type_map = next((row.get("vendor_event_type_map") for row in rows if isinstance(row.get("vendor_event_type_map"), Mapping)), None)
    allowlist = next((row.get("vendor_event_allowlist") for row in rows if row.get("vendor_event_allowlist") is not None), None)
    if not vendor_present:
        results["vendor_event_count"] = _missing("NO_VENDOR_EVENT_SOURCE")
    elif type_map is None or allowlist is None:
        results["vendor_event_count"] = _missing("VENDOR_EVENT_TYPE_MAPPING_UNCONFIGURED")
    else:
        normalized_map = {str(key).casefold(): str(value) for key, value in type_map.items()}
        allowed = {str(item) for item in allowlist}
        ids: set[str] = set()
        unknown: set[str] = set()

        def consume_vendor_event(raw_label: Any, raw_id: Any, context: tuple[str, str, str]) -> None:
            if raw_label in (None, ""):
                return
            normalized = normalized_map.get(str(raw_label).casefold())
            if normalized is None:
                unknown.add(str(raw_label))
                return
            if normalized in allowed and raw_id not in (None, ""):
                ids.add("|".join((*context, str(raw_id))))

        for event in events.values():
            native_id = event.get("vendor_native_id")
            if native_id in (None, "") and str(event.get("event_id") or "").startswith("evt_vendor_native:"):
                native_id = event.get("event_id")
            consume_vendor_event(
                event.get("vendor_raw_label"),
                native_id,
                tuple(event.get("vendor_context") or ("", "original_scene", "")),
            )
        for row in rows:
            raw_labels = _sequence(row.get("vendor_event_type_raw") or row.get("vendor_event_type"))
            raw_ids = _sequence(
                row.get("vendor_event_id")
                or row.get("vendor_native_event_id")
                or row.get("vendor_event_native_id")
            )
            context = (
                str(row.get("recording_id") or ""),
                str(row.get("analysis_source_id") or "original_scene"),
                str(row.get("event_run_id") or ""),
            )
            for index, raw_label in enumerate(raw_labels):
                raw_id = raw_ids[index] if index < len(raw_ids) else None
                if raw_id in (None, "") and str(row.get("event_id") or "").startswith("evt_vendor_native:"):
                    raw_id = row.get("event_id")
                consume_vendor_event(raw_label, raw_id, context)
        results["vendor_event_count"] = _result(len(ids), numerator=len(ids), sample_count=len(ids))
        results["vendor_event_unknown_labels"] = tuple(sorted(unknown))

    transition_edges: list[dict[str, Any]]
    if not aoi_applicable:
        transition_edges = [{
            "from_aoi": None,
            "to_aoi": None,
            "transition_count": None,
            "transition_probability": None,
            "transition_count_status": "NOT_APPLICABLE",
            "transition_probability_status": "NOT_APPLICABLE",
            "transition_count_reason": "AOI_DIMENSION_REQUIRED",
            "transition_probability_reason": "AOI_DIMENSION_REQUIRED",
            "outgoing_transition_count": 0,
        }]
    elif not event_channel:
        transition_edges = [{
            "from_aoi": None,
            "to_aoi": None,
            "transition_count": None,
            "transition_probability": None,
            "transition_count_status": "MISSING",
            "transition_probability_status": "MISSING",
            "transition_count_reason": "NO_EVENT_SOURCE",
            "transition_probability_reason": "NO_EVENT_SOURCE",
            "outgoing_transition_count": None,
        }]
    elif not pinned:
        transition_edges = [{
            "from_aoi": None,
            "to_aoi": None,
            "transition_count": None,
            "transition_probability": None,
            "transition_count_status": "MISSING",
            "transition_probability_status": "MISSING",
            "transition_count_reason": "EFFECTIVE_FIXATION_AOI_UNAVAILABLE",
            "transition_probability_reason": "EFFECTIVE_FIXATION_AOI_UNAVAILABLE",
            "outgoing_transition_count": None,
        }]
    else:
        transition_edges = _transition_edges(fixations_all)
    results["aoi_transition_count"] = _result(None, "NOT_APPLICABLE", "DIRECTED_EDGE_TABLE")
    results["aoi_transition_probability"] = _result(None, "NOT_APPLICABLE", "DIRECTED_EDGE_TABLE")

    return {
        "metrics": results,
        "transition_edges": transition_edges,
        "represented_duration_ms": represented_us / 1000.0,
        "event_count": len(events),
        "sample_count": len(samples),
    }
