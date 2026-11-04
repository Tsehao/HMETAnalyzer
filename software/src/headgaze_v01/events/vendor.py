from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from typing import Optional, Sequence
import pyarrow as pa

from headgaze_v01.api.contracts import InputValidationReport, InspectionIssueDTO
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.domain.enums import Severity
from headgaze_v01.domain.event_schema import build_events_schema, build_sample_membership_schema
from headgaze_v01.events.protocol import (
    EventDetectionRequest,
    EventDetectionResult,
    EventDetector,
    EventDetectorDescriptor,
)


# Bump this when native grouping semantics change. AOI Mapping uses the
# version to avoid silently reusing an older materialized converter run.
VENDOR_EVENT_CONVERTER_VERSION = "1.2.0"
# This is deliberately separate from ``VENDOR_EVENT_CONVERTER_VERSION``.  A
# local EVT run has a user-visible run ID and is persisted by EventService;
# the fallback below is an immutable source-local projection and must never
# be mistaken for such a run.
VENDOR_EVENT_FALLBACK_VERSION = "vendor-native-fallback/v1"
AIS_EXPLICIT_BLINK_ALGORITHM_ID = "ais_explicit_blink_onset"
AIS_EXPLICIT_BLINK_IDENTITY_SOURCE = "ais-explicit-blink-onset/v1"
AIS_CLOSED_BLINK_ALGORITHM_ID = "ais_valid_closed_state_blink"
AIS_CLOSED_BLINK_IDENTITY_SOURCE = "ais-valid-closed-state-blink/v1"
VENDOR_EVENT_REQUIRED_COLUMNS = (
    "sample_id",
    "t_session_us",
    "vendor_event_type",
    "vendor_event_number_raw",
)
# Columns a catalog summary must read: the identity contract plus the
# timestamp column the completeness gate validates.
VENDOR_EVENT_SUMMARY_COLUMNS = VENDOR_EVENT_REQUIRED_COLUMNS
# Summary results are cached by callers; this version invalidates those
# caches whenever native grouping semantics change.  It tracks
# VENDOR_EVENT_CONVERTER_VERSION, whose bump rule is exactly that trigger.
VENDOR_EVENT_SUMMARY_VERSION = VENDOR_EVENT_CONVERTER_VERSION


@dataclass(frozen=True)
class VendorEventGroup:
    """One device-native event assembled from its vendor identity columns."""

    event_type: str
    event_number: int | None
    row_indices: tuple[int, ...]
    first_index: int
    last_index: int


@dataclass(frozen=True)
class VendorEventTables:
    """Source-local vendor event tables used when no EVT run exists.

    ``event_run_id`` is intentionally absent.  These tables are a deterministic
    projection of the immutable canonical gaze table, not a synthetic event
    detection run.  The source lineage is carried both in ``lineage`` and in
    the event/crosswalk rows so a downstream source can be audited without
    consulting mutable recording state.
    """

    events_table: pa.Table
    membership_table: pa.Table
    crosswalk_table: pa.Table
    lineage: dict[str, str]

    @property
    def event_count(self) -> int:
        return self.events_table.num_rows


def has_complete_vendor_event_columns(gaze_table: pa.Table) -> bool:
    """Return whether canonical gaze data can safely supply native events.

    The event type and native sequence number are the identity columns.  They
    must be present and populated for every sample; optional vendor onset,
    offset and kinematic columns are sparse by design (usually populated only
    on the first row of an event) and therefore are not completeness gates.
    """

    if gaze_table.num_rows <= 0 or any(
        column not in gaze_table.column_names for column in VENDOR_EVENT_REQUIRED_COLUMNS
    ):
        return False
    try:
        sample_ids = gaze_table.column("sample_id").to_pylist()
        times = gaze_table.column("t_session_us").to_pylist()
        types = gaze_table.column("vendor_event_type").to_pylist()
        numbers = gaze_table.column("vendor_event_number_raw").to_pylist()
    except Exception:
        return False
    if len(set(sample_ids)) != len(sample_ids):
        return False
    for sample_id, timestamp, event_type, event_number in zip(
        sample_ids, times, types, numbers
    ):
        if sample_id is None or timestamp is None or normalize_vendor_event_type(event_type) is None:
            return False
        try:
            if not math.isfinite(float(timestamp)):
                return False
        except (TypeError, ValueError):
            return False
        if normalize_vendor_event_number(event_number) is None:
            return False
    return True


