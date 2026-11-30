"""Pure temporal-alignment helpers for the Sync page."""

from __future__ import annotations

from math import isfinite
from typing import Any
from PySide6.QtCore import QCoreApplication


def finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def finite_positive(value: Any) -> float | None:
    number = finite(value)
    return number if number is not None and number > 0.0 else None


def _mapped_action_frame(entry: Any) -> int | None:
    try:
        if hasattr(entry, "action_frame"):
            return int(entry.action_frame)
        return int(entry[0])
    except (IndexError, TypeError, ValueError, OverflowError):
        return None


def _nearest_map_entry(frame_map: Any, scene_frame: int) -> Any:
    try:
        keys = [int(key) for key in frame_map.keys()]
    except (TypeError, ValueError):
        return None
    if not keys:
        return None
    return frame_map[min(keys, key=lambda key: (abs(key - scene_frame), key))]


def aligned_external_frame(
    alignment: Any,
    scene_frame: int,
    scene: Any = None,
    action: Any = None,
) -> int | None:
    """Map a scene frame through the frame table, affine fit or signed shift."""
    if alignment is None or action is None:
        return None
    status = str(getattr(alignment, "status", "")).strip().casefold()
    if status in {"failed", "cancelled"}:
        return None

    frame_map = getattr(alignment, "frame_sync_map", None)
    if getattr(alignment, "frame_sync_map_declared", False):
        if getattr(alignment, "frame_sync_map_error", None) or frame_map is None:
            return None
        entry = frame_map.get(int(scene_frame))
        if entry is None:
            entry = _nearest_map_entry(frame_map, int(scene_frame))
        return None if entry is None else _mapped_action_frame(entry)
    if frame_map:
        entry = frame_map.get(int(scene_frame))
        if entry is not None:
            mapped = _mapped_action_frame(entry)
            if mapped is not None:
                return mapped

    scene_fps = finite_positive(getattr(alignment, "scene_fps", None)) or finite_positive(
        getattr(scene, "fps", None)
    )
    action_fps = finite_positive(getattr(alignment, "action_fps", None)) or finite_positive(
        getattr(action, "fps", None)
    )
    slope = finite_positive(getattr(alignment, "action_time_per_scene_time", None))
    intercept = finite(getattr(alignment, "action_time_at_scene_zero_sec", None))
    if scene_fps and action_fps and slope is not None and intercept is not None:
        action_time = slope * (float(scene_frame) / scene_fps) + intercept
        if isfinite(action_time):
            return int(round(action_time * action_fps))

    ratio = (action_fps / scene_fps) if scene_fps and action_fps else 1.0
    shift = finite(getattr(alignment, "action_frame_at_scene_zero", None))
    if shift is not None:
        return int(round(float(scene_frame) * ratio + shift))
    inverse = finite(getattr(alignment, "scene_frame_at_action_zero", None))
    if inverse is not None:
        return int(round((float(scene_frame) - inverse) * ratio))
    return None


def frame_map_problem(alignment: Any, scene: Any = None, action: Any = None) -> str:
    """Explain why a declared frame table cannot be used with the loaded videos."""
    if alignment is None or not getattr(alignment, "frame_sync_map_declared", False):
        return ""
    error = getattr(alignment, "frame_sync_map_error", None)
    if error:
        return str(error)
    if getattr(alignment, "frame_sync_map", None) is None:
        return QCoreApplication.translate("SyncAlignmentModel", "The declared frame correspondence table is unavailable.")
    for label, media, fps_name, count_name in (
        ("scene", scene, "scene_fps", "scene_frame_count"),
        ("external", action, "action_fps", "action_frame_count"),
    ):
        if media is None:
            continue
        expected_fps = float(getattr(alignment, fps_name, 0.0) or 0.0)
        actual_fps = float(getattr(media, "fps", 0.0) or 0.0)
        if expected_fps > 0 and actual_fps > 0 and abs(expected_fps - actual_fps) > max(0.5, expected_fps * 0.02):
            return QCoreApplication.translate("SyncAlignmentModel", "The {label} video FPS no longer matches this alignment. Run alignment again.").format(label=label)
        fps = actual_fps or expected_fps or 30.0
        expected_count = int(getattr(alignment, count_name, 0) or 0)
        actual_count = int(getattr(media, "total_frames", 0) or 0)
        if expected_count > 0 and actual_count > 0 and abs(actual_count - expected_count) > max(15, round(fps * 0.5)):
            return QCoreApplication.translate("SyncAlignmentModel", "The {label} video frame count no longer matches this alignment. Run alignment again.").format(label=label)
    return ""


