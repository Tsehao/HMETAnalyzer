"""Cell summary construction and table/digest persistence helpers.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Iterable
import json
import hashlib
import math
from pathlib import Path
from typing import Any
import pyarrow as pa
import pyarrow.parquet as pq


class CellSummariesMixin:
    @staticmethod
    def _cell_summaries(
        rows: list[dict[str, Any]],
        *,
        include_recording: bool = True,
        include_session: bool = False,
        include_aoi: bool = True,
    ) -> list[dict[str, Any]]:
        """Aggregate normalized observations into analysis-unit cells.

        Legacy callers keep the historical recording-level grouping.  Page9
        passes ``include_recording=False`` for its default subject-level
        unit, which combines repeated recordings for the same participant,
        Epoch label, requested AOI and factor levels before metric compilation.
        Overall-condition requests explicitly disable the AOI key so a source
        row's frame-level mapping cannot split or remove a global measure.
        """
        grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        factor_names = sorted({key for row in rows for key in row if key.startswith("factor_")})
        for row in rows:
            key_parts: list[Any] = [str(row.get("participant_id", ""))]
            if include_session:
                # There is no separate session artifact in older projects;
                # use the source session_id when present and recording_id as
                # a deterministic fallback rather than inventing a factor.
                key_parts.append(
                    str(row.get("session_id") or row.get("recording_id") or "")
                )
            if include_recording:
                key_parts.append(str(row.get("recording_id", "")))
            key_parts.extend((
                str(row.get("epoch_label_id") or "UNMAPPED"),
                str(row.get("aoi_id") or "UNMAPPED") if include_aoi else "",
            ))
            key_parts.extend(row.get(name) for name in factor_names)
            key = tuple(key_parts)
            grouped.setdefault(key, []).append(row)
        summaries: list[dict[str, Any]] = []
        for key, items in grouped.items():
            key_index = 0
            participant_id = key[key_index]
            key_index += 1
            if include_session:
                session_id = key[key_index]
                key_index += 1
            else:
                session_id = None
            if include_recording:
                recording_id = key[key_index]
                key_index += 1
            else:
                recording_id = None
            epoch_id, aoi_id = key[key_index:key_index + 2]
            key_index += 2
            factor_values = key[key_index:]
            valid_count = sum(bool(item.get("gaze_valid", True)) for item in items)
            event_records: dict[str, dict[str, Any]] = {}
            for item in items:
                event_ids = item.get("event_ids") or ((item.get("event_id"),) if item.get("event_id") is not None else ())
                event_types = item.get("event_types") or ((item.get("event_type"),) if item.get("event_type") is not None else ())
                durations = item.get("event_durations_ms") or ((item.get("event_duration_ms"),) if item.get("event_duration_ms") is not None else ())
                for idx, event_id in enumerate(event_ids):
                    if event_id is None:
                        continue
                    event_records.setdefault(str(event_id), {
                        "event_type": str(event_types[idx]) if idx < len(event_types) else "other",
                        "duration_ms": float(durations[idx]) if idx < len(durations) and durations[idx] is not None else None,
                    })
            fixation_events = [record for record in event_records.values() if record["event_type"].lower() == "fixation"]
            fixation_durations = [record["duration_ms"] for record in fixation_events if record["duration_ms"] is not None]
            saccade_events = [record for record in event_records.values() if record["event_type"].lower() == "saccade"]
            saccade_durations = [record["duration_ms"] for record in saccade_events if record["duration_ms"] is not None]
            blink_events = [record for record in event_records.values() if record["event_type"].lower() == "blink"]
            pupil_values = [
                float(value)
                for item in items
                for value in (item.get("left_pupil_size_mm"), item.get("right_pupil_size_mm"))
                if isinstance(value, (int, float)) and math.isfinite(float(value))
            ]
            dwell_us = sum(
                float(item.get("frame_duration_us") or item.get("sample_interval_us") or 0.0)
                * float(item.get("aoi_assignment_weight", 1.0) or 1.0)
                for item in items
                if item.get("aoi_id")
            )
            transition_count = sum(
                1 for previous, current in zip(items, items[1:])
                if previous.get("aoi_id") and current.get("aoi_id") and previous.get("aoi_id") != current.get("aoi_id")
            )
            represented_seconds = sum(float(item.get("frame_duration_us") or item.get("sample_interval_us") or 0.0) for item in items) / 1_000_000.0
            fixation_duration_sd = (
                math.sqrt(sum((value - (sum(fixation_durations) / len(fixation_durations))) ** 2 for value in fixation_durations) / max(1, len(fixation_durations) - 1))
                if fixation_durations else None
            )
            aoi_sequence = [str(item.get("aoi_id")) for item in items if item.get("aoi_id")]
            aoi_entry_count = sum(1 for previous, current in zip(aoi_sequence, aoi_sequence[1:]) if previous != current)
            row: dict[str, Any] = {
                "participant_id": participant_id,
                "session_id": session_id,
                "recording_id": recording_id,
                "epoch_label_id": epoch_id,
                "aoi_id": aoi_id if include_aoi else None,
                "aoi_assignment_status": next(
                    (item.get("aoi_assignment_status") for item in items if item.get("aoi_assignment_status")),
                    "UNMAPPED" if include_aoi and str(aoi_id).upper() == "UNMAPPED" else None,
                ),
                "aoi_missing_reason": next(
                    (str(item.get("aoi_missing_reason")) for item in items if item.get("aoi_missing_reason")),
                    None,
                ),
                "cell_id": f"{epoch_id}|{aoi_id if include_aoi else ''}",
                "n_frames": len(items),
                "n_events": len(event_records) if event_records else sum(1 for item in items if item.get("event_type")),
                "n_fixations": len(fixation_events),
                "n_saccades": sum(record["event_type"].lower() == "saccade" for record in event_records.values()),
                "n_blinks": sum(record["event_type"].lower() == "blink" for record in event_records.values()),
                "n_valid_samples": valid_count,
                "valid_sample_count": valid_count,
                "coverage_ratio": valid_count / len(items) if items else 0.0,
                "valid_gaze_duration_ms": sum(float(item.get("frame_duration_us") or item.get("sample_interval_us") or 0.0) for item in items if bool(item.get("gaze_valid", True))) / 1000.0,
                "fixation_count": len(fixation_events),
                "fixation_duration_mean_ms": sum(fixation_durations) / len(fixation_durations) if fixation_durations else None,
                "fixation_duration_median_ms": (
                    sorted(fixation_durations)[len(fixation_durations) // 2]
                    if fixation_durations and len(fixation_durations) % 2
                    else ((sorted(fixation_durations)[len(fixation_durations) // 2 - 1] + sorted(fixation_durations)[len(fixation_durations) // 2]) / 2 if fixation_durations else None)
                ),
                "fixation_duration_sd_ms": fixation_duration_sd,
                "fixation_rate_hz": len(fixation_events) / represented_seconds if represented_seconds > 0 else None,
                "saccade_duration_mean_ms": sum(saccade_durations) / len(saccade_durations) if saccade_durations else None,
                "blink_rate_hz": len(blink_events) / represented_seconds if represented_seconds > 0 else None,
                "aoi_dwell_time_ms": dwell_us / 1000.0,
                "aoi_entry_count": aoi_entry_count,
                "aoi_transition_count": transition_count,
                "aoi_transition_probability": transition_count / max(1, len(items) - 1),
                "pupil_mean_mm": sum(pupil_values) / len(pupil_values) if pupil_values else None,
                "pupil_sd_mm": (
                    math.sqrt(sum((value - (sum(pupil_values) / len(pupil_values))) ** 2 for value in pupil_values) / max(1, len(pupil_values) - 1))
                    if pupil_values else None
                ),
                "event_rate_hz": len(event_records) / represented_seconds if event_records and represented_seconds > 0 else None,
                "excluded_count": sum(1 for item in items if item.get("exclusion_reason")),
                "denominator_text": "materialized observations",
            }
            # This legacy summary has only frame-expanded values and lacks
            # the finalized event sequence/calibration/validity inputs used
            # by the V2 metric calculator. Preserve these selectable metric
            # IDs, but do not publish the historical frame-based AOI, raw
            # pupil, or zero placeholders as if they followed the current
            # formulas.
            legacy_uncomputed_metrics = {
                "first_fixation_latency_ms": "ONSET_REFERENCE_UNAVAILABLE",
                "saccade_amplitude_mean_deg": "SACCADE_AMPLITUDE_INPUTS_UNAVAILABLE",
                "saccade_peak_velocity_mean_deg_s": "GAZE_RAYS_OR_CONTIGUOUS_SACCADE_SAMPLES_UNAVAILABLE",
                "aoi_dwell_time_ms": "PINNED_EFFECTIVE_FIXATION_AOI_CALCULATION_UNAVAILABLE",
                "aoi_dwell_proportion": "PINNED_EFFECTIVE_FIXATION_AOI_CALCULATION_UNAVAILABLE",
                "aoi_entry_count": "PINNED_EFFECTIVE_FIXATION_AOI_CALCULATION_UNAVAILABLE",
                "aoi_transition_count": "DIRECTED_EDGE_TABLE_UNAVAILABLE",
                "aoi_transition_probability": "DIRECTED_EDGE_TABLE_UNAVAILABLE",
                "scanpath_length_px": "FIXATION_CENTROID_CALCULATION_UNAVAILABLE",
                "gaze_dispersion_px": "SCENE_FRAME_GAZE_CALCULATION_UNAVAILABLE",
                "pupil_mean_mm": "PUPIL_VALIDITY_UNAVAILABLE",
                "pupil_sd_mm": "PUPIL_VALIDITY_UNAVAILABLE",
                "pupil_change_rate_mean_mm_s": "PUPIL_VALIDITY_UNAVAILABLE",
                "vendor_event_count": "VENDOR_EVENT_TYPE_MAPPING_UNCONFIGURED",
            }
            for metric_id, reason in legacy_uncomputed_metrics.items():
                row[metric_id] = None
                row[f"{metric_id}_status"] = "MISSING"
                row[f"{metric_id}_missing_reason"] = reason
            row["aoi_transition_edges"] = ({
                "from_aoi": None,
                "to_aoi": None,
                "transition_count": None,
                "transition_probability": None,
                "transition_count_status": "MISSING",
                "transition_probability_status": "MISSING",
                "transition_count_reason": "DIRECTED_EDGE_TABLE_UNAVAILABLE",
                "transition_probability_reason": "DIRECTED_EDGE_TABLE_UNAVAILABLE",
                "outgoing_transition_count": None,
            },)
            # Canonical v3 exposes explicit companion quality/context names.
            # Keep the older valid_gaze_duration_ms field above for v2
            # compatibility, but make the analysis-ready table independent
            # of the legacy metric/value naming convention.
            row["valid_viewing_time_ms"] = row["valid_gaze_duration_ms"]
            row["epoch_duration_ms"] = represented_seconds * 1000.0
            for factor_name, factor_value in zip(factor_names, factor_values):
                row[factor_name] = factor_value
            summaries.append(row)
        return summaries

    @staticmethod
    def _write_table(
        path: Path,
        rows: list[dict[str, Any]],
        *,
        fieldnames: Iterable[str] = (),
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if rows:
            # Observation rows carry a few in-memory join helpers whose
            # tuples intentionally mix identifiers and numeric boundaries
            # (for example ``(event_id, onset_us, offset_us)``).  Arrow
            # cannot infer a homogeneous list type for those tuples.  Keep
            # the helpers auditable in the immutable artifact as compact JSON
            # while the membership/aggregation stages continue to consume the
            # typed in-memory rows before this persistence boundary.
            persisted_rows = []
            for row in rows:
                # Copy only rows that actually get a JSON-encoded helper; the
                # rest are passed through unchanged (Arrow only reads them).
                persisted: dict[str, Any] | None = None
                for key in (
                    "event_intervals_us",
                    "fixation_section_pairs",
                    "event_section_pairs",
                ):
                    value = row.get(key)
                    if value not in (None, (), []):
                        if persisted is None:
                            persisted = dict(row)
                        persisted[key] = json.dumps(
                            value,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                persisted_rows.append(row if persisted is None else persisted)
            # ``from_pylist`` takes its columns from the first row only. Rows
            # differ (e.g. a second Epoch factor appears only on that factor's
            # row copies), so build the columns from every row's keys.
            names = list(dict.fromkeys(key for row in persisted_rows for key in row))
            table = pa.Table.from_pydict(
                {name: [row.get(name) for row in persisted_rows] for name in names}
            )
        else:
            names = tuple(dict.fromkeys(str(name) for name in fieldnames if str(name)))
            table = (
                pa.table({name: pa.array([], type=pa.string()) for name in names})
                if names
                else pa.table({"_empty": pa.array([], type=pa.string())})
            )
        pq.write_table(table, path)

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