def normalize_vendor_event_type(value: object) -> str | None:
    """Map a vendor label to the canonical event type used by V01."""

    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.casefold()
    if "fixation" in lowered:
        return "fixation"
    if "saccade" in lowered:
        return "saccade"
    if "blink" in lowered:
        return "blink"
    return "unknown"


def normalize_vendor_event_number(value: object) -> int | None:
    """Normalize a device event Count while tolerating null/legacy values."""

    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def group_vendor_events(
    vendor_types: Sequence[object],
    vendor_numbers: Sequence[object],
) -> list[VendorEventGroup]:
    """Group native rows by the device event identity.

    Some imported Sol Glasses files put an Unknown sample between two runs of
    the same native fixation Count. That gap may be bridged. A known event of
    another type, however, is a real boundary even if the vendor reuses the
    same Count around it (``Saccade 3 -> Fixation 3 -> Saccade 3``). Merging
    those two saccade runs would create a long saccade interval spanning the
    fixation, although their sample memberships are mutually exclusive.

    Rows with no usable Count retain contiguous-run semantics as a safe
    compatibility fallback.
    """

    if len(vendor_types) != len(vendor_numbers):
        raise ValueError("vendor event type and number columns must have equal length")

    groups_by_key: dict[tuple[object, ...], dict[str, object]] = {}
    group_order: list[tuple[object, ...]] = []
    # ``last_known_key`` deliberately survives an Unknown gap, but not a
    # different known event. It therefore captures the only supported
    # non-contiguous continuation without creating cross-type intervals.
    last_known_key: tuple[str, int | None, int] | None = None
    previous_unsequenced_key: tuple[object, ...] | None = None
    unsequenced_serial = 0

    for index, (raw_type, raw_number) in enumerate(zip(vendor_types, vendor_numbers)):
        event_type = normalize_vendor_event_type(raw_type)
        if event_type is None:
            previous_unsequenced_key = None
            last_known_key = None
            continue

        event_number = normalize_vendor_event_number(raw_number)
        if event_type == "unknown":
            # Unknown rows remain visible as their own contiguous events, but
            # do not sever a known event that resumes with the same identity.
            if (
                previous_unsequenced_key is not None
                and groups_by_key[previous_unsequenced_key]["event_type"] == "unknown"
            ):
                key = previous_unsequenced_key
            else:
                key = ("unknown", event_number, unsequenced_serial)
                unsequenced_serial += 1
            previous_unsequenced_key = key
        elif event_number is None:
            if (
                previous_unsequenced_key is not None
                and groups_by_key[previous_unsequenced_key]["event_type"] == event_type
            ):
                key = previous_unsequenced_key
            else:
                key = (event_type, None, unsequenced_serial)
                unsequenced_serial += 1
            previous_unsequenced_key = key
            last_known_key = (event_type, None, int(key[-1]))
        else:
            if (
                last_known_key is not None
                and last_known_key[0] == event_type
                and last_known_key[1] == event_number
            ):
                key = last_known_key
            else:
                key = (event_type, event_number, unsequenced_serial)
                unsequenced_serial += 1
                last_known_key = key
            previous_unsequenced_key = None

        group = groups_by_key.get(key)
        if group is None:
            group = {
                "event_type": event_type,
                "event_number": event_number,
                "row_indices": [],
                "first_index": index,
                "last_index": index,
            }
            groups_by_key[key] = group
            group_order.append(key)
        row_indices = group["row_indices"]
        assert isinstance(row_indices, list)
        row_indices.append(index)
        group["last_index"] = index

    groups: list[VendorEventGroup] = []
    for key in sorted(group_order, key=lambda item: int(groups_by_key[item]["first_index"])):
        group = groups_by_key[key]
        row_indices = group["row_indices"]
        assert isinstance(row_indices, list)
        groups.append(
            VendorEventGroup(
                event_type=str(group["event_type"]),
                event_number=(
                    int(group["event_number"])
                    if group["event_number"] is not None
                    else None
                ),
                row_indices=tuple(int(item) for item in row_indices),
                first_index=int(group["first_index"]),
                last_index=int(group["last_index"]),
            )
        )
    return groups


