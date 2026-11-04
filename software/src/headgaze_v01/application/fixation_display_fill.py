"""Display-only interpolation for holes inside mapped fixation spans.

The rows returned here are a rendering aid.  They must never be merged into
the transferred sample table used by AOI, Epoch, or statistical analysis.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any


def derive_fixation_display_points(
    real_rows: Iterable[Mapping[str, Any]],
    fixation_rows: Iterable[Mapping[str, Any]],
    event_rows: Iterable[Mapping[str, Any]],
    frame_sync_rows: Iterable[Mapping[str, Any]],
    action_pts_by_frame: Mapping[int, int],
    *,
    start_frame_index: int | None = None,
    frame_count: int | None = None,
    max_gap_frames: int = 2,
    max_hold_frames: int = 1,
) -> tuple[dict[str, Any], ...]:
    """Return synthetic display points for short, same-fixation frame holes.

    ``start_frame_index`` and ``frame_count`` describe an exclusive display
    window: ``[start_frame_index, start_frame_index + frame_count)``.  Callers
    should provide real rows padded beyond that window so a point in the first
    requested frame can use anchors just outside the window.

    Target frame spans are built from the selected ``frame_sync_map`` entries
    whose scene frames fall within the fixation's scene-frame bounds.  The
    actual target time comes only from ``action_pts_by_frame`` (microseconds),
    never from a nominal FPS or a gaze row's scene-clock timestamp.  A point is
    emitted only when that PTS lies in the matching fixation event's original
    half-open action-time interval.
    """

    if frame_count is not None and int(frame_count) < 0:
        raise ValueError("frame_count must be non-negative")
    if max_gap_frames < 0 or max_hold_frames < 0:
        raise ValueError("gap and hold limits must be non-negative")

    rows = tuple(dict(row) for row in real_rows if isinstance(row, Mapping))
    fixes = tuple(dict(row) for row in fixation_rows if isinstance(row, Mapping))
    events = tuple(dict(row) for row in event_rows if isinstance(row, Mapping))
    sync_rows = tuple(dict(row) for row in frame_sync_rows if isinstance(row, Mapping))
    if not rows or not fixes or not events or not sync_rows or not action_pts_by_frame:
        return ()

    window_start = int(start_frame_index) if start_frame_index is not None else None
    window_end = (
        window_start + int(frame_count)
        if window_start is not None and frame_count is not None
        else None
    )

    events_by_id: dict[str, dict[str, Any]] = {}
    for event in events:
        event_id = _text(event, "event_id")
        event_type = _text(event, "event_type").casefold()
        if not event_id or event_type not in {"fixation", "fix"}:
            continue
        onset = _int(event, "action_onset_us")
        offset = _int(event, "action_offset_us")
        if onset is None or offset is None or offset <= onset:
            continue
        events_by_id[event_id] = {"onset_us": onset, "offset_us": offset}

    sync_by_scene: dict[int, set[int]] = {}
    interval_relation_table = any("overlap_duration_us" in item for item in sync_rows)
    for item in sync_rows:
        scene_frame = _int(item, "scene_frame", "scene_frame_index")
        action_frame = _int(item, "action_frame", "action_frame_index")
        if scene_frame is None or action_frame is None:
            continue
        relation_status = _text(item, "mapping_status").upper()
        if interval_relation_table:
            overlap_duration = _int(item, "overlap_duration_us")
            if relation_status != "INTERVAL_OVERLAP" or overlap_duration is None or overlap_duration <= 0:
                continue
        elif relation_status and relation_status not in {"MAPPED", "INTERVAL_OVERLAP"}:
            continue
        if action_frame < 0:
            continue
        sync_by_scene.setdefault(scene_frame, set()).add(action_frame)

    rows_by_fixation: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if _as_bool(row.get("display_only")) or _as_bool(row.get("is_synthetic")):
            continue
        sample_event_type = _text(row, "event_type").casefold()
        if sample_event_type and sample_event_type not in {"fixation", "fix"}:
            continue
        if not _is_valid_point(row):
            continue
        fixation_id = _row_fixation_id(row)
        row_event_id = _text(row, "event_id")
        if row_event_id and row_event_id not in events_by_id:
            continue
        frame = _int(row, "action_frame_index", "action_frame")
        if fixation_id is None or frame is None:
            continue
        rows_by_fixation.setdefault(fixation_id, []).append(row)

    result: list[dict[str, Any]] = []
    seen_targets: set[tuple[str, int]] = set()
    for fixation in fixes:
        fixation_id = _text(fixation, "transfer_fixation_id", "fixation_id")
        event_id = _text(fixation, "event_id")
        event = events_by_id.get(event_id)
        if not fixation_id or event is None:
            continue
        scene_start = _int(fixation, "scene_frame_start")
        scene_end = _int(fixation, "scene_frame_end")
        action_start = _int(fixation, "action_frame_start")
        action_end = _int(fixation, "action_frame_end")
        if None in (scene_start, scene_end, action_start, action_end):
            continue
        mapped_action_frames = {
            action
            for scene in range(min(scene_start, scene_end), max(scene_start, scene_end) + 1)
            for action in sync_by_scene.get(scene, ())
        }
        if not mapped_action_frames:
            continue
        if interval_relation_table:
            # The primary map is intentionally one target per source frame.
            # Display-only interpolation follows all exact interval overlaps
            # without widening or duplicating the analytical sample table.
            target_start = min(mapped_action_frames)
            target_end = max(mapped_action_frames)
        else:
            target_start = max(min(action_start, action_end), min(mapped_action_frames))
            target_end = min(max(action_start, action_end), max(mapped_action_frames))
        if target_end < target_start:
            continue

        anchors = rows_by_fixation.get(fixation_id, ())
        anchor_by_frame: dict[int, list[dict[str, Any]]] = {}
        for row in anchors:
            row_event_id = _text(row, "event_id")
            if row_event_id and row_event_id != event_id:
                continue
            frame = _int(row, "action_frame_index", "action_frame")
            if frame is not None and target_start <= frame <= target_end:
                anchor_by_frame.setdefault(frame, []).append(row)
        if not anchor_by_frame:
            continue
        occupied = set(anchor_by_frame)

        for target_frame in range(target_start, target_end + 1):
            if target_frame in occupied:
                continue
            if window_start is not None and target_frame < window_start:
                continue
            if window_end is not None and target_frame >= window_end:
                continue
            key = (fixation_id, target_frame)
            if key in seen_targets:
                continue
            pts_us = _map_int(action_pts_by_frame, target_frame)
            if pts_us is None or not event["onset_us"] <= pts_us < event["offset_us"]:
                continue

            left_frame = max((frame for frame in anchor_by_frame if frame < target_frame), default=None)
            right_frame = min((frame for frame in anchor_by_frame if frame > target_frame), default=None)
            left = _preferred_anchor(anchor_by_frame.get(left_frame, ())) if left_frame is not None else None
            right = _preferred_anchor(anchor_by_frame.get(right_frame, ())) if right_frame is not None else None
            derived = None

            if left is not None and right is not None and right_frame - left_frame <= max_gap_frames + 1:
                left_pts = _map_int(action_pts_by_frame, left_frame)
                right_pts = _map_int(action_pts_by_frame, right_frame)
                if left_pts is not None and right_pts is not None and left_pts < pts_us < right_pts:
                    fraction = (pts_us - left_pts) / (right_pts - left_pts)
                    derived = (
                        _coord(left, "action_gaze_x", "action_gaze_x_px", "gaze_x", "gaze_x_px", "x_px")
                        + fraction
                        * (
                            _coord(right, "action_gaze_x", "action_gaze_x_px", "gaze_x", "gaze_x_px", "x_px")
                            - _coord(left, "action_gaze_x", "action_gaze_x_px", "gaze_x", "gaze_x_px", "x_px")
                        ),
                        _coord(left, "action_gaze_y", "action_gaze_y_px", "gaze_y", "gaze_y_px", "y_px")
                        + fraction
                        * (
                            _coord(right, "action_gaze_y", "action_gaze_y_px", "gaze_y", "gaze_y_px", "y_px")
                            - _coord(left, "action_gaze_y", "action_gaze_y_px", "gaze_y", "gaze_y_px", "y_px")
                        ),
                        "linear_interpolation_action_pts",
                        (left, right),
                    )

            if derived is None:
                candidates: list[tuple[int, dict[str, Any]]] = []
                if left is not None and left_frame is not None and target_frame - left_frame <= max_hold_frames:
                    candidates.append((left_frame, left))
                if right is not None and right_frame is not None and right_frame - target_frame <= max_hold_frames:
                    candidates.append((right_frame, right))
                if candidates:
                    _, anchor = min(candidates, key=lambda pair: abs(pair[0] - target_frame))
                    derived = (
                        _coord(anchor, "action_gaze_x", "action_gaze_x_px", "gaze_x", "gaze_x_px", "x_px"),
                        _coord(anchor, "action_gaze_y", "action_gaze_y_px", "gaze_y", "gaze_y_px", "y_px"),
                        "bounded_hold_action_pts",
                        (anchor,),
                    )
            if derived is None:
                continue

            x, y, method, source_rows = derived
            source_sample_ids = tuple(
                sample_id
                for sample_id in (_int(source, "sample_id") for source in source_rows)
                if sample_id is not None
            )
            source_gaze_valid = all(
                _as_bool(
                    source.get(
                        "source_gaze_valid",
                        source.get("gaze_valid", source.get("valid", True)),
                    )
                )
                for source in source_rows
            )
            source_mapping_valid = [
                _as_bool(source.get("mapping_valid"))
                for source in source_rows
                if source.get("mapping_valid") not in (None, "")
            ]
            mapping_valid = (
                all(source_mapping_valid) if source_mapping_valid else None
            )
            legacy_valid = all(
                _as_bool(source.get("valid", source.get("gaze_valid", True)))
                for source in source_rows
            )
            source_evidence = [
                _as_bool(source.get("evidence_backed"))
                for source in source_rows
                if source.get("evidence_backed") not in (None, "")
            ]
            evidence_backed = bool(source_evidence) and all(source_evidence)
            manual_review_required = any(
                _as_bool(source.get("manual_review_required"))
                for source in source_rows
            ) or mapping_valid is False or not evidence_backed
            source_reasons = tuple(
                dict.fromkeys(
                    _text(source, "mapping_reason", "reason")
                    for source in source_rows
                    if _text(source, "mapping_reason", "reason")
                )
            )
            mapping_reason = "display_only_interpolation"
            if source_reasons:
                mapping_reason += ": " + "; ".join(source_reasons)
            result.append(
                {
                    "sample_id": None,
                    "action_frame_index": target_frame,
                    "action_frame": target_frame,
                    "timestamp_us": pts_us,
                    "action_time_us": pts_us,
                    "action_time_sec": pts_us / 1_000_000.0,
                    "action_gaze_x": x,
                    "action_gaze_y": y,
                    "action_gaze_x_px": x,
                    "action_gaze_y_px": y,
                    "gaze_valid": source_gaze_valid,
                    "source_gaze_valid": source_gaze_valid,
                    "valid": (
                        bool(mapping_valid)
                        if mapping_valid is not None
                        else legacy_valid
                    ),
                    "candidate_available": True,
                    "mapping_valid": mapping_valid,
                    "manual_review_required": manual_review_required,
                    "evidence_backed": evidence_backed,
                    "mapping_reason": mapping_reason,
                    "confidence_level": "DISPLAY_ONLY",
                    "coordinate_space": "action_px",
                    "event_id": event_id,
                    "transfer_fixation_id": fixation_id,
                    "is_synthetic": True,
                    "display_only": True,
                    "exclude_from_statistics": True,
                    "source_sample_ids": source_sample_ids,
                    "display_method": method,
                    "source_action_pts_us": tuple(
                        _map_int(action_pts_by_frame, frame)
                        for frame in (
                            _int(source, "action_frame_index", "action_frame")
                            for source in source_rows
                        )
                    ),
                    "event_action_onset_us": event["onset_us"],
                    "event_action_offset_us": event["offset_us"],
                }
            )
            seen_targets.add(key)

    return tuple(sorted(result, key=lambda row: (row["action_frame_index"], row["transfer_fixation_id"])))


def _text(row: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _int(row: Mapping[str, Any], *keys: str) -> int | None:
    for key in keys:
        value = row.get(key)
        if value in (None, ""):
            continue
        try:
            number = float(value)
            if math.isfinite(number):
                return int(number)
        except (TypeError, ValueError):
            continue
    return None


def _map_int(values: Mapping[int, int], key: int) -> int | None:
    value = values.get(int(key))
    if value is None:
        value = values.get(str(int(key)))  # type: ignore[arg-type]
    try:
        number = float(value)
        return int(number) if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _row_fixation_id(row: Mapping[str, Any]) -> str | None:
    for name in ("transfer_fixation_id", "fixation_id"):
        value = row.get(name)
        if value not in (None, ""):
            return str(value).strip()
    event_id = row.get("event_id")
    return str(event_id).strip() if event_id not in (None, "") else None


def _coord(row: Mapping[str, Any], *keys: str) -> float:
    for key in keys:
        try:
            value = float(row.get(key))
            if math.isfinite(value):
                return value
        except (TypeError, ValueError):
            continue
    raise ValueError(f"No finite coordinate found in {keys!r}")


def _is_valid_point(row: Mapping[str, Any]) -> bool:
    if "candidate_available" in row:
        if not _as_bool(row.get("candidate_available")):
            return False
    else:
        valid = row.get(
            "source_gaze_valid", row.get("gaze_valid", row.get("valid", True))
        )
        if not _as_bool(valid):
            return False
    try:
        _coord(row, "action_gaze_x", "action_gaze_x_px", "gaze_x", "gaze_x_px", "x_px")
        _coord(row, "action_gaze_y", "action_gaze_y_px", "gaze_y", "gaze_y_px", "y_px")
    except ValueError:
        return False
    return True


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() not in {"", "0", "false", "no", "n", "f"}
    return bool(value)


def _preferred_anchor(rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    candidates = tuple(rows)
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda row: (
            0 if _int(row, "sample_id") is not None else 1,
            _int(row, "sample_id") if _int(row, "sample_id") is not None else 0,
        ),
    )
