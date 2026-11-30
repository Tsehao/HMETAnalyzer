"""Module-level constants and helpers shared by the statistics_parts mixins.

Moved verbatim from statistics_service.py; re-exported there so existing imports keep working."""

from __future__ import annotations
from collections.abc import Callable, Iterable, Mapping
import math
from typing import Any, Sequence
from headgaze_v01.application.statistics_models import Assignment, RecordingSourceSnapshot
from headgaze_v01.application.statistics_registry import build_metric_registry
from headgaze_v01.application.statistics_interval_index import IntervalIndex


ArtifactLoader = Callable[[RecordingSourceSnapshot], Iterable[Mapping[str, Any]]]


EffectiveMappingLoader = Callable[
    [str, RecordingSourceSnapshot],
    tuple[Mapping[int, Iterable[str]], str] | None,
]


EffectiveFixationAoiLoader = Callable[
    [str, RecordingSourceSnapshot], Mapping[str, str | None] | None
]


# Backward-compatible aliases for callers that imported these names directly.
# The source of truth now lives in ``statistics_registry`` so catalog and
# compiler cannot silently disagree about field names or units.
METRIC_REGISTRY = build_metric_registry()


# Preserve the historical alias contract for the metrics that the current
# cell-summary producer actually emits.  Unavailable definitions stay in the
# canonical registry (with an explicit reason) but are not advertised as
# readable source fields until their producer is implemented.
METRIC_SOURCE_FIELDS: dict[str, str] = {
    item.metric_id: item.source_field
    for item in METRIC_REGISTRY.definitions
    if item.availability and item.output_kind == "scalar"
}


METRIC_UNITS: dict[str, str] = METRIC_REGISTRY.units()


# Empty QC/exclusion artifacts are still schema-bearing deliverables.  These
# conservative field sets are also used when a legacy project has no rows to
# infer a schema from, avoiding the old one-column ``_empty`` Parquet/CSV
# fallback.
QUALITY_REPORT_FIELDS = [
    "recording_id", "selected_source_observation_rows",
    "included_normalized_observation_rows", "excluded_rows",
    "selected_fixation_events", "selected_saccade_events",
    "assigned_fixation_aoi_events", "unassigned_fixation_aoi_events",
    "assigned_saccade_epoch_events", "unassigned_saccade_epoch_events",
    "video_sha256", "event_run_id", "mapping_lineage_revision_id",
    "epoch_revision_id", "validity_excluded_cells", "no_hit_aoi", "multi_hit_aoi",
    "no_hit_epoch", "multi_hit_epoch", "out_of_bounds", "unmapped_factor_rows",
    "ambiguous_rows", "unmapped_transfer_rows", "manual_review_transfer_rows",
    "not_evidence_backed_transfer_rows", "unmapped_event_rows",
    "source_rows_without_frame",
]


EXCLUSION_REPORT_FIELDS = [
    "recording_id", "participant_id", "epoch_label_id", "aoi_id",
    "excluded_rows", "exclusion_reason",
]


UNMAPPED_OBSERVATION_FIELDS = [
    "participant_id", "recording_id", "session_id", "epoch_label_id", "aoi_id",
    "cell_id", "condition_key", "cell_status", "cell_status_reason",
    "aoi_assignment_status", "aoi_missing_reason",
    "excluded_reason", "n_frames", "n_valid_samples", "valid_sample_count",
]


def _cohens_d(left: list[float], right: list[float]) -> float | None:
    if len(left) < 2 or len(right) < 2:
        return None
    left_mean = sum(left) / len(left)
    right_mean = sum(right) / len(right)
    left_var = sum((value - left_mean) ** 2 for value in left) / (len(left) - 1)
    right_var = sum((value - right_mean) ** 2 for value in right) / (len(right) - 1)
    pooled = math.sqrt(((len(left) - 1) * left_var + (len(right) - 1) * right_var) / (len(left) + len(right) - 2))
    return (left_mean - right_mean) / pooled if pooled else 0.0


def _cohens_d_one_sample(values: list[float], null: float) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    sd = math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))
    return (mean - null) / sd if sd else 0.0


