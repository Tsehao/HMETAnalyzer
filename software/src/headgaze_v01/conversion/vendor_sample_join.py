from __future__ import annotations

import csv
import dataclasses
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class VendorGazeSample:
    """Typed values copied from one rawGazeDataOnScene.csv sample row."""

    vendor_timestamp_ms: Optional[int] = None
    vendor_gaze_valid: Optional[bool] = None
    vendor_gaze_x_px: Optional[float] = None
    vendor_gaze_y_px: Optional[float] = None
    vendor_event_type: Optional[str] = None
    vendor_event_number_raw: Optional[int] = None
    vendor_onset_timestamp_ms: Optional[int] = None
    vendor_offset_timestamp_ms: Optional[int] = None
    vendor_duration_raw: Optional[float] = None
    vendor_onset_position_x_px: Optional[float] = None
    vendor_onset_position_y_px: Optional[float] = None
    vendor_offset_position_x_px: Optional[float] = None
    vendor_offset_position_y_px: Optional[float] = None
    vendor_amplitude_raw: Optional[float] = None
    vendor_velocity_raw: Optional[float] = None
    vendor_flow_velocity_x_raw: Optional[float] = None
    vendor_flow_velocity_y_raw: Optional[float] = None


def _get_value(row: dict[str, str], *names: str) -> Optional[str]:
    for name in names:
        value = row.get(name)
        if value is not None and value.strip() != "":
            return value.strip()
    return None


def _parse_bool(value: Optional[str]) -> Optional[bool]:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes"}:
        return True
    if normalized in {"0", "false", "no"}:
        return False
    return None


