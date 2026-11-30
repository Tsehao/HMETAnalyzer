"""Vectorized helpers shared by the I-VT detectors.

Per-sample velocity classification is encoded as an int8 array:
``SAMPLE_NONE`` (-1) for unclassified samples, ``SAMPLE_FIXATION`` (0) and
``SAMPLE_SACCADE`` (1). ``collapse_runs`` turns that array into the events and
sample-membership tables without any per-sample Python loop.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from headgaze_v01.application.jobs import CancellationToken
from headgaze_v01.domain.event_schema import build_events_schema, build_sample_membership_schema
from headgaze_v01.events.protocol import EventDetectionResult

SAMPLE_NONE = -1
SAMPLE_FIXATION = 0
SAMPLE_SACCADE = 1

# Number of sample pairs classified per cancellation check.
VELOCITY_CHUNK_SIZE = 100_000

_TYPE_LABELS = np.array(["fixation", "saccade"], dtype=object)
_DICT_TYPE = pa.dictionary(pa.int8(), pa.string())


def valid_mask(column: pa.ChunkedArray) -> np.ndarray:
    """Python-truthiness of a validity column as a bool array (NULL -> False).

    Boolean columns are filled with False. Non-boolean flags (e.g. int8 0/1)
    are truthy when nonzero, matching ``bool(value)`` in the scalar code path.
    """
    if pa.types.is_boolean(column.type):
        return pc.fill_null(column, False).to_numpy().astype(bool)
    nulls = column.is_null().to_numpy().astype(bool)
    truthy = pc.fill_null(column, 0).to_numpy().astype(bool)
    return truthy & ~nulls


def numpy_truthy_mask(column: pa.ChunkedArray) -> np.ndarray:
    """Truthiness as the legacy spatial detector saw it via ``to_numpy()``.

    Boolean columns: NULL -> False. Numeric columns: NULL becomes NaN in
    ``to_numpy()`` and NaN is truthy, so NULL -> True. This quirk is kept on
    purpose so the spatial output stays byte-identical to the old code.
    """
    if pa.types.is_boolean(column.type):
        return pc.fill_null(column, False).to_numpy().astype(bool)
    return column.to_numpy().astype(bool)


def null_mask(column: pa.ChunkedArray) -> np.ndarray:
    return column.is_null().to_numpy().astype(bool)


def raise_if_cancelled(cancellation: Optional[CancellationToken], message: str) -> None:
    if cancellation and cancellation.is_cancelled():
        from headgaze_v01.api.errors import ErrorCode, HeadGazeError

        raise HeadGazeError(ErrorCode.JOB_CANCELLED, message)


def collapse_runs(
    types: np.ndarray,
    times_us: np.ndarray,
    sample_ids: np.ndarray,
    *,
    id_prefix: str,
    algorithm_id: str,
    event_run_id: str,
    param_hash: str,
    min_fix_dur_us: int,
) -> EventDetectionResult:
    """Collapse consecutive equal sample types into events and membership rows.

    ``types`` is int8 with the encoding above; ``times_us`` and ``sample_ids``
    are int64 arrays of the same length. Runs of ``SAMPLE_NONE`` are never
    emitted. Fixations shorter than ``min_fix_dur_us`` are dropped; event
    sequence numbers only advance for emitted events.
    """
    n = int(types.shape[0])
    if n > 0:
        change = np.flatnonzero(types[1:] != types[:-1]) + 1
        starts = np.concatenate((np.zeros(1, dtype=np.int64), change.astype(np.int64)))
        ends = np.concatenate((change.astype(np.int64) - 1, np.array([n - 1], dtype=np.int64)))
    else:
        starts = np.empty(0, dtype=np.int64)
        ends = np.empty(0, dtype=np.int64)

    run_types = types[starts]
    dur = times_us[ends] - times_us[starts]
    emit = (run_types != SAMPLE_NONE) & (
        (run_types != SAMPLE_FIXATION) | (dur >= min_fix_dur_us)
    )
    emitted = np.flatnonzero(emit)
    k = int(emitted.size)

    s_idx = starts[emitted]
    e_idx = ends[emitted]
    e_types = run_types[emitted]
    e_dur = dur[emitted]

    event_ids = np.array([f"{id_prefix}{seq:06d}" for seq in range(1, k + 1)], dtype=object)
    event_type_labels = _TYPE_LABELS[e_types] if k else np.empty(0, dtype=object)

    events_data = [
        pa.array(event_ids, type=pa.string()),
        pa.array([event_run_id] * k, type=pa.string()),
        pa.array([algorithm_id] * k, type=pa.string()),
        pa.array(event_type_labels, type=_DICT_TYPE),
        pa.array(times_us[s_idx], type=pa.int64()),
        pa.array(times_us[e_idx], type=pa.int64()),
        pa.array(np.maximum(e_dur, 0), type=pa.int64()),
        pa.array(sample_ids[s_idx], type=pa.int64()),
        pa.array(sample_ids[e_idx], type=pa.int64()),
        pa.array(np.ones(k, dtype=np.float64), type=pa.float64()),
        pa.array([param_hash] * k, type=pa.string()),
    ]
    events_table = pa.Table.from_arrays(events_data, schema=build_events_schema())

    # Membership: every sample inside an emitted run, in sample order.
    run_event = np.full(starts.size, -1, dtype=np.int64)
    run_event[emitted] = np.arange(k, dtype=np.int64)
    if n > 0:
        run_len = ends - starts + 1
        sample_event = np.repeat(run_event, run_len)
        member_pos = np.flatnonzero(sample_event >= 0)
        member_event = sample_event[member_pos]
    else:
        member_pos = np.empty(0, dtype=np.int64)
        member_event = np.empty(0, dtype=np.int64)

    mem_data = [
        pa.array(sample_ids[member_pos], type=pa.int64()),
        pa.array(event_ids[member_event], type=pa.string()),
        pa.array(
            _TYPE_LABELS[e_types[member_event]] if member_event.size else np.empty(0, dtype=object),
            type=_DICT_TYPE,
        ),
    ]
    mem_table = pa.Table.from_arrays(mem_data, schema=build_sample_membership_schema())

    return EventDetectionResult(
        event_run_id=event_run_id,
        algorithm_id=algorithm_id,
        events_table=events_table,
        membership_table=mem_table,
        parameters_sha256=param_hash,
        event_count=k,
    )
