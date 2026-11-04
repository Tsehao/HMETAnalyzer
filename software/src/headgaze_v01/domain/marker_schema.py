"""Fixed Arrow schema for persisted experiment marker tables.

The marker table is written even when it has zero rows so an EMPTY revision
stays a typed artifact instead of a schema-less placeholder.  Column names
are the canonical statistics-facing identity; device-private column names
are mapped by the converter profile and never persisted here.
"""

from __future__ import annotations

import pyarrow as pa


MARKER_SCHEMA_VERSION = 1


def marker_table_schema() -> dict[str, pa.Field]:
    """Return the fixed column schema for ``markers.parquet``.

    ``frame_idx``/``source_relative_time_us`` are nullable: a marker row may
    carry only raw device time before a projection resolves the source frame.
    """

    return {
        "marker_id": pa.field("marker_id", pa.string()),
        "marker_code": pa.field("marker_code", pa.string()),
        "marker_label": pa.field("marker_label", pa.string()),
        "project_id": pa.field("project_id", pa.string()),
        "recording_id": pa.field("recording_id", pa.string()),
        "origin": pa.field("origin", pa.string()),
        "source_file_sha256": pa.field("source_file_sha256", pa.string()),
        "source_row_index": pa.field("source_row_index", pa.int64()),
        "raw_time_value": pa.field("raw_time_value", pa.string()),
        "raw_time_unit": pa.field("raw_time_unit", pa.string()),
        "raw_clock_domain": pa.field("raw_clock_domain", pa.string()),
        "reference_analysis_source_id": pa.field("reference_analysis_source_id", pa.string()),
        "frame_idx": pa.field("frame_idx", pa.int64()),
        "source_relative_time_us": pa.field("source_relative_time_us", pa.int64()),
        "pair_key": pa.field("pair_key", pa.string()),
        "note": pa.field("note", pa.string()),
        "supersedes_marker_id": pa.field("supersedes_marker_id", pa.string()),
        "tombstone": pa.field("tombstone", pa.bool_()),
        "created_at_utc": pa.field("created_at_utc", pa.string()),
    }


def empty_marker_table() -> pa.Table:
    """Build an explicit-schema empty table (never inferred from a list)."""

    return pa.table({name: pa.array([], type=field.type) for name, field in marker_table_schema().items()})