def _rank_biserial(left: list[float], right: list[float]) -> float | None:
    if not left or not right:
        return None
    wins = sum(1 for a in left for b in right if a > b)
    losses = sum(1 for a in left for b in right if a < b)
    return (wins - losses) / (len(left) * len(right))


def _correct_p_values(values: list[float], method: str) -> list[float]:
    method = str(method or "NONE").upper()
    if method in {"NONE", "NO_CORRECTION"}:
        return list(values)
    if method in {"BONFERRONI", "BONFERRONI_HOLM"}:
        return [min(1.0, value * len(values)) for value in values]
    if method in {"HOLM", "HOLM_BONFERRONI"}:
        order = sorted(range(len(values)), key=values.__getitem__)
        corrected = [0.0] * len(values)
        running = 0.0
        for rank, index in enumerate(order):
            running = max(running, min(1.0, (len(values) - rank) * values[index]))
            corrected[index] = running
        return corrected
    if method in {"FDR", "FDR_BH", "BENJAMINI_HOCHBERG"}:
        order = sorted(range(len(values)), key=values.__getitem__, reverse=True)
        corrected = [0.0] * len(values)
        running = 1.0
        for rank, index in enumerate(order):
            running = min(running, values[index] * len(values) / max(1, len(values) - rank))
            corrected[index] = min(1.0, running)
        return corrected
    return list(values)


def apply_assignment_policy(
    source_ids: Iterable[str],
    policy: str,
    priority_order: tuple[str, ...] = (),
) -> tuple[Assignment, ...]:
    """Apply one shared overlap policy with auditable, denominator-safe weights.

    EXPAND/ALL_HITS gives each selected source an equal ``1/n`` weight so a
    multi-label frame contributes one total unit. PRIORITY keeps one source and
    EXCLUDE_AMBIGUOUS preserves an excluded audit row.
    """

    values = tuple(dict.fromkeys(str(item) for item in source_ids if str(item)))
    if not values:
        return ()
    if policy in {"EXPAND", "ALL_HITS"}:
        weight = 1.0 / len(values)
        return tuple(
            Assignment(
                source_id=value,
                assignment_policy=policy,
                assignment_count=len(values),
                assignment_weight=weight,
                is_ambiguous=len(values) > 1,
            )
            for value in values
        )
    if policy == "EXCLUDE_AMBIGUOUS" and len(values) > 1:
        return (
            Assignment(
                source_id="",
                assignment_policy=policy,
                assignment_count=len(values),
                assignment_weight=0.0,
                is_ambiguous=True,
                excluded=True,
                exclusion_reason="AMBIGUOUS_OVERLAP",
            ),
        )
    if policy == "PRIORITY":
        if not priority_order or set(values) - set(priority_order):
            raise ValueError("PRIORITY policy requires every overlapping source in priority order")
        selected = min(values, key=priority_order.index)
        return (
            Assignment(
                source_id=selected,
                assignment_policy=policy,
                assignment_count=len(values),
                assignment_weight=1.0,
                is_ambiguous=len(values) > 1,
            ),
        )
    raise ValueError(f"Unsupported assignment policy: {policy}")


def _attach_events_by_time(
    timestamps: Sequence[Any],
    events: Sequence[Mapping[str, Any]],
) -> list[list[Mapping[str, Any]]]:
    """Return, for each timestamp, the events whose frame interval contains it.

    Equivalent to, for each ``timestamp``::

        [event for event in events
         if int(event.get("onset_us") or 0)
            <= int(timestamp)
            <= int(event.get("offset_us") or event.get("onset_us") or 0)]

    with hits kept in the original event order.  ``None`` timestamps yield an
    empty list.  The interval index is built once instead of scanning every
    event for every timestamp.
    """

    attached: list[list[Mapping[str, Any]]] = [[] for _ in timestamps]
    if all(timestamp is None for timestamp in timestamps):
        return attached
    index = IntervalIndex(
        (
            int(event.get("onset_us") or 0),
            int(event.get("offset_us") or event.get("onset_us") or 0),
            position,
        )
        for position, event in enumerate(events)
    )
    for row_number, timestamp in enumerate(timestamps):
        if timestamp is not None:
            attached[row_number] = [events[position] for position in index.query(int(timestamp))]
    return attached