def external_interval_on_scene(
    alignment: Any,
    scene_duration_s: float,
    action_duration_s: float,
) -> tuple[float, float] | None:
    """Project the external video onto the scene timeline using the affine fit."""
    slope = finite_positive(getattr(alignment, "action_time_per_scene_time", None))
    intercept = finite(getattr(alignment, "action_time_at_scene_zero_sec", None))
    if slope is None or intercept is None or scene_duration_s <= 0 or action_duration_s <= 0:
        return None
    start = max(0.0, (0.0 - intercept) / slope)
    end = min(scene_duration_s, (action_duration_s - intercept) / slope)
    return (start, end) if end > start else None


def matched_interval_on_scene(alignment: Any, scene_fps: float) -> tuple[float, float] | None:
    """Return the scene span covered by the frame table, when one is present."""
    frame_map = getattr(alignment, "frame_sync_map", None)
    if not frame_map or scene_fps <= 0:
        return None
    try:
        keys = [int(key) for key in frame_map.keys()]
    except (TypeError, ValueError):
        return None
    if not keys:
        return None
    keys.sort()
    # A held final action frame is not matched video, so the span ends where
    # the external frame last advances.
    last_key = keys[0]
    last_action = _mapped_action_frame(frame_map[last_key])
    for key in keys[1:]:
        action = _mapped_action_frame(frame_map[key])
        if action is not None and (last_action is None or action > last_action):
            last_key, last_action = key, action
    start, end = keys[0] / scene_fps, last_key / scene_fps
    return (start, end) if end > start else None


_FROZEN_MIN_SEC = 1.0
REVIEW_KINDS = frozenset({"estimated", "frozen"})


def _mapped_span(alignment: Any, scene_duration_s: float) -> tuple[float, float] | None:
    """Scene span where the frame table reaches real external frames, not held ends."""
    frame_map = getattr(alignment, "frame_sync_map", None)
    scene_fps = finite_positive(getattr(alignment, "scene_fps", None))
    if not frame_map or scene_fps is None:
        return None
    try:
        keys = sorted(int(key) for key in frame_map.keys())
    except (TypeError, ValueError):
        return None
    actions = [_mapped_action_frame(frame_map[key]) for key in keys]
    known = [(key, action) for key, action in zip(keys, actions) if action is not None]
    if not known:
        return None
    first_action, last_action = known[0][1], known[-1][1]
    start_key = max(key for key, action in known if action == first_action)
    end_key = min(key for key, action in known if action == last_action)
    start = 0.0 if start_key == keys[0] else start_key / scene_fps
    end = scene_duration_s if end_key == keys[-1] else min(scene_duration_s, end_key / scene_fps)
    return (start, end) if end > start else None


def sync_trust_segments(
    alignment: Any,
    scene_duration_s: float,
    action_duration_s: float,
) -> list[dict[str, Any]]:
    """Split the scene into verified, estimated, frozen and outside-external spans."""
    if alignment is None or scene_duration_s <= 0:
        return []
    expected = external_interval_on_scene(alignment, scene_duration_s, action_duration_s)
    covered = _mapped_span(alignment, scene_duration_s) or expected
    first, last = covered if covered is not None else (0.0, scene_duration_s)
    segments: list[dict[str, Any]] = []

    def add(start: float, end: float, kind: str) -> None:
        if end <= start:
            return
        if segments and segments[-1]["kind"] == kind and start <= segments[-1]["end"]:
            segments[-1]["end"] = max(segments[-1]["end"], end)
        else:
            segments.append({"start": start, "end": end, "kind": kind})

    def add_edge(start: float, end: float) -> None:
        # The table holds one external frame here. If the video has footage for
        # this time, the table is frozen rather than the recording being short.
        low, high = (max(start, expected[0]), min(end, expected[1])) if expected else (end, end)
        if high - low <= _FROZEN_MIN_SEC:
            add(start, end, "outside")
            return
        add(start, low, "outside")
        add(low, high, "frozen")
        add(high, end, "outside")

    add_edge(0.0, first)
    cursor = first
    for raw_start, raw_end in sorted(getattr(alignment, "frame_sync_supported_intervals", ()) or ()):
        start, end = max(first, float(raw_start)), min(last, float(raw_end))
        if end <= cursor:
            continue
        add(cursor, start, "estimated")
        add(max(cursor, start), end, "verified")
        cursor = end
    add(cursor, last, "estimated")
    add_edge(last, scene_duration_s)
    return segments


def next_trust_review_time(
    segments: list[dict[str, Any]],
    current_s: float,
    step_s: float = 60.0,
) -> float | None:
    """Next spot to inspect, stepping through long spans and wrapping."""
    points: list[float] = []
    for segment in segments:
        if segment["kind"] not in REVIEW_KINDS:
            continue
        point = float(segment["start"])
        while point < float(segment["end"]):
            points.append(point)
            point += step_s
    if not points:
        return None
    return next((point for point in points if point > current_s + 0.5), points[0])