def _parse_int(value: Optional[str]) -> Optional[int]:
    if value is None or value.strip().lower() in {"nan", "null"}:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _parse_float(value: Optional[str]) -> Optional[float]:
    if value is None or value.strip().lower() in {"nan", "null"}:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _enrich_vendor_blinks(
    lookup: dict[tuple[int, int], VendorGazeSample],
    ordered_keys: list[tuple[int, int]],
    gaze_csv_path: Path,
) -> None:
    """Enrich vendor Unknown samples into Blink events using gaze blink counters.

    Sol Glasses hardware provides cumulative monotonic blink counters in
    gaze_data.csv (left_blink_count, right_blink_count) while marking the
    scene event as 'Unknown'. By detecting counter increments coinciding with
    Unknown/lost-tracking intervals, this function standardizes them into
    canonical 'Blink' events with consecutive instance numbers and accurate
    onset/offset bounds.
    """
    if not gaze_csv_path.exists() or not ordered_keys:
        return

    gaze_blinks: dict[tuple[int, int], tuple[Optional[int], Optional[int]]] = {}
    gaze_occ_counts: dict[int, int] = {}
    try:
        with open(gaze_csv_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts_str = row.get("timestamp") or row.get("Timestamp")
                if not ts_str:
                    continue
                try:
                    ts = int(ts_str)
                except ValueError:
                    continue
                occ = gaze_occ_counts.get(ts, 0)
                gaze_occ_counts[ts] = occ + 1
                l_cnt = _parse_int(row.get("left_blink_count"))
                r_cnt = _parse_int(row.get("right_blink_count"))
                gaze_blinks[(ts, occ)] = (l_cnt, r_cnt)
    except Exception as e:
        _log.warning(
            "vendor_sample_join: could not read gaze blink counts from '%s': %s",
            gaze_csv_path,
            e,
        )
        return

    n = len(ordered_keys)
    if n == 0:
        return

    left_blinks: list[int] = [0] * n
    right_blinks: list[int] = [0] * n
    vendor_events: list[str] = [""] * n
    vendor_times: list[int] = [0] * n

    last_l = 0
    last_r = 0
    for i, key in enumerate(ordered_keys):
        sample = lookup.get(key)
        v_type = (sample.vendor_event_type or "").strip() if sample else ""
        v_time = (
            sample.vendor_timestamp_ms
            if sample and sample.vendor_timestamp_ms is not None
            else key[0]
        )
        vendor_events[i] = v_type
        vendor_times[i] = v_time

        l_cnt, r_cnt = gaze_blinks.get(key, (None, None))
        if l_cnt is not None:
            last_l = l_cnt
        if r_cnt is not None:
            last_r = r_cnt
        left_blinks[i] = last_l
        right_blinks[i] = last_r

    spans: list[tuple[int, int]] = []
    in_span = False
    s_start = 0
    for i in range(n):
        if vendor_events[i].casefold() in ("unknown", ""):
            if not in_span:
                in_span = True
                s_start = i
        else:
            if in_span:
                in_span = False
                spans.append((s_start, i - 1))
    if in_span:
        spans.append((s_start, n - 1))

    margin = 15  # ~150 ms window at 100Hz
    blink_index = 0
    for s_start, s_end in spans:
        dur = vendor_times[s_end] - vendor_times[s_start]
        if dur < 20 and (s_end - s_start + 1) < 2:
            continue
        c_start = max(0, s_start - margin)
        c_end = min(n - 1, s_end + margin)
        l_diff = left_blinks[c_end] - left_blinks[c_start]
        r_diff = right_blinks[c_end] - right_blinks[c_start]
        if l_diff > 0 or r_diff > 0:
            blink_index += 1
            for k in range(s_start, s_end + 1):
                key = ordered_keys[k]
                orig = lookup.get(key)
                if orig is not None:
                    lookup[key] = dataclasses.replace(
                        orig,
                        vendor_event_type="Blink",
                        vendor_event_number_raw=blink_index,
                        vendor_onset_timestamp_ms=vendor_times[s_start],
                        vendor_offset_timestamp_ms=vendor_times[s_end],
                        vendor_duration_raw=float(dur),
                    )


def build_vendor_gaze_lookup(
    raw_vendor_csv_path: Optional[Path],
    gaze_csv_path: Optional[Path] = None,
) -> dict[tuple[int, int], VendorGazeSample]:
    """
    Builds lookup table from rawGazeDataOnScene.csv indexed by (timestamp, occurrence).
    When gaze_csv_path is provided, enriches vendor Unknown spans into Blink events
    correlated with gaze blink counter increments.
    Returns mapping: (source_timestamp_ms, occurrence) -> VendorGazeSample.
    """
    lookup: dict[tuple[int, int], VendorGazeSample] = {}
    if not raw_vendor_csv_path or not raw_vendor_csv_path.exists():
        return lookup

    occurrence_counts: dict[int, int] = {}
    ordered_keys: list[tuple[int, int]] = []
    try:
        with open(raw_vendor_csv_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts_str = row.get("Timestamp") or row.get("timestamp")
                if not ts_str:
                    continue
                try:
                    ts = int(ts_str)
                except ValueError:
                    _log.warning(
                        "vendor_sample_join: non-integer Timestamp '%s' in %s — row skipped",
                        ts_str,
                        raw_vendor_csv_path,
                    )
                    continue

                occ = occurrence_counts.get(ts, 0)
                occurrence_counts[ts] = occ + 1
                key = (ts, occ)
                ordered_keys.append(key)

                lookup[key] = VendorGazeSample(
                    vendor_timestamp_ms=ts,
                    vendor_gaze_valid=_parse_bool(
                        _get_value(row, "Gaze Valid", "gaze_valid")
                    ),
                    vendor_gaze_x_px=_parse_float(
                        _get_value(
                            row,
                            "Gaze Position X",
                            "gaze_position_x",
                            "gaze_pos_x",
                        )
                    ),
                    vendor_gaze_y_px=_parse_float(
                        _get_value(
                            row,
                            "Gaze Position Y",
                            "gaze_position_y",
                            "gaze_pos_y",
                        )
                    ),
                    vendor_event_type=_get_value(row, "Event Name", "event_name"),
                    vendor_event_number_raw=_parse_int(
                        _get_value(row, "Count", "count")
                    ),
                    vendor_onset_timestamp_ms=_parse_int(
                        _get_value(row, "Onset Timestamp", "onset_timestamp")
                    ),
                    vendor_offset_timestamp_ms=_parse_int(
                        _get_value(row, "Offset Timestamp", "offset_timestamp")
                    ),
                    vendor_duration_raw=_parse_float(
                        _get_value(row, "Duration", "duration")
                    ),
                    vendor_onset_position_x_px=_parse_float(
                        _get_value(
                            row,
                            "Onset Position X",
                            "onset_position_x",
                        )
                    ),
                    vendor_onset_position_y_px=_parse_float(
                        _get_value(
                            row,
                            "Onset Position Y",
                            "onset_position_y",
                        )
                    ),
                    vendor_offset_position_x_px=_parse_float(
                        _get_value(
                            row,
                            "Offset Position X",
                            "offset_position_x",
                        )
                    ),
                    vendor_offset_position_y_px=_parse_float(
                        _get_value(
                            row,
                            "Offset Position Y",
                            "offset_position_y",
                        )
                    ),
                    vendor_amplitude_raw=_parse_float(
                        _get_value(row, "Amplitude", "amplitude")
                    ),
                    vendor_velocity_raw=_parse_float(
                        _get_value(row, "Velocity", "velocity")
                    ),
                    vendor_flow_velocity_x_raw=_parse_float(
                        _get_value(row, "Flow Vel X", "flow_vel_x")
                    ),
                    vendor_flow_velocity_y_raw=_parse_float(
                        _get_value(row, "Flow Vel Y", "flow_vel_y")
                    ),
                )
    except OSError as e:
        _log.warning(
            "vendor_sample_join: could not read '%s': %s — vendor event join will be empty",
            raw_vendor_csv_path,
            e,
        )
    except Exception as e:
        _log.warning(
            "vendor_sample_join: unexpected error reading '%s': %s — vendor event join will be empty",
            raw_vendor_csv_path,
            e,
        )

    if gaze_csv_path is not None and gaze_csv_path.exists():
        _enrich_vendor_blinks(lookup, ordered_keys, gaze_csv_path)

    return lookup
