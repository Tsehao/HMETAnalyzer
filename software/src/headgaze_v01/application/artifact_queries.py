"""Core read-side queries over derived artifacts (Parquet tables and JSON files).

The functions here return plain Python data.  User-facing messages and
view-model mapping stay in the app bridge.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.events.vendor import VENDOR_EVENT_SUMMARY_COLUMNS, count_vendor_events


@dataclass(frozen=True)
class GazeSampleSummary:
    """Per-recording summary of ``gaze_samples.parquet``.

    ``subject_label`` is the stringified ``participant_label`` of the first row
    when it is truthy, otherwise ``None``.  ``duration_us`` is ``None`` when the
    duration could not be derived (no rows or unreadable file).
    """

    readable: bool
    subject_label: Optional[str]
    valid_percent: float
    invalid_percent: float
    sampling_rate_hz: float
    duration_us: Optional[int]


@dataclass(frozen=True)
class PreprocessingRunCounts:
    """Row counters recorded in a preprocessing run's ``run.json``."""

    processed_rows: Any
    excluded_rows: Any
    reconstructed_rows: Any


def read_parquet_rows(path: Path, columns: Optional[Sequence[str]] = None) -> list[dict[str, Any]]:
    """Read a Parquet table (optionally a column subset) as a list of row dicts."""
    if columns is None:
        return pq.read_table(path).to_pylist()
    return pq.read_table(path, columns=list(columns)).to_pylist()


def read_parquet_row_count(path: Path) -> int:
    """Return the row count from Parquet metadata without reading column data."""
    return pq.read_metadata(path).num_rows


def read_session_duration_seconds(parquet_path: Path, row_count: int) -> float:
    """Derive the session duration in seconds from the ``t_session_us`` column.

    Returns ``0.0`` when the table is empty, has fewer than two samples, has a
    non-increasing timestamp range, or cannot be read.
    """
    duration_s = 0.0
    if row_count > 0:
        try:
            ts_table = pq.read_table(parquet_path, columns=["t_session_us"])
            ts_col = ts_table["t_session_us"]
            if len(ts_col) > 1:
                t_min = ts_col[0].as_py()
                t_max = ts_col[-1].as_py()
                if t_max > t_min:
                    duration_s = (t_max - t_min) / 1_000_000.0
        except Exception:
            duration_s = 0.0
    return duration_s


def read_preprocessing_run_counts(run_json_path: Path) -> PreprocessingRunCounts:
    """Read processed/excluded/reconstructed counters from a preprocessing ``run.json``.

    All counters are ``None`` when the file is missing or cannot be parsed.
    """
    processed_rows = None
    excluded_rows = None
    reconstructed_rows = None
    if run_json_path.exists():
        try:
            with open(run_json_path, "r", encoding="utf-8") as f:
                run_info = json.load(f)
            processed_rows = run_info.get("processed_rows")
            excluded_rows = run_info.get("excluded_rows")
            reconstructed_rows = run_info.get("reconstructed_rows")
        except Exception:
            pass
    return PreprocessingRunCounts(
        processed_rows=processed_rows,
        excluded_rows=excluded_rows,
        reconstructed_rows=reconstructed_rows,
    )


def read_scene_resolution_px(manifest_path: Path) -> Optional[tuple[int, int]]:
    """Read the scene resolution recorded in a recording ``manifest.json``.

    Returns ``None`` when the file is missing, unparseable, or lacks a positive
    width and height under ``import_run``.
    """
    if not manifest_path.exists():
        return None
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            m_data = json.load(f)
        imp_run = m_data.get("import_run") or {}
        w = imp_run.get("scene_width_px")
        h = imp_run.get("scene_height_px")
        if w is not None and h is not None and w > 0 and h > 0:
            return (int(w), int(h))
    except Exception:
        return None
    return None


def summarize_gaze_samples(gaze_path: Path) -> GazeSampleSummary:
    """Summarise ``gaze_samples.parquet`` for the recording eligibility catalog.

    Reads only ``t_session_us``, ``gaze_valid`` and ``participant_label``.  On
    any ``OSError``/``ValueError``/``KeyError``/``ArrowInvalid`` the file is
    reported as not readable; values computed before the failure are kept.
    """
    subject_label: Optional[str] = None
    valid_percent = 0.0
    invalid_percent = 0.0
    sampling_rate_hz = 0.0
    duration_us: Optional[int] = None
    readable = False
    try:
        table = pq.read_table(gaze_path, columns=["t_session_us", "gaze_valid", "participant_label"])
        times = np.asarray(table["t_session_us"].to_numpy(), dtype=np.int64)
        valid = np.asarray(table["gaze_valid"].to_numpy(), dtype=bool)
        if table.num_rows:
            readable = True
            label = table["participant_label"][0].as_py()
            if label:
                subject_label = str(label)
            valid_percent = float(valid.mean() * 100.0)
            invalid_percent = 100.0 - valid_percent
            if len(times) > 1:
                delta_us = np.diff(times)
                positive = delta_us[delta_us > 0]
                if len(positive):
                    sampling_rate_hz = float(1_000_000.0 / np.median(positive))
            duration_us = max(0, int(times.max()) - int(times.min()))
    except (OSError, ValueError, KeyError, pa.ArrowInvalid):
        readable = False
    return GazeSampleSummary(
        readable=readable,
        subject_label=subject_label,
        valid_percent=valid_percent,
        invalid_percent=invalid_percent,
        sampling_rate_hz=sampling_rate_hz,
        duration_us=duration_us,
    )


def read_parquet_field_names(path: Path) -> list[str]:
    """Return the column names of a Parquet file from its schema (no data read)."""
    return pq.read_schema(path).names


def read_participant_label(path: Path) -> str:
    """Return the stripped ``participant_label`` of the first row, or ``""``.

    Reads only the ``participant_label`` column.  Read errors propagate to the
    caller, which decides the fallback identity.
    """
    table = pq.read_table(path, columns=["participant_label"])
    if table.num_rows and "participant_label" in table.column_names:
        return str(table["participant_label"][0].as_py() or "").strip()
    return ""


_CANONICAL_VENDOR_EVENT_COLUMNS = frozenset({
    "sample_id",
    "t_session_us",
    "vendor_event_type",
    "vendor_event_number_raw",
})


def has_canonical_vendor_event_columns(rec_path: Path) -> bool:
    """Return True when the canonical gaze table carries vendor event columns.

    Checks the first existing ``gaze_samples.parquet`` candidate under the
    recording and reads only its schema and row-count metadata.  Read errors
    count as ``False``.
    """
    for candidate in (
        rec_path / "gaze_samples.parquet",
        rec_path / "canonical" / "gaze_samples.parquet",
        rec_path / "source" / "gaze_samples.parquet",
    ):
        if candidate.is_file():
            try:
                parquet_file = pq.ParquetFile(candidate)
                col_names = set(parquet_file.schema.names)
                if _CANONICAL_VENDOR_EVENT_COLUMNS.issubset(col_names) and parquet_file.metadata.num_rows > 0:
                    return True
            except Exception:
                pass
            break
    return False


def count_canonical_vendor_events(canonical_path: Path) -> int:
    """Return the vendor-native event group count of a canonical gaze table.

    Reads only the identity columns the vendor summary needs.
    """
    return count_vendor_events(
        pq.read_table(canonical_path, columns=list(VENDOR_EVENT_SUMMARY_COLUMNS))
    )