def count_vendor_events(gaze_table: pa.Table) -> int:
    """Count vendor-native events without building full membership/crosswalk.

    Equivalent to ``build_vendor_event_tables(gaze_table, ...).event_count``:
    it enforces the same complete vendor identity contract and applies the
    same ``group_vendor_events`` segmentation, but stays columnar and never
    materializes per-sample Python objects for the whole input.  Raises
    ``ValueError`` on inputs the full builder would reject, so callers keep
    the same "no vendor-native option" fallback behaviour.
    """

    if gaze_table.num_rows <= 0 or any(
        column not in gaze_table.column_names for column in VENDOR_EVENT_REQUIRED_COLUMNS
    ):
        raise ValueError(
            "canonical gaze table does not contain complete vendor event identity columns"
        )
    fast_count = _count_vendor_events_columnar(gaze_table)
    if fast_count is not None:
        return fast_count
    return _count_vendor_events_reference(gaze_table)


def _count_vendor_events_reference(gaze_table: pa.Table) -> int:
    """Count via the reference grouping path for exotic column encodings."""

    if not has_complete_vendor_event_columns(gaze_table):
        raise ValueError(
            "canonical gaze table does not contain complete vendor event identity columns"
        )
    sample_ids = gaze_table.column("sample_id").to_pylist()
    order = sorted(
        range(gaze_table.num_rows), key=lambda index: (int(sample_ids[index]), index)
    )
    types = gaze_table.column("vendor_event_type").to_pylist()
    numbers = gaze_table.column("vendor_event_number_raw").to_pylist()
    return len(
        group_vendor_events([types[index] for index in order], [numbers[index] for index in order])
    )


def _count_vendor_events_columnar(gaze_table: pa.Table) -> int | None:
    """Vectorized group count, or ``None`` when vectorization is defeated.

    On this fast path the sequential ``group_vendor_events`` state machine
    reduces to two per-row rules, given the completeness gate guarantees every
    row carries a valid vendor number:

    * an Unknown row continues the previous group exactly when the previous
      row is also Unknown (``previous_unsequenced_key`` is cleared by any
      known row);
    * a known row continues the group of the most recent known row before it
      when type and vendor number both match (``last_known_key`` deliberately
      survives Unknown gaps).

    ``None`` means only that the storage types defeat Arrow normalization;
    the caller then falls back to the reference path, which decides validity
    itself.
    """

    import numpy as np
    import pyarrow.compute as pc

    def as_array(name: str) -> pa.Array:
        column = gaze_table.column(name)
        return column.combine_chunks() if isinstance(column, pa.ChunkedArray) else column

    invalid = ValueError(
        "canonical gaze table does not contain complete vendor event identity columns"
    )

    sample_ids = as_array("sample_id")
    try:
        sample_ids = pc.cast(sample_ids, pa.int64())
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        raise invalid
    if pc.any(pc.is_null(sample_ids)).as_py():
        raise invalid
    if pc.count_distinct(sample_ids).as_py() != gaze_table.num_rows:
        raise invalid

    timestamps = as_array("t_session_us")
    try:
        timestamps = pc.cast(timestamps, pa.float64())
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        raise invalid
    if timestamps.null_count > 0 or not pc.all(pc.is_finite(timestamps)).as_py():
        raise invalid

    raw_types = as_array("vendor_event_type")
    try:
        types_text = pc.utf8_trim_whitespace(
            pc.fill_null(pc.cast(raw_types, pa.string()), "")
        )
        lowered = pc.utf8_lower(types_text)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        return None
    if pc.any(pc.equal(pc.utf8_length(types_text), 0)).as_py():
        raise invalid
    unknown_code = 4
    codes = pc.if_else(
        pc.match_substring(lowered, "fixation"),
        1,
        pc.if_else(
            pc.match_substring(lowered, "saccade"),
            2,
            pc.if_else(pc.match_substring(lowered, "blink"), 3, unknown_code),
        ),
    )

    raw_numbers = as_array("vendor_event_number_raw")
    if pc.any(pc.is_null(raw_numbers)).as_py():
        raise invalid
    if pa.types.is_floating(raw_numbers.type) and not pc.all(
        pc.is_finite(raw_numbers)
    ).as_py():
        raise invalid
    try:
        numbers = pc.cast(raw_numbers, pa.int64(), safe=False)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        return None

    order = pc.sort_indices(sample_ids)
    ordered_codes = np.asarray(codes.take(order).to_numpy(zero_copy_only=False))
    ordered_numbers = np.asarray(numbers.take(order).to_numpy(zero_copy_only=False))
    row_count = ordered_codes.shape[0]

    # Most recent known row at-or-before each position, then shifted by one so
    # known rows see the state *before* themselves. Unknown rows are
    # transparent to this state, which is the bridging semantic above.
    row_indices = np.arange(row_count)
    known = ordered_codes != unknown_code
    last_known_at_or_before = np.maximum.accumulate(
        np.where(known, row_indices, -1)
    )
    previous_known = np.concatenate(([-1], last_known_at_or_before[:-1]))

    continues = np.zeros(row_count, dtype=bool)
    known_positions = np.where(known)[0]
    with_state = known_positions[previous_known[known_positions] >= 0]
    state_rows = previous_known[with_state]
    continues[with_state] = (
        ordered_codes[with_state] == ordered_codes[state_rows]
    ) & (ordered_numbers[with_state] == ordered_numbers[state_rows])
    unknown_rows = ~known
    if row_count > 1:
        continues[1:][unknown_rows[1:] & unknown_rows[:-1]] = True

    return int(row_count - int(continues.sum()))


