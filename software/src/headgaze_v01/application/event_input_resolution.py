"""Public event-input parsing layer shared by event consumers (Wave 1).

Pure pyarrow + standard library: no Qt, no store/service dependencies, no
algorithm changes.  Every helper returns an explicit availability/diagnostic
state instead of guessing: the caller owns the decision to escalate a
diagnostic into an error.  Nothing here clamps event times, fabricates frames
or silently drops rows.

Vocabulary shared with consumers:

- ``AVAILABLE`` / ``PARTIAL`` / ``ABSENT`` describe whether the event input
  carries video frame-mapping columns (any single :data:`FRAME_MAPPING_COLUMNS`
  entry counts; scene-only mappings are ``PARTIAL``).
- ``no_video_mapping`` means the input has no frame-mapping column at all.
- ``missing_frame`` means a frame-mapping exists but individual rows are
  without a usable frame reference (sample missing from the mapping source or
  null frame values).
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.events.vendor import VendorEventGroup, group_vendor_events

__all__ = [
    "FRAME_MAPPING_ABSENT",
    "FRAME_MAPPING_AVAILABLE",
    "FRAME_MAPPING_COLUMNS",
    "FRAME_MAPPING_PARTIAL",
    "INPUT_ISSUE_INVALID_GAZE",
    "INPUT_ISSUE_MISSING_FRAME",
    "INPUT_ISSUE_NO_VIDEO_MAPPING",
    "MAPPING_SOURCE_CANONICAL_JOIN",
    "MAPPING_SOURCE_LABELED",
    "MAPPING_SOURCE_NONE",
    "NATIVE_VENDOR_EVENT_LABEL_COLUMNS",
    "EventInputDiagnostics",
    "EventInputStructureError",
    "EventRunTables",
    "EventVideoIntersection",
    "NativeVendorEventLabels",
    "build_event_input_diagnostics",
    "compute_event_video_intersection",
    "discover_event_run",
    "load_event_run_tables",
    "read_event_run_schema_version",
    "read_event_run_status",
    "read_native_vendor_event_labels",
    "read_shared_vendor_event_groups",
    "resolve_frame_mapping",
]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Frame-mapping columns written by the import/sync pipelines onto canonical
#: gaze tables.  Any single column is enough to place samples on video frames;
#: scene-only mappings are therefore a valid ``PARTIAL`` state.
FRAME_MAPPING_COLUMNS: tuple[str, ...] = (
    "scene_frame_index",
    "scene_frame_time_us",
    "action_frame_index",
    "action_frame_timestamp_us",
)

FRAME_MAPPING_AVAILABLE = "AVAILABLE"
FRAME_MAPPING_PARTIAL = "PARTIAL"
FRAME_MAPPING_ABSENT = "ABSENT"

MAPPING_SOURCE_LABELED = "labeled"
MAPPING_SOURCE_CANONICAL_JOIN = "canonical_join"
MAPPING_SOURCE_NONE = "none"

#: Shared audit category names (used by fixation input normalization and by
#: :class:`EventInputDiagnostics`).
INPUT_ISSUE_NO_VIDEO_MAPPING = "no_video_mapping"
INPUT_ISSUE_MISSING_FRAME = "missing_frame"
INPUT_ISSUE_INVALID_GAZE = "invalid_gaze"

EVENTS_BASE_DIR = "events"
LEGACY_EVENTS_BASE_DIR = "event_runs"

RUN_MANIFEST_NAME = "run.json"
EVENTS_ARTIFACT = "events.parquet"
MEMBERSHIP_ARTIFACT = "sample_membership.parquet"
LABELED_GAZE_ARTIFACTS: tuple[str, ...] = (
    "gaze_samples_labeled.parquet",
    "gaze_labeled.parquet",
)

_RUN_ARTIFACT_NAMES = frozenset(
    (RUN_MANIFEST_NAME, EVENTS_ARTIFACT, MEMBERSHIP_ARTIFACT, *LABELED_GAZE_ARTIFACTS)
)

#: Default schema_version semantics for run.json files written before the
#: contract unified explicit status/schema_version on the manifest.
EVENT_RUN_SCHEMA_VERSION_V1 = "event_run/v1"
EVENT_RUN_SCHEMA_VERSION_V2 = "event_run/v2"


class EventInputStructureError(RuntimeError):
    """An input table cannot be interpreted unambiguously.

    Raised instead of guessing when, for example, a join key is missing or
    duplicated.  Callers translate this into their own error vocabulary
    (``HeadGazeError`` / ``ExternalSourceBlocked`` / unavailable reason).
    """


# ---------------------------------------------------------------------------
# A.1 run discovery / A.2 tolerant table loading
# ---------------------------------------------------------------------------


def discover_event_run(recording_dir: Path, event_run_id: str | None = None) -> Path | None:
    """Locate one event run directory below ``recording_dir``.

    Scans ``derived/events/evt_*`` and stays compatible with the legacy
    ``derived/event_runs/*`` base directory.  With an explicit
    ``event_run_id`` the matching directory is returned when it holds at least
    one recognizable run artifact; without one, the newest run wins (by
    manifest/directory mtime).  Returns ``None`` when nothing matches so the
    caller can choose the error semantics.
    """

    recording_dir = Path(recording_dir)
    bases = (
        recording_dir / "derived" / EVENTS_BASE_DIR,
        recording_dir / "derived" / LEGACY_EVENTS_BASE_DIR,
    )

    run_id = str(event_run_id or "").strip()
    if run_id:
        for base in bases:
            candidate = base / run_id
            if candidate.is_dir() and _has_run_artifact(candidate):
                return candidate
        return None

    candidates: list[Path] = []
    for base in bases:
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if not child.is_dir() or child.name.startswith("."):
                continue
            # Canonical base directories name runs ``evt_*``; the legacy base
            # may use any directory name.
            if base.name == EVENTS_BASE_DIR and not child.name.startswith("evt_"):
                continue
            if _has_run_artifact(child):
                candidates.append(child)
    if not candidates:
        return None
    return max(candidates, key=_run_sort_key)


def _has_run_artifact(run_dir: Path) -> bool:
    return any((run_dir / name).is_file() for name in _RUN_ARTIFACT_NAMES)


def _run_sort_key(run_dir: Path) -> float:
    manifest = run_dir / RUN_MANIFEST_NAME
    try:
        return manifest.stat().st_mtime_ns if manifest.is_file() else run_dir.stat().st_mtime_ns
    except OSError:
        return 0.0


@dataclass(frozen=True)
class EventRunTables:
    """Tolerantly loaded artifact tables of one event run directory.

    Any table may be ``None``; absent or unreadable artifacts are reported via
    ``missing`` / ``read_errors`` instead of raising, so the caller decides
    whether the gap is fatal.
    """

    run_dir: Path
    events: pa.Table | None = None
    sample_membership: pa.Table | None = None
    labeled_gaze: pa.Table | None = None
    missing: tuple[str, ...] = ()
    read_errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_dir": str(self.run_dir),
            "events_rows": self.events.num_rows if self.events is not None else None,
            "sample_membership_rows": (
                self.sample_membership.num_rows if self.sample_membership is not None else None
            ),
            "labeled_gaze_rows": self.labeled_gaze.num_rows if self.labeled_gaze is not None else None,
            "missing": list(self.missing),
            "read_errors": list(self.read_errors),
        }


def load_event_run_tables(run_dir: Path) -> EventRunTables:
    """Read the three parquet artifacts of one event run directory.

    Legacy run.json shapes do not matter here: only parquet artifacts are
    read.  A missing ``events.parquet`` is recorded in ``missing`` rather than
    raising; an artifact that exists but cannot be parsed is recorded in
    ``read_errors`` (and treated as missing by callers).
    """

    run_dir = Path(run_dir)
    missing: list[str] = []
    read_errors: list[str] = []

    events, events_readable = _read_optional_parquet(run_dir / EVENTS_ARTIFACT)
    if events is None:
        (read_errors if events_readable else missing).append(EVENTS_ARTIFACT)

    membership, membership_readable = _read_optional_parquet(run_dir / MEMBERSHIP_ARTIFACT)
    if membership is None:
        (read_errors if membership_readable else missing).append(MEMBERSHIP_ARTIFACT)

    labeled: pa.Table | None = None
    labeled_name = next(
        (name for name in LABELED_GAZE_ARTIFACTS if (run_dir / name).is_file()),
        None,
    )
    if labeled_name is None:
        # Record the primary artifact name; the alternate name is a legacy alias.
        missing.append(LABELED_GAZE_ARTIFACTS[0])
    else:
        labeled, labeled_readable = _read_optional_parquet(run_dir / labeled_name)
        if labeled is None and labeled_readable:
            read_errors.append(labeled_name)

    return EventRunTables(
        run_dir=run_dir,
        events=events,
        sample_membership=membership,
        labeled_gaze=labeled,
        missing=tuple(missing),
        read_errors=tuple(read_errors),
    )


def _read_optional_parquet(path: Path | None) -> tuple[pa.Table | None, bool]:
    """Read one parquet file; returns ``(table_or_None, file_was_readable)``."""

    if path is None or not path.is_file():
        return None, False
    try:
        return pq.read_table(path), True
    except Exception:  # noqa: BLE001 - tolerant load, caller owns the error
        return None, True


def read_event_run_status(manifest: dict[str, Any]) -> str:
    """Return the explicit run status, defaulting to ``completed`` for legacy
    manifests without a ``status`` field (list/get semantics stay unchanged)."""

    return str(manifest.get("status") or "completed")


def read_event_run_schema_version(manifest: dict[str, Any]) -> str:
    """Return ``event_run/v2`` when the manifest declares it, else ``v1``.

    Manifests written before the contract unification carry neither
    ``status`` nor ``schema_version``; they keep working under v1 semantics.
    """

    return str(manifest.get("schema_version") or EVENT_RUN_SCHEMA_VERSION_V1)


# ---------------------------------------------------------------------------
# Native vendor event label detection (shared by EventService QA and the
# per-recording resource snapshot service)
# ---------------------------------------------------------------------------

#: Canonical gaze columns that identify device-native vendor events.  The
#: event type and native sequence number form the event identity exactly as
#: :func:`headgaze_v01.events.vendor.group_vendor_events` interprets them.
NATIVE_VENDOR_EVENT_LABEL_COLUMNS: tuple[str, ...] = (
    "t_session_us",
    "vendor_event_type",
    "vendor_event_number_raw",
)


@dataclass(frozen=True)
class NativeVendorEventLabels:
    """Bounded native vendor event detection over one canonical gaze table.

    ``table`` holds only the native label columns (plus explicitly requested
    ``extra_columns``); ``groups`` are the device-native event identities
    grouped with the shared vendor grouping semantics.
    """

    table: pa.Table
    groups: tuple[VendorEventGroup, ...]


# Shared, single-flight vendor-event grouping.  The Event page loads native
# events and the native QA summary at the same moment; both used to scan and
# group the identical canonical label columns in parallel workers.  The cache
# below keys on the canonical file's stat signature so one grouping pass is
# reused across those consumers (and later re-selections of the same
# recording) instead of being recomputed per subsystem.
_VENDOR_GROUPS_CACHE_MAX_ENTRIES = 4
_vendor_groups_cache: dict[tuple[str, int, int], tuple[VendorEventGroup, ...]] = {}
_vendor_groups_guard = threading.Lock()
_vendor_groups_locks: dict[str, threading.Lock] = {}


def _vendor_groups_cache_key(gaze_path: Path) -> tuple[str, int, int] | None:
    try:
        stat = gaze_path.stat()
    except OSError:
        return None
    return (str(gaze_path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))


def _vendor_groups_lock(path_key: str) -> threading.Lock:
    with _vendor_groups_guard:
        lock = _vendor_groups_locks.get(path_key)
        if lock is None:
            lock = _vendor_groups_locks[path_key] = threading.Lock()
        return lock


def read_shared_vendor_event_groups(
    gaze_path: Path,
) -> tuple[VendorEventGroup, ...] | None:
    """Return the vendor event grouping for one canonical gaze file version.

    Bounded LRU keyed by the file's ``(resolved path, size, mtime_ns)``
    signature, single-flight per path: concurrent native-event and native-QA
    requests for the same canonical table share one scan + grouping pass.
    Returns ``None`` under the same conditions
    :func:`read_native_vendor_event_labels` does (missing file, unreadable
    schema, or absent native label columns); such outcomes are not cached, so
    a later import is observed immediately.
    """

    gaze_path = Path(gaze_path)
    key = _vendor_groups_cache_key(gaze_path)
    if key is None:
        return None
    with _vendor_groups_guard:
        cached = _vendor_groups_cache.get(key)
        if cached is not None:
            _vendor_groups_cache[key] = _vendor_groups_cache.pop(key)
            return cached
    with _vendor_groups_lock(key[0]):
        with _vendor_groups_guard:
            cached = _vendor_groups_cache.get(key)
            if cached is not None:
                _vendor_groups_cache[key] = _vendor_groups_cache.pop(key)
                return cached
        try:
            schema_names = set(pq.ParquetFile(gaze_path).schema_arrow.names)
        except Exception:  # noqa: BLE001 - tolerant detection, caller owns the error
            return None
        if not {"vendor_event_type", "vendor_event_number_raw"} <= schema_names:
            return None
        label_table = pq.read_table(
            gaze_path, columns=["vendor_event_type", "vendor_event_number_raw"]
        )
        groups = tuple(
            group_vendor_events(
                label_table.column("vendor_event_type").to_pylist(),
                label_table.column("vendor_event_number_raw").to_pylist(),
            )
        )
        with _vendor_groups_guard:
            # Keep one version per path, then hold the overall entry count at
            # the bounded maximum (groups carry per-sample row indices, so a
            # 40-recording project must not accumulate unbounded entries).
            for old_key in tuple(_vendor_groups_cache):
                if old_key[0] == key[0] and old_key != key:
                    _vendor_groups_cache.pop(old_key, None)
            _vendor_groups_cache[key] = groups
            while len(_vendor_groups_cache) > _VENDOR_GROUPS_CACHE_MAX_ENTRIES:
                _vendor_groups_cache.pop(next(iter(_vendor_groups_cache)))
        return groups


def read_native_vendor_event_labels(
    gaze_path: Path,
    *,
    extra_columns: Sequence[str] = (),
) -> NativeVendorEventLabels | None:
    """Read vendor event label columns from canonical gaze and group them.

    The read is bounded: only the native label columns (and ``extra_columns``
    that exist in the schema) are loaded — never the full table.  Returns
    ``None`` when the file is missing, its schema is unreadable, or it lacks
    the native label columns; the caller owns the resulting error semantics.
    A file whose schema passes the column gate but whose data cannot be read
    raises (matching :class:`EventService` detection semantics).  The grouping
    itself goes through :func:`read_shared_vendor_event_groups` so the Event
    and QA consumers reuse one grouping pass per canonical file version.
    """

    gaze_path = Path(gaze_path)
    if not gaze_path.is_file():
        return None
    try:
        schema_names = set(pq.ParquetFile(gaze_path).schema_arrow.names)
    except Exception:  # noqa: BLE001 - tolerant detection, caller owns the error
        return None
    if not set(NATIVE_VENDOR_EVENT_LABEL_COLUMNS) <= schema_names:
        return None
    columns = list(NATIVE_VENDOR_EVENT_LABEL_COLUMNS)
    columns.extend(
        name for name in extra_columns if name in schema_names and name not in columns
    )
    signature_before_read = _vendor_groups_cache_key(gaze_path)
    table = pq.read_table(gaze_path, columns=columns)
    # The shared groups carry positional row indices; trust them only when the
    # file's stat signature survived this read, otherwise regroup from the
    # table just loaded so the returned pair stays self-consistent.
    signature_after_read = _vendor_groups_cache_key(gaze_path)
    groups = (
        read_shared_vendor_event_groups(gaze_path)
        if signature_before_read is not None
        and signature_before_read == signature_after_read
        else None
    )
    if groups is None:
        # Unreachable past the schema gate above unless the file changed
        # between the two reads; regroup from the table just loaded so the
        # returned pair stays self-consistent.
        groups = tuple(
            group_vendor_events(
                table.column("vendor_event_type").to_pylist(),
                table.column("vendor_event_number_raw").to_pylist(),
            )
        )
    return NativeVendorEventLabels(table=table, groups=groups)


# ---------------------------------------------------------------------------
# A.4 frame mapping resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FrameMappingResult:
    """Outcome of frame-mapping resolution for one sample population.

    ``table`` holds ``sample_id`` plus every frame-mapping column that could
    be resolved (``None`` when no column is available at all).  Counts are
    diagnostics; nothing is dropped, clamped or fabricated.
    """

    table: pa.Table | None
    availability: str
    source: str
    present_columns: tuple[str, ...] = ()
    missing_columns: tuple[str, ...] = FRAME_MAPPING_COLUMNS
    missing_sample_count: int = 0
    null_frame_count: int = 0
    row_count: int = 0

    @property
    def no_video_mapping(self) -> bool:
        return self.availability == FRAME_MAPPING_ABSENT

    @property
    def missing_frame(self) -> bool:
        return (
            self.availability != FRAME_MAPPING_ABSENT
            and (bool(self.missing_columns) or self.null_frame_count > 0)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "availability": self.availability,
            "source": self.source,
            "present_columns": list(self.present_columns),
            "missing_columns": list(self.missing_columns),
            "missing_sample_count": self.missing_sample_count,
            "null_frame_count": self.null_frame_count,
            "row_count": self.row_count,
        }


def _sample_id_values(table: pa.Table, role: str) -> list[Any]:
    if "sample_id" not in table.column_names:
        raise EventInputStructureError(
            f"{role} table has no 'sample_id' column; cannot join frame mapping without guessing"
        )
    return table.column("sample_id").to_pylist()


def _require_unique_sample_ids(values: Iterable[Any], role: str) -> None:
    seen: set[Any] = set()
    for value in values:
        if value in seen:
            raise EventInputStructureError(
                f"{role} table contains duplicate sample_id {value!r}; "
                "refusing to guess the frame mapping"
            )
        seen.add(value)


def _frame_column_arrays(
    rows: list[dict[str, Any]],
    columns: Sequence[str],
) -> dict[str, pa.Array]:
    arrays: dict[str, pa.Array] = {}
    for name in columns:
        arrays[name] = pa.array([row.get(name) for row in rows], type=pa.int64())
    return arrays


def resolve_frame_mapping(
    labeled_gaze: pa.Table | None,
    canonical_gaze: pa.Table | None,
    *,
    sample_ids: pa.Array | pa.ChunkedArray | Sequence[Any] | None = None,
) -> FrameMappingResult:
    """Resolve video frame-mapping columns for one sample population.

    Preference order:

    1. Frame columns already present on ``labeled_gaze``.
    2. A one-to-one left join of the remaining columns from
       ``canonical_gaze`` on ``sample_id``.  Duplicate ``sample_id`` values on
       either side raise :class:`EventInputStructureError`; a canonical table
       without ``sample_id`` raises as well (no positional guessing).

    ``sample_ids`` optionally drives the output population (e.g. membership
    sample ids); when omitted the labeled table's rows are used.  Samples
    absent from every mapping source produce null columns and are counted in
    ``missing_sample_count``.  Availability is column-based: ``AVAILABLE``
    when all :data:`FRAME_MAPPING_COLUMNS` resolve, ``PARTIAL`` for a
    non-empty subset (scene-only mappings included), ``ABSENT`` when none do
    (``table`` is ``None``).
    """

    labeled_present: tuple[str, ...] = ()
    canonical_fillable: tuple[str, ...] = ()
    labeled_lookup: dict[Any, dict[str, Any]] | None = None
    canonical_lookup: dict[Any, dict[str, Any]] | None = None

    if labeled_gaze is not None:
        labeled_present = tuple(c for c in FRAME_MAPPING_COLUMNS if c in labeled_gaze.column_names)
        labeled_ids = _sample_id_values(labeled_gaze, "labeled gaze")
        _require_unique_sample_ids(labeled_ids, "labeled gaze")
        labeled_lookup = {
            sample_id: {name: labeled_gaze.column(name)[i].as_py() for name in labeled_present}
            for i, sample_id in enumerate(labeled_ids)
        }

    canonical_names = (
        tuple(c for c in FRAME_MAPPING_COLUMNS if c in canonical_gaze.column_names)
        if canonical_gaze is not None
        else ()
    )

    if sample_ids is not None:
        ids = list(
            sample_ids.to_pylist() if hasattr(sample_ids, "to_pylist") else sample_ids
        )
    elif labeled_lookup is not None:
        ids = list(labeled_lookup.keys())
    else:
        return FrameMappingResult(
            table=None,
            availability=FRAME_MAPPING_ABSENT,
            source=MAPPING_SOURCE_NONE,
            present_columns=(),
            missing_columns=FRAME_MAPPING_COLUMNS,
        )

    if canonical_gaze is not None:
        canonical_fillable = tuple(
            name for name in canonical_names if name not in labeled_present
        )
        if canonical_fillable:
            # A canonical contribution is needed: without the sample_id join
            # key (or with duplicates) guessing is banned and this raises.
            canonical_ids = _sample_id_values(canonical_gaze, "canonical gaze")
            _require_unique_sample_ids(canonical_ids, "canonical gaze")
            canonical_lookup = {
                sample_id: {name: canonical_gaze.column(name)[i].as_py() for name in canonical_fillable}
                for i, sample_id in enumerate(canonical_ids)
            }

    output_columns = tuple(
        dict.fromkeys((*labeled_present, *canonical_fillable))
    )
    if not output_columns:
        # Column absence is its own signal; do not inflate missing-sample counts.
        return FrameMappingResult(
            table=None,
            availability=FRAME_MAPPING_ABSENT,
            source=MAPPING_SOURCE_NONE,
            present_columns=(),
            missing_columns=FRAME_MAPPING_COLUMNS,
            row_count=len(ids),
        )

    rows: list[dict[str, Any]] = []
    missing_sample = 0
    for sample_id in ids:
        row: dict[str, Any] = {"sample_id": sample_id}
        from_labeled = labeled_lookup.get(sample_id) if labeled_lookup is not None else None
        from_canonical = canonical_lookup.get(sample_id) if canonical_lookup is not None else None
        found_any = False
        for name in output_columns:
            value = None
            if from_labeled is not None and name in from_labeled:
                value = from_labeled[name]
            elif from_canonical is not None and name in from_canonical:
                value = from_canonical[name]
            if value is not None:
                found_any = True
            row[name] = value
        if not found_any:
            missing_sample += 1
        rows.append(row)

    null_frame_count = sum(
        1 for row in rows if any(row.get(name) is None for name in output_columns)
    )
    availability = (
        FRAME_MAPPING_AVAILABLE
        if len(output_columns) == len(FRAME_MAPPING_COLUMNS)
        else FRAME_MAPPING_PARTIAL
    )
    source = MAPPING_SOURCE_CANONICAL_JOIN if canonical_fillable else MAPPING_SOURCE_LABELED

    table = pa.table(
        {
            "sample_id": pa.array([row["sample_id"] for row in rows], type=pa.int64()),
            **_frame_column_arrays(rows, output_columns),
        }
    )
    present = tuple(
        name for name in FRAME_MAPPING_COLUMNS if name in output_columns
    )
    return FrameMappingResult(
        table=table,
        availability=availability,
        source=source,
        present_columns=present,
        missing_columns=tuple(
            name for name in FRAME_MAPPING_COLUMNS if name not in output_columns
        ),
        missing_sample_count=missing_sample,
        null_frame_count=null_frame_count,
        row_count=len(rows),
    )


# ---------------------------------------------------------------------------
# A.5 event/video range intersection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EventVideoIntersection:
    """Event-time overlap with the readable video range.

    Onsets/offsets are preserved verbatim (negative onsets included); events
    are only *classified*, never clamped or dropped, and no frame is ever
    synthesized.
    """

    video_range_us: tuple[int, int] | None
    video_range_available: bool
    total_events: int
    inside_count: int = 0
    outside_before_count: int = 0
    outside_after_count: int = 0
    untimeable_count: int = 0
    inside_event_ids: tuple[str, ...] = ()
    outside_before_event_ids: tuple[str, ...] = ()
    outside_after_event_ids: tuple[str, ...] = ()
    untimeable_event_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "video_range_us": list(self.video_range_us) if self.video_range_us else None,
            "video_range_available": self.video_range_available,
            "total_events": self.total_events,
            "inside_count": self.inside_count,
            "outside_before_count": self.outside_before_count,
            "outside_after_count": self.outside_after_count,
            "untimeable_count": self.untimeable_count,
            "outside_before_event_ids": list(self.outside_before_event_ids),
            "outside_after_event_ids": list(self.outside_after_event_ids),
        }


def compute_event_video_intersection(
    events: pa.Table,
    video_range_us: tuple[int, int] | None,
) -> EventVideoIntersection:
    """Classify events against the readable video range.

    An event ``[onset_us, offset_us]`` overlaps the range ``[start, end]``
    when ``onset_us <= end`` and ``offset_us >= start``.  Events entirely
    before the range count as ``outside_before``, entirely after as
    ``outside_after``; rows without usable onset/offset are ``untimeable``.
    ``video_range_us=None`` keeps every timed event inside and reports
    ``video_range_available=False`` instead of inventing a range.
    """

    event_ids: list[str] = (
        events.column("event_id").to_pylist()
        if "event_id" in events.column_names
        else [str(i) for i in range(events.num_rows)]
    )
    onsets = (
        events.column("onset_us").to_pylist()
        if "onset_us" in events.column_names
        else [None] * events.num_rows
    )
    offsets = (
        events.column("offset_us").to_pylist()
        if "offset_us" in events.column_names
        else [None] * events.num_rows
    )

    inside: list[str] = []
    before: list[str] = []
    after: list[str] = []
    untimeable: list[str] = []
    for i, event_id in enumerate(event_ids):
        onset = onsets[i] if i < len(onsets) else None
        offset = offsets[i] if i < len(offsets) else None
        if onset is None or offset is None:
            untimeable.append(str(event_id))
            continue
        if video_range_us is None:
            inside.append(str(event_id))
            continue
        start, end = int(video_range_us[0]), int(video_range_us[1])
        if offset < start:
            before.append(str(event_id))
        elif onset > end:
            after.append(str(event_id))
        else:
            inside.append(str(event_id))

    return EventVideoIntersection(
        video_range_us=video_range_us,
        video_range_available=video_range_us is not None,
        total_events=events.num_rows,
        inside_count=len(inside),
        outside_before_count=len(before),
        outside_after_count=len(after),
        untimeable_count=len(untimeable),
        inside_event_ids=tuple(inside),
        outside_before_event_ids=tuple(before),
        outside_after_event_ids=tuple(after),
        untimeable_event_ids=tuple(untimeable),
    )


# ---------------------------------------------------------------------------
# A.6 unified diagnostics
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EventInputDiagnostics:
    """Serializable diagnostics for one event-input resolution.

    ``no_video_mapping`` / ``missing_frame`` reuse the frame-mapping states;
    coordinate-less or temporally boundless members stay with their existing
    consumer semantics (they are only counted here, never reinterpreted).
    """

    frame_mapping_availability: str
    frame_mapping_source: str
    frame_mapping_present_columns: tuple[str, ...] = ()
    frame_mapping_missing_columns: tuple[str, ...] = FRAME_MAPPING_COLUMNS
    no_video_mapping: bool = False
    missing_frame: bool = False
    missing_sample_count: int = 0
    null_frame_count: int = 0
    video_range_available: bool = False
    events_total: int = 0
    events_inside: int = 0
    events_outside_before: int = 0
    events_outside_after: int = 0
    events_outside_video_total: int = 0
    events_untimeable: int = 0
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "frame_mapping_availability": self.frame_mapping_availability,
            "frame_mapping_source": self.frame_mapping_source,
            "frame_mapping_present_columns": list(self.frame_mapping_present_columns),
            "frame_mapping_missing_columns": list(self.frame_mapping_missing_columns),
            "no_video_mapping": self.no_video_mapping,
            "missing_frame": self.missing_frame,
            "missing_sample_count": self.missing_sample_count,
            "null_frame_count": self.null_frame_count,
            "video_range_available": self.video_range_available,
            "events_total": self.events_total,
            "events_inside": self.events_inside,
            "events_outside_before": self.events_outside_before,
            "events_outside_after": self.events_outside_after,
            "events_outside_video_total": self.events_outside_video_total,
            "events_untimeable": self.events_untimeable,
        }
        if self.details:
            payload["details"] = self.details
        return payload


def build_event_input_diagnostics(
    frame_mapping: FrameMappingResult | None,
    video_intersection: EventVideoIntersection | None = None,
) -> EventInputDiagnostics:
    """Combine the A.4/A.5 results into one serializable diagnostics record."""

    frame_mapping = frame_mapping or FrameMappingResult(
        table=None,
        availability=FRAME_MAPPING_ABSENT,
        source=MAPPING_SOURCE_NONE,
    )
    video_intersection = video_intersection or EventVideoIntersection(
        video_range_us=None,
        video_range_available=False,
        total_events=0,
    )
    return EventInputDiagnostics(
        frame_mapping_availability=frame_mapping.availability,
        frame_mapping_source=frame_mapping.source,
        frame_mapping_present_columns=frame_mapping.present_columns,
        frame_mapping_missing_columns=frame_mapping.missing_columns,
        no_video_mapping=frame_mapping.no_video_mapping,
        missing_frame=frame_mapping.missing_frame,
        missing_sample_count=frame_mapping.missing_sample_count,
        null_frame_count=frame_mapping.null_frame_count,
        video_range_available=video_intersection.video_range_available,
        events_total=video_intersection.total_events,
        events_inside=video_intersection.inside_count,
        events_outside_before=video_intersection.outside_before_count,
        events_outside_after=video_intersection.outside_after_count,
        events_outside_video_total=(
            video_intersection.outside_before_count + video_intersection.outside_after_count
        ),
        events_untimeable=video_intersection.untimeable_count,
        details={
            "frame_mapping": frame_mapping.to_dict(),
            "video_intersection": video_intersection.to_dict(),
        },
    )
