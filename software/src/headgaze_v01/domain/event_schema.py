from __future__ import annotations

import pyarrow as pa

def build_events_schema() -> pa.Schema:
    fields = [
        pa.field("event_id", pa.string(), nullable=False),
        pa.field("event_run_id", pa.string(), nullable=False),
        pa.field("algorithm_id", pa.string(), nullable=False),
        pa.field(
            "event_type",
            pa.dictionary(pa.int8(), pa.string()),
            nullable=False,
            metadata={
                b"description": b"Event type classification (fixation, saccade, blink, smooth_pursuit, pso, unknown)",
            },
        ),
        pa.field("onset_us", pa.int64(), nullable=False, metadata={b"unit": b"us"}),
        pa.field("offset_us", pa.int64(), nullable=False, metadata={b"unit": b"us"}),
        pa.field("duration_us", pa.int64(), nullable=False, metadata={b"unit": b"us"}),
        pa.field("start_sample_id", pa.int64(), nullable=False),
        pa.field("end_sample_id", pa.int64(), nullable=False),
        pa.field("confidence", pa.float64(), nullable=True),
        pa.field("parameters_sha256", pa.string(), nullable=False),
    ]
    metadata = {
        b"schema_name": b"events",
        b"schema_version": b"1.0.0",
        b"time_unit": b"us",
    }
    return pa.schema(fields, metadata=metadata)

def build_sample_membership_schema() -> pa.Schema:
    fields = [
        pa.field("sample_id", pa.int64(), nullable=False),
        pa.field("event_id", pa.string(), nullable=False),
        pa.field("event_type", pa.dictionary(pa.int8(), pa.string()), nullable=False),
    ]
    metadata = {
        b"schema_name": b"sample_membership",
        b"schema_version": b"1.0.0",
    }
    return pa.schema(fields, metadata=metadata)