def build_vendor_event_tables(
    gaze_table: pa.Table,
    *,
    project_id: str,
    recording_id: str,
    source_id: str = "original_scene",
    source_gaze_sha256: str = "",
) -> VendorEventTables:
    """Build deterministic native-event tables from canonical gaze samples.

    This is intentionally a pure function.  It does not allocate an EVT run,
    touch the recording, or write files.  Callers may persist the returned
    standard ``events``/``sample_membership`` tables inside their own derived
    artifact and retain ``crosswalk_table`` as an explicit audit table.

    ``vendor_event_type`` and ``vendor_event_number_raw`` are the minimum
    identity contract.  Sparse per-event vendor metadata is copied from the
    first row where it is available, while event onset/offset always come from
    the canonical session timestamps.
    """

    if not has_complete_vendor_event_columns(gaze_table):
        missing = [
            column
            for column in VENDOR_EVENT_REQUIRED_COLUMNS
            if column not in gaze_table.column_names
        ]
        raise ValueError(
            "canonical gaze table does not contain complete vendor event identity columns"
            + (f": {', '.join(missing)}" if missing else "")
        )

    rows = gaze_table.to_pylist()
    # Vendor fields are expected to be in sample order, but sorting here makes
    # the fallback deterministic for a valid table read from a reordered
    # parquet fragment.  The original row order is retained as an audit field
    # in the crosswalk.
    rows_with_index = sorted(
        enumerate(rows),
        key=lambda item: (int(item[1]["sample_id"]), item[0]),
    )
    ordered_rows = [row for _, row in rows_with_index]
    vendor_types = [row.get("vendor_event_type") for row in ordered_rows]
    vendor_numbers = [row.get("vendor_event_number_raw") for row in ordered_rows]
    groups = group_vendor_events(vendor_types, vendor_numbers)

    if not source_gaze_sha256:
        stable_rows = [
            {
                "sample_id": int(row["sample_id"]),
                "t_session_us": int(row["t_session_us"]),
                "vendor_event_type": str(row.get("vendor_event_type") or ""),
                "vendor_event_number_raw": int(row["vendor_event_number_raw"]),
                "ais_blink_candidate_source": str(
                    row.get("ais_blink_candidate_source") or ""
                ),
            }
            for row in ordered_rows
        ]
        source_gaze_sha256 = hashlib.sha256(
            json.dumps(stable_rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    lineage_payload = {
        "project_id": str(project_id),
        "recording_id": str(recording_id),
        "source_id": str(source_id or "original_scene"),
        "source_gaze_sha256": str(source_gaze_sha256),
        "converter": VENDOR_EVENT_FALLBACK_VERSION,
    }
    schema_metadata = gaze_table.schema.metadata or {}
    ais_blink_policy_version = schema_metadata.get(b"ais_blink_policy_version")
    if ais_blink_policy_version:
        lineage_payload["ais_blink_policy_version"] = ais_blink_policy_version.decode(
            "utf-8", errors="replace"
        )
    lineage_digest = hashlib.sha256(
        json.dumps(lineage_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    # Project/recording are included literally for human traceability; the
    # digest binds the ID to the exact source and converter version.
    identity_prefix = (
        f"evt_vendor_native:{project_id}:{recording_id}:"
        f"{source_id or 'original_scene'}:{lineage_digest[:16]}"
    )

    event_ids: list[str] = []
    event_run_ids: list[str] = []
    algorithm_ids: list[str] = []
    event_type_list: list[str] = []
    onset_us_list: list[int] = []
    offset_us_list: list[int] = []
    duration_us_list: list[int] = []
    start_sample_ids: list[int] = []
    end_sample_ids: list[int] = []
    confidences: list[float | None] = []
    parameter_hashes: list[str] = []
    event_number_list: list[int | None] = []
    raw_type_list: list[str] = []
    raw_onset_list: list[int | None] = []
    raw_offset_list: list[int | None] = []
    event_sequences: list[int] = []
    event_identity_sources: list[str] = []

    membership_sample_ids: list[int] = []
    membership_event_ids: list[str] = []
    membership_event_types: list[str] = []
    crosswalk_rows: list[dict[str, object]] = []

    parameter_hash = hashlib.sha256(
        VENDOR_EVENT_FALLBACK_VERSION.encode("utf-8")
    ).hexdigest()
    for sequence, group in enumerate(groups, start=1):
        members = [ordered_rows[index] for index in group.row_indices]
        if not members:
            continue
        event_algorithm_id = "vendor_native_fallback"
        event_identity_source = VENDOR_EVENT_FALLBACK_VERSION
        if group.event_type == "blink":
            candidate_sources = {
                str(member.get("ais_blink_candidate_source") or "")
                for member in members
            }
            if "valid_closed_state" in candidate_sources:
                event_algorithm_id = AIS_CLOSED_BLINK_ALGORITHM_ID
                event_identity_source = AIS_CLOSED_BLINK_IDENTITY_SOURCE
            elif "explicit_onset_span" in candidate_sources:
                event_algorithm_id = AIS_EXPLICIT_BLINK_ALGORITHM_ID
                event_identity_source = AIS_EXPLICIT_BLINK_IDENTITY_SOURCE
        event_id = f"{identity_prefix}:{sequence:06d}"
        event_type = group.event_type
        onset = int(members[0]["t_session_us"])
        offset = int(members[-1]["t_session_us"])
        event_ids.append(event_id)
        # Empty is deliberate: this is not a local EVT run.
        event_run_ids.append("")
        algorithm_ids.append(event_algorithm_id)
        event_type_list.append(event_type)
        onset_us_list.append(onset)
        offset_us_list.append(offset)
        duration_us_list.append(max(0, offset - onset))
        start_sample_ids.append(int(members[0]["sample_id"]))
        end_sample_ids.append(int(members[-1]["sample_id"]))
        confidences.append(None)
        parameter_hashes.append(
            hashlib.sha256(
                f"{event_algorithm_id}:{event_identity_source}".encode("utf-8")
            ).hexdigest()
            if event_algorithm_id != "vendor_native_fallback"
            else parameter_hash
        )
        event_number_list.append(group.event_number)
        raw_type_list.append(str(members[0].get("vendor_event_type") or ""))
        raw_onset_list.append(normalize_vendor_event_number(members[0].get("vendor_onset_timestamp_ms")))
        raw_offset_list.append(normalize_vendor_event_number(members[0].get("vendor_offset_timestamp_ms")))
        event_sequences.append(sequence)
        event_identity_sources.append(event_identity_source)
        for member in members:
            sample_id = int(member["sample_id"])
            membership_sample_ids.append(sample_id)
            membership_event_ids.append(event_id)
            membership_event_types.append(event_type)
            crosswalk_rows.append(
                {
                    "sample_id": sample_id,
                    "event_id": event_id,
                    "event_type": event_type,
                    "vendor_event_type_raw": str(member.get("vendor_event_type") or ""),
                    "vendor_event_number_raw": normalize_vendor_event_number(member.get("vendor_event_number_raw")),
                    "source_project_id": str(project_id),
                    "source_recording_id": str(recording_id),
                    "source_id": str(source_id or "original_scene"),
                    "source_gaze_sha256": str(source_gaze_sha256),
                    "event_identity_source": event_identity_source,
                }
            )

    dict_type = pa.dictionary(pa.int8(), pa.string())
    events_table = pa.Table.from_arrays(
        [
            pa.array(event_ids, type=pa.string()),
            pa.array(event_run_ids, type=pa.string()),
            pa.array(algorithm_ids, type=pa.string()),
            pa.array(event_type_list, type=dict_type),
            pa.array(onset_us_list, type=pa.int64()),
            pa.array(offset_us_list, type=pa.int64()),
            pa.array(duration_us_list, type=pa.int64()),
            pa.array(start_sample_ids, type=pa.int64()),
            pa.array(end_sample_ids, type=pa.int64()),
            pa.array(confidences, type=pa.float64()),
            pa.array(parameter_hashes, type=pa.string()),
        ],
        schema=build_events_schema(),
    )
    for name, values, data_type in (
        ("source_project_id", [str(project_id)] * len(event_ids), pa.string()),
        ("source_recording_id", [str(recording_id)] * len(event_ids), pa.string()),
        ("source_id", [str(source_id or "original_scene")] * len(event_ids), pa.string()),
        ("source_gaze_sha256", [str(source_gaze_sha256)] * len(event_ids), pa.string()),
        ("event_identity_source", event_identity_sources, pa.string()),
        ("vendor_event_number_raw", event_number_list, pa.int64()),
        ("vendor_event_type_raw", raw_type_list, pa.string()),
        ("vendor_onset_timestamp_ms", raw_onset_list, pa.int64()),
        ("vendor_offset_timestamp_ms", raw_offset_list, pa.int64()),
        ("event_sequence", event_sequences, pa.int64()),
    ):
        events_table = events_table.append_column(name, pa.array(values, type=data_type))

    membership_table = pa.Table.from_arrays(
        [
            pa.array(membership_sample_ids, type=pa.int64()),
            pa.array(membership_event_ids, type=pa.string()),
            pa.array(membership_event_types, type=dict_type),
        ],
        schema=build_sample_membership_schema(),
    )
    crosswalk_table = pa.Table.from_pylist(
        crosswalk_rows,
        schema=pa.schema(
            [
                pa.field("sample_id", pa.int64(), nullable=False),
                pa.field("event_id", pa.string(), nullable=False),
                pa.field("event_type", pa.string(), nullable=False),
                pa.field("vendor_event_type_raw", pa.string(), nullable=False),
                pa.field("vendor_event_number_raw", pa.int64()),
                pa.field("source_project_id", pa.string(), nullable=False),
                pa.field("source_recording_id", pa.string(), nullable=False),
                pa.field("source_id", pa.string(), nullable=False),
                pa.field("source_gaze_sha256", pa.string(), nullable=False),
                pa.field("event_identity_source", pa.string(), nullable=False),
            ],
            metadata={
                b"schema_name": b"vendor_event_crosswalk",
                b"schema_version": b"1.0.0",
                b"time_unit": b"us",
            },
        ),
    )
    return VendorEventTables(
        events_table=events_table,
        membership_table=membership_table,
        crosswalk_table=crosswalk_table,
        lineage={
            **lineage_payload,
            "lineage_digest": lineage_digest,
            "event_identity_source": VENDOR_EVENT_FALLBACK_VERSION,
            "ais_blink_identity_sources": ",".join(sorted({
                source for source in event_identity_sources
                if source in {
                    AIS_EXPLICIT_BLINK_IDENTITY_SOURCE,
                    AIS_CLOSED_BLINK_IDENTITY_SOURCE,
                }
            })),
            "event_count": str(len(event_ids)),
            "membership_count": str(len(crosswalk_rows)),
        },
    )


class VendorEventDetector(EventDetector):
    def __init__(self) -> None:
        self._descriptor = EventDetectorDescriptor(
            algorithm_id="vendor",
            display_name="Vendor Native Event Converter",
            version=VENDOR_EVENT_CONVERTER_VERSION,
            supported_event_types=("fixation", "saccade", "blink", "unknown"),
            parameter_schema={},
            detector_kind="device_native_converter",
            requires_columns=("vendor_event_type", "vendor_event_number_raw"),
        )

    @property
    def descriptor(self) -> EventDetectorDescriptor:
        return self._descriptor

    def validate_input(
        self,
        request: EventDetectionRequest,
        gaze_table_schema: pa.Schema,
    ) -> InputValidationReport:
        has_type_col = "vendor_event_type" in gaze_table_schema.names
        has_number_col = "vendor_event_number_raw" in gaze_table_schema.names
        issues: list[InspectionIssueDTO] = []
        if not has_type_col:
            issues.append(
                InspectionIssueDTO(
                    code="MISSING_VENDOR_EVENT_COLUMN",
                    severity=Severity.ERROR,
                    message="gaze_samples table missing 'vendor_event_type' column",
                )
            )
        if not has_number_col:
            issues.append(
                InspectionIssueDTO(
                    code="MISSING_VENDOR_EVENT_NUMBER_COLUMN",
                    severity=Severity.ERROR,
                    message="gaze_samples table missing 'vendor_event_number_raw' column",
                )
            )
        return InputValidationReport(
            valid=has_type_col and has_number_col,
            adapter_id="vendor",
            issues=issues,
        )

    def detect(
        self,
        gaze_table: pa.Table,
        request: EventDetectionRequest,
        event_run_id: str,
        progress: Optional[ProgressSink] = None,
        cancellation: Optional[CancellationToken] = None,
    ) -> EventDetectionResult:
        param_hash = request.calculate_parameters_sha256()
        
        sample_ids = gaze_table.column("sample_id").to_pylist()
        times_us = gaze_table.column("t_session_us").to_pylist()
        vendor_types = gaze_table.column("vendor_event_type").to_pylist() if "vendor_event_type" in gaze_table.schema.names else [None] * len(sample_ids)
        has_vendor_nums = "vendor_event_number_raw" in gaze_table.schema.names
        vendor_nums = gaze_table.column("vendor_event_number_raw").to_pylist() if has_vendor_nums else [None] * len(sample_ids)
        has_ais_blink_lineage = "ais_blink_candidate_source" in gaze_table.schema.names
        ais_blink_sources = (
            gaze_table.column("ais_blink_candidate_source").to_pylist()
            if has_ais_blink_lineage
            else [None] * len(sample_ids)
        )

        warnings: list[str] = []
        if not has_vendor_nums or all(v is None for v in vendor_nums):
            warnings.append("VENDOR_EVENT_NUMBER_MISSING")

        raw_labels_summary: dict[str, int] = {}

        event_ids: list[str] = []
        event_run_ids: list[str] = []
        algorithm_ids: list[str] = []
        event_identity_sources: list[str] = []
        event_type_list: list[str] = []
        onset_us_list: list[int] = []
        offset_us_list: list[int] = []
        duration_us_list: list[int] = []
        start_sample_ids: list[int] = []
        end_sample_ids: list[int] = []
        confidences: list[Optional[float]] = []
        parameters_hashes: list[str] = []

        mem_sample_ids: list[int] = []
        mem_event_ids: list[str] = []
        mem_event_types: list[str] = []

        n = len(sample_ids)
        for i in range(n):
            if cancellation and cancellation.is_cancelled():
                from headgaze_v01.api.errors import ErrorCode, HeadGazeError
                raise HeadGazeError(ErrorCode.JOB_CANCELLED, "Vendor event detection job cancelled by user")

            v_raw = vendor_types[i]
            if v_raw is not None:
                v_str = str(v_raw).strip()
                raw_labels_summary[v_str] = raw_labels_summary.get(v_str, 0) + 1
        groups = group_vendor_events(vendor_types, vendor_nums)
        event_seq = 1
        for group in groups:
            start_idx = group.first_index
            end_idx = group.last_index
            e_id = f"evt_vendor_{event_seq:06d}"
            event_seq += 1
            onset = times_us[start_idx]
            offset = times_us[end_idx]
            dur = (offset - onset) if (offset is not None and onset is not None) else 0

            event_ids.append(e_id)
            event_run_ids.append(event_run_id)
            group_blink_sources = {
                str(ais_blink_sources[index] or "")
                for index in group.row_indices
            }
            if group.event_type == "blink" and "valid_closed_state" in group_blink_sources:
                algorithm_ids.append(AIS_CLOSED_BLINK_ALGORITHM_ID)
                event_identity_sources.append(AIS_CLOSED_BLINK_IDENTITY_SOURCE)
            elif group.event_type == "blink" and "explicit_onset_span" in group_blink_sources:
                algorithm_ids.append(AIS_EXPLICIT_BLINK_ALGORITHM_ID)
                event_identity_sources.append(AIS_EXPLICIT_BLINK_IDENTITY_SOURCE)
            else:
                algorithm_ids.append("vendor")
                event_identity_sources.append("vendor-native-event-detector/v1")
            event_type_list.append(group.event_type)
            onset_us_list.append(onset)
            offset_us_list.append(offset)
            duration_us_list.append(max(0, dur))
            start_sample_ids.append(sample_ids[start_idx])
            end_sample_ids.append(sample_ids[end_idx])
            confidences.append(None)
            parameters_hashes.append(param_hash)

            # Keep membership on rows that actually carry this native event
            # identity; the interval may span an Unknown gap.
            for sample_index in group.row_indices:
                mem_sample_ids.append(sample_ids[sample_index])
                mem_event_ids.append(e_id)
                mem_event_types.append(group.event_type)

        events_schema = build_events_schema()
        dict_type = pa.dictionary(pa.int8(), pa.string())

        events_data = [
            pa.array(event_ids, type=pa.string()),
            pa.array(event_run_ids, type=pa.string()),
            pa.array(algorithm_ids, type=pa.string()),
            pa.array(event_type_list, type=dict_type),
            pa.array(onset_us_list, type=pa.int64()),
            pa.array(offset_us_list, type=pa.int64()),
            pa.array(duration_us_list, type=pa.int64()),
            pa.array(start_sample_ids, type=pa.int64()),
            pa.array(end_sample_ids, type=pa.int64()),
            pa.array(confidences, type=pa.float64()),
            pa.array(parameters_hashes, type=pa.string()),
        ]
        events_table = pa.Table.from_arrays(events_data, schema=events_schema)
        if has_ais_blink_lineage and any(ais_blink_sources):
            events_table = events_table.append_column(
                "event_identity_source",
                pa.array(event_identity_sources, type=pa.string()),
            )

        mem_schema = build_sample_membership_schema()
        mem_data = [
            pa.array(mem_sample_ids, type=pa.int64()),
            pa.array(mem_event_ids, type=pa.string()),
            pa.array(mem_event_types, type=dict_type),
        ]
        mem_table = pa.Table.from_arrays(mem_data, schema=mem_schema)

        return EventDetectionResult(
            event_run_id=event_run_id,
            algorithm_id="vendor",
            events_table=events_table,
            membership_table=mem_table,
            parameters_sha256=param_hash,
            event_count=len(event_ids),
            warnings=warnings,
            raw_labels_summary=raw_labels_summary,
        )
