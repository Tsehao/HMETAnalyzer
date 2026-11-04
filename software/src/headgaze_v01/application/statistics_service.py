"""Source validation and exact-frame dataset materialization for statistics."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import csv
import json
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
from collections import defaultdict
from typing import Any, Optional, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.application.aoi.library_schema import (
    decode_aoi_library_payload,
    read_aoi_library_file,
)
from headgaze_v01.domain.ids import IdKind, new_ulid, validate_id
from headgaze_v01.application.dataset_compiler import DatasetCompiler, LEGACY_FEATURE_METRICS
from headgaze_v01.application.statistics_models import (
    Assignment,
    DatasetExportProfile,
    RecipeValidationStatus,
    RecipeValidationView,
    RecordingSourceSnapshot,
    StatisticsDataset,
    StatisticsDatasetPreviewPage,
    StatisticsDatasetSummary,
    StatisticsDatasetExportOptions,
    StatisticsDatasetExportReceipt,
    StatisticsDatasetRecipe,
    StatisticsDatasetReadiness,
    StatisticsComputationSpec,
    StatisticsResultBundle,
    ValidationFinding,
    ValidationSeverity,
    utc_now_iso,
)
from headgaze_v01.application.statistics_registry import (
    build_metric_registry,
    missing_capabilities,
)
from headgaze_v01.application.statistics_interval_index import IntervalIndex
from headgaze_v01.application.statistics_membership import (
    FixationSpan,
    SectionSpan,
    assign_fixations_to_sections,
    resolve_frame_section,
)
from headgaze_v01.application.statistics_aggregation import aggregate_condition_sections
from headgaze_v01.application.statistics_rtgct import (
    GRAPH_SCHEMA_VERSION as RTGCT_GRAPH_SCHEMA_VERSION,
    build_rtgct_graph_specs,
)
from headgaze_v01.application.statistics_condition_catalog import (
    build_condition_catalog_preview,
)
from headgaze_v01.application.statistics_projection import (
    REPRESENTATION_RECORDING_WIDE,
    allocate_variable_codes as _allocate_variable_codes,
    build_recording_wide_projection,
)
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.infrastructure.statistics_store import StatisticsStore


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


class StatisticsService:
    """Validate saved source snapshots and write project-level datasets."""

    def __init__(
        self,
        store: StatisticsStore,
        artifact_loader: Optional[ArtifactLoader] = None,
        effective_mapping_loader: Optional[EffectiveMappingLoader] = None,
    ) -> None:
        self.store = store
        self.compiler = DatasetCompiler(METRIC_REGISTRY)
        self._artifact_loader = artifact_loader
        self._effective_mapping_loader = effective_mapping_loader
        self._effective_fixation_aoi_loader: Optional[EffectiveFixationAoiLoader] = None
        self._analysis_source_service = None
        # Read-only Epoch V2 store reused for pinned section revisions; the
        # statistics layer never writes Epoch artifacts.
        self._epoch_store = None

    def set_analysis_source_service(self, service) -> None:
        """Install the shared immutable AnalysisSource catalog resolver.

        Statistics is intentionally source-agnostic at the domain level, but
        an external recipe must resolve its explicit source pin through the
        same catalog used by AOI/Epoch.  The engine wires this after service
        construction so test/legacy callers can leave it unset.
        """
        self._analysis_source_service = service

    def set_effective_mapping_loader(
        self,
        loader: Optional[EffectiveMappingLoader],
    ) -> None:
        """Install the authoritative Review snapshot resolver.

        The engine is constructed before infrastructure adapters are wired.
        A setter keeps the application service independent of V01 while still
        allowing the normal adapter to provide the versioned mapping source.
        Tests and legacy integrations can leave this unset and retain the
        existing raw-artifact behavior.
        """
        self._effective_mapping_loader = loader

    def set_effective_fixation_aoi_loader(
        self,
        loader: Optional[EffectiveFixationAoiLoader],
    ) -> None:
        """Install the source-pinned fixation → effective AOI projection."""
        self._effective_fixation_aoi_loader = loader

    def validate_dataset_recipe(self, recipe: StatisticsDatasetRecipe) -> RecipeValidationView:
        findings: list[ValidationFinding] = []
        selected = set(recipe.recording_ids)
        snapshots = {snapshot.recording_id: snapshot for snapshot in recipe.source_snapshots}

        # V2 recipes use metric IDs in ``feature_ids``.  A small set of
        # capability names is accepted for legacy recipes so existing saved
        # projects remain readable while new unknown identifiers are blocked
        # before materialization.
        legacy_features = {
            "gaze",
            "events",
            "fixation",
            "fixations",
            "saccade",
            "aoi_membership",
            "epochs",
            "pupil",
            "vendor_events",
        }
        for feature_id in recipe.feature_ids:
            descriptor = METRIC_REGISTRY.get(feature_id)
            if descriptor is None:
                if feature_id in legacy_features:
                    continue
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="STATISTICS_METRIC_UNAVAILABLE",
                        feature_id=str(feature_id),
                        message=f"Unknown analysis metric or capability '{feature_id}'.",
                        resolution_action="Choose a metric from the backend metric catalog.",
                    )
                )
            elif not descriptor.is_available():
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="STATISTICS_METRIC_UNAVAILABLE",
                        feature_id=descriptor.metric_id,
                        message=descriptor.unavailable_reason or f"Metric '{descriptor.metric_id}' is unavailable.",
                        resolution_action="Choose an available metric or complete its required source feature pass.",
                    )
                )

        # Dataset identity dimensions and aggregation belong to the immutable
        # recipe.  Export target/representation/format are request-time
        # choices and are deliberately *not* validated from the compatibility
        # fields that may still exist on an old recipe JSON.  This prevents a
        # stale saved export preference from changing whether a new dataset
        # can be materialised.
        if recipe.dimensions:
            identity_dimensions = {
                str(item).split(":", 1)[0] for item in recipe.dimensions
            }
            if not identity_dimensions.intersection({"subject", "recording", "session"}):
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="DATASET_DIMENSIONS_INVALID",
                        message="Dataset dimensions must include subject, recording or session identity.",
                        resolution_action="Choose an identity dimension in the dataset builder.",
                    )
                )
        unknown_aggregations = set(recipe.aggregation) - set(recipe.feature_ids)
        if unknown_aggregations:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.WARNING,
                    code="DATASET_AGGREGATION_INVALID",
                    message="Aggregation contains metrics that are not selected: " + ", ".join(sorted(unknown_aggregations)),
                    resolution_action="Choose an aggregation only for selected metrics.",
                )
            )
        if "min_valid_gaze_ratio" in recipe.filters:
            try:
                threshold = float(recipe.filters["min_valid_gaze_ratio"])
            except (TypeError, ValueError):
                threshold = -1.0
            if not 0.0 <= threshold <= 1.0:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="VALIDITY_POLICY_INVALID",
                        message="min_valid_gaze_ratio must be between 0 and 1.",
                        resolution_action="Choose a valid gaze coverage threshold or disable the filter.",
                    )
                )
        # Page9 is an inspection/selection surface for factors saved on the
        # Epoch page.  Custom factor definitions are not a supported R1 data
        # source; keep the model readable for legacy files but block their
        # materialization with an actionable finding.
        for factor in recipe.factor_definitions:
            if str(factor.source_kind).upper() != "EPOCH":
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_SOURCE_NOT_EPOCH",
                        factor_id=factor.factor_id,
                        message="Statistics factors must come from saved Epoch labels.",
                        resolution_action="Create or edit the factor on the Epoch labeling page, then reload Page9.",
                        navigation_target="analysis.epoch_labeling",
                    )
                )
            if not factor.levels:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_LEVELS_REQUIRED",
                        factor_id=factor.factor_id,
                        message="Each Epoch factor must contain at least one saved level.",
                        resolution_action="Create levels on the Epoch labeling page, then reload Page9.",
                        navigation_target="analysis.epoch_labeling",
                    )
                )

        epoch_factor_ids = tuple(
            str(factor.factor_id)
            for factor in recipe.factor_definitions
            if str(factor.source_kind).upper() == "EPOCH" and factor.levels
        )
        if selected != set(snapshots):
            missing = sorted(selected - set(snapshots))
            extra = sorted(set(snapshots) - selected)
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="SOURCE_SNAPSHOT_PER_RECORDING_REQUIRED",
                    message=f"Each selected recording needs one source snapshot (missing={missing}, extra={extra}).",
                    resolution_action="Open the source table and pin each selected recording independently.",
                )
            )

        for recording_id in recipe.recording_ids:
            snapshot = snapshots.get(recording_id)
            if snapshot is None:
                continue
            if recipe.participant_id and snapshot.participant_id != recipe.participant_id:
                # Multi-recording recipes may span several participants; the
                # snapshot keeps the authoritative per-recording identity.  A
                # mismatch is only an error for legacy recipes that still pin
                # one participant at recipe level.
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="PARTICIPANT_SOURCE_MISMATCH",
                        recording_id=recording_id,
                        message="The pinned source snapshot belongs to a different participant.",
                        resolution_action="Re-select the recording from the current participant source table.",
                    )
                )
            findings.extend(
                self._validate_snapshot(
                    snapshot,
                    recipe.project_id,
                    require_aoi_review=(
                        self._recipe_has_aoi_scope(recipe)
                        or self._recipe_selects_rtgct(recipe)
                    ),
                )
            )
            if snapshot.epoch_revision_id is not None:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="EPOCH_V1_RECIPE_UNSUPPORTED",
                        recording_id=recording_id,
                        message=(
                            "This recipe pins a V1 single-label Epoch revision, which is no longer supported."
                        ),
                        resolution_action=(
                            "Open Label Epoch, choose exactly one Factor and one Level for each section, then save and finalize a new recipe."
                        ),
                        navigation_target="analysis.epoch_labeling",
                    )
                )
            v2_revision_id = str(getattr(snapshot, "epoch_v2_revision_id", "") or "")
            v2_status = str(getattr(snapshot, "epoch_v2_revision_status", "") or "").upper()
            if v2_revision_id and v2_status != "FINALIZED":
                # Draft or reopened V2 sections must never enter a dataset
                # silently; the plan requires an explicit FINALIZED gate.
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="EPOCH_V2_REVISION_NOT_FINALIZED",
                        recording_id=recording_id,
                        message=(
                            "The pinned Epoch V2 section revision is "
                            f"{v2_status or 'DRAFT'}; only FINALIZED revisions can be materialized."
                        ),
                        resolution_action=(
                            "Finalize the Epoch sections for this recording, then reload Page9 and revalidate."
                        ),
                        navigation_target="analysis.epoch_labeling",
                    )
                )
            if v2_revision_id:
                # Keep old immutable revisions intact, but do not reinterpret
                # their multi-factor conditions as one analysis row.
                try:
                    pinned_v2_revision = self._load_v2_section_revision(
                        recipe.project_id, snapshot
                    )
                except HeadGazeError:
                    pinned_v2_revision = None
                if pinned_v2_revision is not None:
                    conditions = {
                        str(condition.condition_id): condition
                        for condition in pinned_v2_revision.conditions
                    }
                    legacy_condition_ids = tuple(dict.fromkeys(
                        str(section.condition_id)
                        for section in pinned_v2_revision.sections
                        if len(tuple(
                            getattr(conditions.get(str(section.condition_id)), "assignments", ()) or ()
                        )) != 1
                    ))
                    if legacy_condition_ids:
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="EPOCH_RESELECTION_REQUIRED",
                                recording_id=recording_id,
                                message=(
                                    "The pinned Epoch revision contains historical sections with multiple or missing Factor-Level assignments: "
                                    + ", ".join(legacy_condition_ids)
                                    + ". The original revision is preserved and cannot be used as single-pair statistical input."
                                ),
                                resolution_action=(
                                    "Open Label Epoch and edit each marked interval, explicitly select one Factor and one Level, save the new revision, finalize it, then repin and revalidate the recipe."
                                ),
                                navigation_target="analysis.epoch_labeling",
                            )
                        )
            if epoch_factor_ids and not v2_revision_id:
                for factor_id in epoch_factor_ids:
                    findings.append(
                        ValidationFinding(
                            severity=ValidationSeverity.ERROR,
                            code="EPOCH_V2_REVISION_REQUIRED",
                            recording_id=recording_id,
                            factor_id=factor_id,
                            message="A saved V2 section revision is required for Epoch-driven condition analysis.",
                            resolution_action=(
                                "Explicitly assign every Factor and Level, save V2 sections, finalize the revision, then reload Page9."
                            ),
                            navigation_target="analysis.epoch_labeling",
                        )
                    )
            findings.extend(
                self._validate_pinned_artifacts(
                    recipe.project_id,
                    snapshot,
                    recipe,
                )
            )
            findings.extend(
                self._validate_metric_capabilities(
                    recipe,
                    snapshot,
                )
            )
            if self._recipe_selects_rtgct(recipe) and not self._has_pinned_effective_fixation_assignment(
                recipe.project_id, snapshot
            ):
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="EFFECTIVE_FIXATION_ASSIGNMENT_REQUIRED",
                        recording_id=recording_id,
                        feature_id="aoi_radial_transition_graph",
                        message="Radial Transition Graph requires a verified pinned effective fixation-to-AOI assignment for this source.",
                        resolution_action="Approve and verify the source-pinned fixation AOI assignment, then reload the Statistics source catalog.",
                        navigation_target="analysis.aoi_tracking",
                    )
                )
            if (
                str(recipe.row_identity or "").upper() == "RECORDING_AOI_FACTOR"
                and not str(snapshot.mapping_effective_snapshot_hash or "").strip()
            ):
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.WARNING,
                        code="EFFECTIVE_FIXATION_AOI_ASSIGNMENT_REQUIRED",
                        recording_id=recording_id,
                        message="AOI-grain rows require the source-pinned effective fixation AOI assignment snapshot.",
                        resolution_action="AOI metrics will be exported as MISSING until a source-pinned effective fixation AOI assignment is available.",
                        navigation_target="analysis.aoi_tracking",
                    )
                )

        factor_ids = {factor.factor_id for factor in recipe.factor_definitions}
        for binding in recipe.label_bindings:
            if binding.factor_id not in factor_ids:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_NOT_FOUND",
                        factor_id=binding.factor_id,
                        message=f"Binding references unknown factor '{binding.factor_id}'.",
                        resolution_action="Create the factor before binding labels.",
                    )
                )
            if str(binding.source_kind).upper() != "EPOCH":
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="FACTOR_BINDING_SOURCE_NOT_EPOCH",
                        factor_id=binding.factor_id,
                        message="Factor level bindings must reference saved Epoch labels.",
                        resolution_action="Bind levels to Epoch labels on the Epoch page and reload Page9.",
                        navigation_target="analysis.epoch_labeling",
                    )
                )

        # V2 section conditions carry one Factor-Level assignment. Factor
        # catalog rows remain project-wide; a section is never a cross-product.

        # An AOI-dependent measure cannot be answered by the overall condition
        # mode: that mode deliberately has no AOI identity, so the request is
        # contradictory and must be rejected instead of silently grouping.
        if (
            str(getattr(recipe, "aoi_scope", "") or "").strip().upper()
            == "WHOLE_CONDITION"
            and self._recipe_requires_aoi_metrics(recipe)
        ):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.WARNING,
                    code="AOI_METRIC_REQUIRES_AOI_SCOPE",
                    message=(
                        "An AOI-dependent measure needs the AOI output scope; "
                        "the overall condition mode carries no AOI identity."
                    ),
                    resolution_action=(
                        "Select the AOI output scope and the AOIs to report, or "
                        "remove the AOI-dependent measure."
                    ),
                    navigation_target="analysis.aoi_tracking",
                )
            )

        # Cross-recording design compatibility.  The condition columns come
        # from one design identity, so recordings pinned to different design
        # revisions must be blocked explicitly instead of being concatenated by
        # display name (identical names may be different factors/levels).
        design_revisions = {
            str(getattr(snapshot, "epoch_design_revision_id", "") or "").strip()
            for snapshot in recipe.source_snapshots
            if str(getattr(snapshot, "epoch_design_revision_id", "") or "").strip()
        }
        pinned_design = str(
            getattr(recipe, "epoch_design_revision_id", "") or ""
        ).strip()
        if len(design_revisions) > 1:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_DESIGN_REVISION_MISMATCH",
                    message=(
                        "Selected recordings use different Epoch design revisions: "
                        + ", ".join(sorted(design_revisions))
                        + "."
                    ),
                    resolution_action=(
                        "Re-select recordings that share one confirmed design revision, "
                        "or generate a separate dataset per design."
                    ),
                    navigation_target="analysis.epoch_labeling",
                )
            )
        elif pinned_design and design_revisions and pinned_design not in design_revisions:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_DESIGN_REVISION_MISMATCH",
                    message=(
                        f"The recipe pins Epoch design {pinned_design}, but the selected "
                        "recordings are annotated against "
                        + ", ".join(sorted(design_revisions))
                        + "."
                    ),
                    resolution_action=(
                        "Reload Page9 for the pinned design revision, or update the recipe's "
                        "condition selection to the recordings' design."
                    ),
                    navigation_target="analysis.epoch_labeling",
                )
            )

        valid_policies = {"EXPAND", "ALL_HITS", "PRIORITY", "EXCLUDE_AMBIGUOUS"}
        if recipe.epoch_assignment_policy not in valid_policies:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_POLICY_UNSUPPORTED",
                    message=f"Unsupported Epoch assignment policy: {recipe.epoch_assignment_policy}",
                    resolution_action="Choose EXPAND, PRIORITY, or EXCLUDE_AMBIGUOUS.",
                )
            )
        if recipe.aoi_assignment_policy not in valid_policies:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_POLICY_UNSUPPORTED",
                    message=f"Unsupported AOI assignment policy: {recipe.aoi_assignment_policy}",
                    resolution_action="Choose ALL_HITS, PRIORITY, or EXCLUDE_AMBIGUOUS.",
                )
            )
        epoch_binding_ids = {
            binding.source_id
            for binding in recipe.label_bindings
            if str(binding.source_kind).upper() == "EPOCH"
        }
        if recipe.epoch_assignment_policy == "PRIORITY" and not recipe.epoch_priority_order:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_PRIORITY_ORDER_REQUIRED",
                    message="Epoch PRIORITY requires an explicit order for all overlapping labels.",
                    resolution_action="Set the Epoch priority order in Factor Mapping.",
                )
            )
        elif recipe.epoch_assignment_policy == "PRIORITY" and set(recipe.epoch_priority_order) != epoch_binding_ids:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EPOCH_PRIORITY_ORDER_INCOMPLETE",
                    message="Epoch PRIORITY order must contain each bound Epoch label exactly once.",
                    resolution_action="Update the Epoch priority order to match the saved labels.",
                    navigation_target="analysis.epoch_labeling",
                )
            )
        if recipe.aoi_assignment_policy == "PRIORITY" and not recipe.aoi_priority_order:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_PRIORITY_ORDER_REQUIRED",
                    message="AOI PRIORITY requires an explicit order for all overlapping AOIs.",
                    resolution_action="Set the AOI priority order in Factor Mapping.",
                )
            )
        elif recipe.aoi_assignment_policy == "PRIORITY" and len(set(recipe.aoi_priority_order)) != len(recipe.aoi_priority_order):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_PRIORITY_ORDER_DUPLICATE",
                    message="AOI PRIORITY order must not contain duplicate AOI IDs.",
                    resolution_action="Update the AOI priority order in Factor Mapping.",
                    navigation_target="analysis.aoi_tracking",
                )
            )

        error_count = sum(item.severity == ValidationSeverity.ERROR for item in findings)
        warning_count = sum(item.severity == ValidationSeverity.WARNING for item in findings)
        info_count = sum(item.severity == ValidationSeverity.INFO for item in findings)
        validation = RecipeValidationView(
            validation_id=f"STATVAL_{new_ulid()}",
            recipe_id=recipe.recipe_id,
            recipe_revision_id=recipe.revision_id,
            validated_recipe_sha256=recipe.recipe_sha256,
            status=RecipeValidationStatus.INVALID if error_count else RecipeValidationStatus.VALID,
            findings=tuple(findings),
            error_count=error_count,
            warning_count=warning_count,
            info_count=info_count,
            can_materialize=error_count == 0,
        )
        return self.store.save_validation(recipe.project_id, validation)

    def _validate_snapshot(
        self,
        snapshot: RecordingSourceSnapshot,
        project_id: str = "",
        *,
        require_aoi_review: bool = True,
    ) -> list[ValidationFinding]:
        """Validate one pinned source.

        ``require_aoi_review`` follows the *request*: overall event/condition
        measures legitimately carry no AOI column, so an unfinished AOI review
        must not block them.  Any AOI scope or AOI-dependent measure keeps the
        strict requirement (callers pass ``_recipe_has_aoi_scope(recipe)``).
        """
        findings: list[ValidationFinding] = []
        source_id = str(snapshot.analysis_source_id or "original_scene")
        source_kind = str(snapshot.analysis_source_kind or "original_scene")
        external = source_id != "original_scene"
        resolved_source = None
        if external:
            if source_kind != "synced_external":
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="ANALYSIS_SOURCE_KIND_INVALID",
                        recording_id=snapshot.recording_id,
                        message="An external Statistics snapshot must pin a synced_external source.",
                        resolution_action="Select the READY Sync source for this recording and pin it again.",
                        navigation_target="analysis.sync",
                    )
                )
            if self._analysis_source_service is None:
                findings.append(
                    ValidationFinding(
                        severity=ValidationSeverity.ERROR,
                        code="ANALYSIS_SOURCE_RESOLVER_REQUIRED",
                        recording_id=snapshot.recording_id,
                        message="The selected external source cannot be verified because the AnalysisSource catalog is unavailable.",
                        resolution_action="Reload the project through the V01 engine before validating Statistics.",
                        navigation_target="analysis.sync",
                    )
                )
            else:
                try:
                    resolved_source = self._analysis_source_service.resolve_source(
                        ResolveAnalysisSourceRequest(
                            project_id=str(project_id or ""),
                            recording_id=snapshot.recording_id,
                            source_id=source_id,
                        )
                    )
                except Exception:
                    # A service implementation may require the project ID;
                    # the caller below supplies it through the pinned-artifact
                    # validation path.  Keep this finding deterministic and
                    # avoid any implicit original-source fallback.
                    resolved_source = None
                if resolved_source is None:
                    findings.append(
                        ValidationFinding(
                            severity=ValidationSeverity.ERROR,
                            code="ANALYSIS_SOURCE_NOT_READY",
                            recording_id=snapshot.recording_id,
                            message=f"Analysis source '{source_id}' is unavailable or no longer READY.",
                            resolution_action="Return to Sync, publish a QA-passing source, and pin it again.",
                            navigation_target="analysis.sync",
                        )
                    )
                else:
                    resolved_kind = str(getattr(resolved_source, "kind", "") or "")
                    if (
                        not bool(getattr(resolved_source, "available", False))
                        or resolved_kind != "synced_external"
                    ):
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="ANALYSIS_SOURCE_NOT_READY",
                                recording_id=snapshot.recording_id,
                                message=f"Analysis source '{source_id}' is not a READY synced external source.",
                                resolution_action="Return to Sync, publish a QA-passing source, and pin it again.",
                                navigation_target="analysis.sync",
                            )
                        )
                    source_hash = str(getattr(resolved_source, "video_sha256", "") or "")
                    if source_hash and snapshot.video_sha256 != source_hash:
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="ANALYSIS_SOURCE_PROVENANCE_MISMATCH",
                                recording_id=snapshot.recording_id,
                                message="External source video fingerprint differs from the pinned Statistics snapshot.",
                                resolution_action="Reload the source table and pin the current immutable Sync source.",
                                navigation_target="analysis.sync",
                            )
                        )
                    manifest_sha = str(getattr(resolved_source, "manifest_sha256", "") or "")
                    if not snapshot.analysis_source_manifest_sha256 or (
                        manifest_sha
                        and snapshot.analysis_source_manifest_sha256 != manifest_sha
                    ):
                        findings.append(
                            ValidationFinding(
                                severity=ValidationSeverity.ERROR,
                                code="ANALYSIS_SOURCE_PROVENANCE_MISMATCH",
                                recording_id=snapshot.recording_id,
                                message="External source manifest fingerprint is missing or differs from the pinned snapshot.",
                                resolution_action="Pin the current READY source again so its manifest is immutable.",
                                navigation_target="analysis.sync",
                            )
                        )
                    for field, label in (
                        ("transfer_run_id", "transfer run"),
                        ("alignment_id", "alignment"),
                        ("event_projection_id", "event projection"),
                    ):
                        expected = str(getattr(resolved_source, field, "") or "")
                        pinned = str(getattr(snapshot, f"sync_{field}", "") or "")
                        if not pinned or (expected and pinned != expected):
                            findings.append(
                                ValidationFinding(
                                    severity=ValidationSeverity.ERROR,
                                    code="ANALYSIS_SOURCE_PROVENANCE_MISMATCH",
                                    recording_id=snapshot.recording_id,
                                    message=f"External source {label} ID is missing or differs from the source catalog.",
                                    resolution_action="Pin the complete Sync source bundle again before Statistics.",
                                    navigation_target="analysis.sync",
                                )
                            )

        if (not external and (
            snapshot.event_run_state != "COMPLETED" or not snapshot.event_artifacts_available
        )):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EVENT_RUN_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message=f"Event run '{snapshot.event_run_id}' is not a completed artifact-bearing run.",
                    resolution_action="Select a completed Event run for this recording.",
                    navigation_target="analysis.event_detection",
                )
            )
        elif external and not snapshot.event_run_id:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="EVENT_RUN_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message="An external Statistics snapshot must retain the source Event run identity.",
                    resolution_action="Select a completed Event run before pinning the Sync source.",
                    navigation_target="analysis.event_detection",
                )
            )
        if require_aoi_review and snapshot.mapping_review_enabled and (
            not snapshot.mapping_version_id
            or snapshot.mapping_version_status != "APPROVED"
            or not snapshot.mapping_approved_for_statistics
        ):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="MAPPING_VERSION_APPROVAL_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message="The selected mapping version is not approved for statistics.",
                    resolution_action="Complete AOI Mapping Review and approve one mapping version for statistics.",
                    navigation_target="analysis.aoi_tracking",
                )
            )
        if require_aoi_review and (
            snapshot.mapping_status != "VERIFIED"
            or not snapshot.mapping_verification_id
            or not snapshot.mapping_review_data_hash
        ):
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="AOI_REVIEW_REQUIRED",
                    recording_id=snapshot.recording_id,
                    message="AOI mapping must be VERIFIED with a verification ID and review-data hash.",
                    resolution_action="Complete AOI mapping review and pin the verified lineage.",
                    navigation_target="analysis.aoi_tracking",
                )
            )
        if not snapshot.video_sha256 or snapshot.total_frames < 0:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code="FRAME_PROVENANCE_MISMATCH",
                    recording_id=snapshot.recording_id,
                    message="Video fingerprint and non-negative frame count are required.",
                    resolution_action="Repair recording metadata before analysis.",
                )
            )
        return findings

    def _append_external_mapping_findings(
        self,
        findings: list[ValidationFinding],
        snapshot: RecordingSourceSnapshot,
        mapping_path: Path | None,
        project_id: str,
        finding,
    ) -> None:
        """Validate that an AOI artifact belongs to the selected Sync source.

        A source ID on the recipe alone is insufficient: old flat
        ``derived/aoi/track_state.parquet`` files can still be present after a
        source switch.  External Statistics therefore requires a version
        artifact directory with its own manifest and per-row source pin.
        """
        if mapping_path is None:
            return
        artifact_root = mapping_path.parent
        manifest_path = artifact_root / "manifest.json"
        if not manifest_path.is_file():
            finding(
                "AOI_ARTIFACT_SOURCE_MANIFEST_MISSING",
                "The external AOI mapping artifact has no source manifest.",
                "Re-run AOI Mapping/Review for the selected external source and publish the version again.",
            )
            return
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            payload = None
        if not isinstance(payload, dict):
            finding(
                "AOI_ARTIFACT_SOURCE_MANIFEST_INVALID",
                "The external AOI mapping source manifest is unreadable.",
                "Repair or recreate the source-specific AOI mapping version.",
            )
            return

        expected = {
            "analysis_source_id": str(snapshot.analysis_source_id or ""),
            "analysis_source_kind": "synced_external",
            "source_video_sha256": str(snapshot.video_sha256 or ""),
            "transfer_run_id": str(snapshot.sync_transfer_run_id or ""),
            "alignment_id": str(snapshot.sync_alignment_id or ""),
            "event_projection_id": str(snapshot.sync_event_projection_id or ""),
        }
        for field, value in expected.items():
            actual = str(payload.get(field) or "")
            if not value or actual != value:
                finding(
                    "AOI_ARTIFACT_SOURCE_PROVENANCE_MISMATCH",
                    f"External AOI mapping manifest field '{field}' is missing or does not match the pinned source.",
                    "Re-run AOI Mapping/Review against the selected external source and pin the resulting version.",
                )

        # Both files are required for a complete source-specific mapping
        # snapshot even when the selected metric only reads track_state.
        for filename in ("track_state.parquet", "masks.parquet"):
            candidate = artifact_root / filename
            if not candidate.is_file():
                finding(
                    "AOI_ARTIFACT_MISSING",
                    f"External AOI mapping artifact is missing {filename}.",
                    "Re-run AOI Mapping/Review and publish a complete mapping version.",
                )
                continue
            try:
                fields = set(pq.read_schema(candidate).names)
            except Exception as error:
                finding(
                    "SOURCE_SCHEMA_INVALID",
                    f"The external AOI artifact {filename} cannot be read: {error}",
                    "Repair the source-specific AOI mapping artifact.",
                )
                continue
            required_source_fields = set(expected)
            missing_source_fields = required_source_fields - fields
            if missing_source_fields:
                finding(
                    "AOI_ARTIFACT_SOURCE_PROVENANCE_MISSING",
                    (
                        f"External AOI artifact {filename} is missing source provenance columns: "
                        + ", ".join(sorted(missing_source_fields))
                    ),
                    "Re-run AOI Mapping/Review with the source-aware backend.",
                )
                continue
            try:
                source_rows = pq.read_table(
                    candidate,
                    columns=sorted(required_source_fields),
                ).to_pylist()
            except Exception as error:
                finding(
                    "SOURCE_SCHEMA_INVALID",
                    f"The external AOI artifact {filename} source provenance cannot be read: {error}",
                    "Repair the source-specific AOI mapping artifact.",
                )
                continue
            for field, expected_value in expected.items():
                values = {
                    str(row.get(field) or "")
                    for row in source_rows
                    if str(row.get(field) or "")
                }
                if values and values != {expected_value}:
                    finding(
                        "AOI_ARTIFACT_SOURCE_PROVENANCE_MISMATCH",
                        f"External AOI artifact {filename} contains a mismatched '{field}' value.",
                        "Recreate the AOI mapping version for the selected external source.",
                    )

    def _validate_pinned_artifacts(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        recipe: StatisticsDatasetRecipe | None = None,
    ) -> list[ValidationFinding]:
        """Validate physical schemas only when the recording is materialized.

        Unit/contract fixtures often use an injected ``artifact_loader`` and
        intentionally do not create a recording directory.  In that mode the
        snapshot-level checks above remain authoritative.  For a real project
        directory, however, validation must fail before materialization when a
        pinned artifact or its minimum schema has disappeared.
        """

        root = self.store.filesystem_store.projects_dir() / str(project_id) / "recordings"
        recording_dir = root / str(snapshot.recording_id)
        if not recording_dir.exists():
            return []
        findings: list[ValidationFinding] = []

        def finding(code: str, message: str, action: str) -> None:
            findings.append(
                ValidationFinding(
                    severity=ValidationSeverity.ERROR,
                    code=code,
                    recording_id=snapshot.recording_id,
                    message=message,
                    resolution_action=action,
                )
            )

        external = str(snapshot.analysis_source_id or "original_scene") != "original_scene"
        if external:
            source = self._resolve_analysis_source(project_id, snapshot)
            if source is None or not bool(getattr(source, "available", False)):
                finding(
                    "ANALYSIS_SOURCE_NOT_READY",
                    f"The pinned external source '{snapshot.analysis_source_id}' is unavailable.",
                    "Return to Sync, publish a QA-passing source, and pin it again.",
                )
            else:
                source_artifacts = dict(getattr(source, "artifact_paths", {}) or {})
                for key, label in (
                    ("fixation_transfer_csv", "fixation transfer"),
                    ("event_time_projection_csv", "event projection"),
                ):
                    path = Path(str(source_artifacts.get(key) or ""))
                    if not path.is_file():
                        finding(
                            "ANALYSIS_SOURCE_ARTIFACT_MISSING",
                            f"The external source {label} artifact is missing.",
                            "Re-run Sync and publish a complete immutable source bundle.",
                        )
                video_path = Path(str(getattr(source, "video_path", "") or ""))
                if not video_path.is_file():
                    finding(
                        "ANALYSIS_SOURCE_ARTIFACT_MISSING",
                        "The external source video artifact is missing.",
                        "Repair the Sync source bundle or select another READY source.",
                    )
        else:
            gaze_path = recording_dir / "gaze_samples.parquet"
            if not gaze_path.exists():
                finding(
                    "GAZE_ARTIFACT_MISSING",
                    "The pinned recording has no canonical gaze_samples.parquet artifact.",
                    "Re-import or repair the recording before building the dataset.",
                )
            else:
                try:
                    gaze_fields = set(pq.read_schema(gaze_path).names)
                except Exception as error:
                    finding(
                        "SOURCE_SCHEMA_INVALID",
                        f"The canonical gaze artifact cannot be read: {error}",
                        "Repair the gaze artifact or select another recording.",
                    )
                else:
                    missing_fields = {"scene_frame_index", "gaze_valid"} - gaze_fields
                    if missing_fields:
                        finding(
                            "SOURCE_SCHEMA_INVALID",
                            "Canonical gaze schema is missing: " + ", ".join(sorted(missing_fields)),
                            "Re-import the recording with the V01 canonical gaze schema.",
                        )

            event_paths = (
                recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet",
                recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet",
            )
            event_path = next((path for path in event_paths if path.exists()), None)
            if event_path is None:
                finding(
                    "EVENT_ARTIFACT_MISSING",
                    f"Pinned Event run '{snapshot.event_run_id}' has no events.parquet artifact.",
                    "Select a completed Event run and pin it again.",
                )
            else:
                try:
                    event_fields = set(pq.read_schema(event_path).names)
                except Exception as error:
                    finding(
                        "SOURCE_SCHEMA_INVALID",
                        f"The pinned Event artifact cannot be read: {error}",
                        "Repair the Event artifact or select another completed run.",
                    )
                else:
                    missing_fields = {"event_id", "event_type"} - event_fields
                    if missing_fields:
                        finding(
                            "SOURCE_SCHEMA_INVALID",
                            "Pinned Event schema is missing: " + ", ".join(sorted(missing_fields)),
                            "Regenerate the Event artifact with event_id and event_type columns.",
                        )

        if snapshot.mapping_status == "VERIFIED":
            mapping_path: Path | None = None
            if external and not snapshot.mapping_artifact_ref:
                finding(
                    "AOI_ARTIFACT_SOURCE_PIN_REQUIRED",
                    "External Statistics requires an explicitly source-pinned AOI mapping artifact.",
                    "Run AOI Define/Mapping for the selected external source, approve its version, and pin it again.",
                )
            try:
                if not (external and not snapshot.mapping_artifact_ref):
                    for filename in ("masks.parquet", "track_state.parquet"):
                        candidate = self._mapping_artifact_file(project_id, snapshot, filename)
                        if candidate.exists():
                            mapping_path = candidate
                            break
            except HeadGazeError:
                mapping_path = None
            if mapping_path is None:
                finding(
                    "AOI_ARTIFACT_MISSING",
                    "The verified AOI mapping artifact referenced by the recipe is missing.",
                    "Reopen AOI Review, approve a mapping version, and pin it again.",
                )
            else:
                try:
                    mapping_fields = set(pq.read_schema(mapping_path).names)
                except Exception as error:
                    finding(
                        "SOURCE_SCHEMA_INVALID",
                        f"The pinned AOI mapping artifact cannot be read: {error}",
                        "Repair the mapping artifact or select another approved version.",
                    )
                else:
                    required = {"frame_idx", "aoi_id"}
                    missing_fields = required - mapping_fields
                    if missing_fields:
                        finding(
                            "SOURCE_SCHEMA_INVALID",
                            "Pinned AOI mapping schema is missing: " + ", ".join(sorted(missing_fields)),
                            "Regenerate the AOI mapping artifact with frame_idx and aoi_id columns.",
                        )
                    if snapshot.mapping_review_data_hash:
                        digest = self._sha256_file(mapping_path)
                        if digest != snapshot.mapping_review_data_hash:
                            finding(
                                "MAPPING_ARTIFACT_CHANGED",
                                "The reviewed AOI mapping artifact changed after the recipe was pinned.",
                                "Pin the current approved mapping version and validate again.",
                            )
                    if external:
                        self._append_external_mapping_findings(
                            findings,
                            snapshot,
                            mapping_path,
                            project_id,
                            finding,
                        )
                    if recipe is not None and any(
                        "aoi_membership" in descriptor.required_features
                        for descriptor in self.compiler.selected_metrics(recipe.feature_ids)
                    ) and "aoi_id" in mapping_fields:
                        try:
                            mapping_ids = {
                                str(item.get("aoi_id") or "").strip().upper()
                                for item in pq.read_table(mapping_path, columns=["aoi_id"]).to_pylist()
                                if str(item.get("aoi_id") or "").strip()
                            }
                        except Exception:
                            mapping_ids = set()
                        if not mapping_ids or mapping_ids.issubset({"UNMAPPED", "N/A", "NA"}):
                            findings.append(
                                ValidationFinding(
                                    severity=ValidationSeverity.WARNING,
                                    code="AOI_MAPPING_NO_ASSIGNED_CELLS",
                                    recording_id=snapshot.recording_id,
                                    message="The pinned AOI mapping contains no usable AOI IDs for an AOI-dependent metric.",
                                    resolution_action="Review the AOI mapping snapshot or choose a non-AOI metric.",
                                    navigation_target="analysis.aoi_tracking",
                                )
                            )

        return findings

    def _validate_metric_capabilities(
        self,
        recipe: StatisticsDatasetRecipe,
        snapshot: RecordingSourceSnapshot,
    ) -> list[ValidationFinding]:
        """Check metric input capabilities against the selected recording."""

        capabilities = self._physical_source_capabilities(recipe.project_id, snapshot)
        if capabilities is None:
            return []
        findings: list[ValidationFinding] = []
        metric_ids: list[str] = []
        for feature_id in recipe.feature_ids:
            identifier = str(feature_id).strip()
            if METRIC_REGISTRY.get(identifier) is not None:
                metric_ids.append(identifier)
            else:
                metric_ids.extend(LEGACY_FEATURE_METRICS.get(identifier, ()))
        for metric_id in dict.fromkeys(metric_ids):
            descriptor = METRIC_REGISTRY.get(metric_id)
            if descriptor is None or not descriptor.is_available():
                continue
            missing = missing_capabilities(descriptor.required_features, capabilities)
            if missing:
                is_figure = descriptor.output_kind == "figure"
                findings.append(
                    ValidationFinding(
                        severity=(ValidationSeverity.ERROR if is_figure else ValidationSeverity.WARNING),
                        code=("FIGURE_CAPABILITY_REQUIRED" if is_figure else "STATISTICS_CAPABILITY_MISSING"),
                        recording_id=snapshot.recording_id,
                        feature_id=metric_id,
                        message=(
                            f"Metric '{metric_id}' requires source capabilities: "
                            + ", ".join(missing)
                        ),
                        resolution_action=(
                            "Pin a verified effective fixation-to-AOI Mapping/Review for this source before selecting the graph."
                            if is_figure
                            else "The selected metric will be exported with an explicit MISSING status for unavailable source inputs."
                        ),
                    )
                )
        return findings

    def _resolve_analysis_source(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ):
        """Resolve an explicit source without ever falling back to original."""
        source_id = str(snapshot.analysis_source_id or "original_scene")
        if source_id == "original_scene" or self._analysis_source_service is None:
            return None
        try:
            return self._analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=str(project_id or ""),
                    recording_id=snapshot.recording_id,
                    source_id=source_id,
                )
            )
        except Exception:
            return None

    def _physical_source_capabilities(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> set[str] | None:
        root = self.store.filesystem_store.projects_dir() / str(project_id) / "recordings"
        recording_dir = root / str(snapshot.recording_id)
        if not recording_dir.exists():
            return None
        external = str(snapshot.analysis_source_id or "original_scene") != "original_scene"
        if external:
            capabilities: set[str] = set()
            source = self._resolve_analysis_source(project_id, snapshot)
            if source is None or not bool(getattr(source, "available", False)):
                return capabilities
            try:
                transfer_rows = tuple(
                    self._analysis_source_service.fixation_transfer_rows(
                        project_id,
                        snapshot.recording_id,
                        snapshot.analysis_source_id,
                    )
                )
            except Exception:
                transfer_rows = ()
            # Capability describes the presence of the canonical source
            # reader, not whether its QA verdict is currently positive.  A
            # transfer row marked UNMAPPED (or requiring manual review) is
            # still a source observation and must remain available to
            # Statistics for diagnostics/audit.
            if transfer_rows:
                capabilities.add("gaze")
                capabilities.add("events")  # fixation transfer is event-scoped
            try:
                projection_rows = tuple(
                    self._analysis_source_service.event_time_projection_rows(
                        project_id,
                        snapshot.recording_id,
                        snapshot.analysis_source_id,
                    )
                )
            except Exception:
                projection_rows = ()
            # Do not make event capability depend on projection_status.  The
            # canonical projection reader intentionally returns unprojected
            # rows with their stable event IDs for downstream QC.
            if projection_rows:
                capabilities.add("events")

            mapping_path = None
            if snapshot.mapping_artifact_ref:
                try:
                    mapping_path = self._mapping_artifact_file(
                        project_id, snapshot, "track_state.parquet"
                    )
                except HeadGazeError:
                    mapping_path = None
            if mapping_path is not None and mapping_path.exists():
                try:
                    rows = pq.read_table(
                        mapping_path,
                        columns=["analysis_source_id", "state", "aoi_id"],
                    ).to_pylist()
                except Exception:
                    rows = []
                if rows and all(
                    str(row.get("analysis_source_id") or "") == snapshot.analysis_source_id
                    for row in rows
                ):
                    capabilities.add("aoi_membership")
            if self._has_pinned_effective_fixation_assignment(project_id, snapshot):
                capabilities.add("effective_fixation_assignment")
                capabilities.add("fixations")
            if snapshot.epoch_v2_revision_id:
                capabilities.add("epochs")
            return capabilities
        capabilities: set[str] = set()
        if snapshot.epoch_v2_revision_id:
            capabilities.add("epochs")
        gaze_path = recording_dir / "gaze_samples.parquet"
        if gaze_path.exists():
            capabilities.add("gaze")
            try:
                fields = set(pq.read_schema(gaze_path).names)
            except Exception:
                fields = set()
            if {"left_pupil_size_mm", "right_pupil_size_mm"} & fields:
                capabilities.add("pupil")
        event_paths = (
            recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet",
            recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet",
        )
        if any(path.exists() for path in event_paths):
            capabilities.add("events")
        try:
            mapping_path = self._mapping_artifact_file(project_id, snapshot, "track_state.parquet")
        except HeadGazeError:
            mapping_path = recording_dir / "derived" / "aoi" / "track_state.parquet"
        if mapping_path.exists() and snapshot.mapping_status == "VERIFIED":
            capabilities.add("aoi_membership")
        if self._has_pinned_effective_fixation_assignment(project_id, snapshot):
            capabilities.add("effective_fixation_assignment")
            capabilities.add("fixations")
        return capabilities

    def materialize_dataset(
        self,
        recipe: StatisticsDatasetRecipe,
        validation_id: str,
        cancellation: Any = None,
    ) -> StatisticsDataset:
        validation = self.store.load_validation(recipe.project_id, validation_id)
        current_recipe_hash = recipe.compute_recipe_sha256()
        if (
            validation.recipe_id != recipe.recipe_id
            or validation.recipe_revision_id != recipe.revision_id
            or validation.validated_recipe_sha256 != current_recipe_hash
            or recipe.recipe_sha256 != current_recipe_hash
            or validation.status != RecipeValidationStatus.VALID
            or not validation.can_materialize
        ):
            raise HeadGazeError(
                ErrorCode.STATISTICS_VALIDATION_STALE,
                "Recipe validation is stale or invalid; validate the saved recipe again.",
            )

        dataset_id = f"STATDATA_{new_ulid()}"
        if self._recipe_selects_rtgct(recipe) and any(
            not self._has_pinned_effective_fixation_assignment(recipe.project_id, snapshot)
            for snapshot in recipe.source_snapshots
        ):
            raise HeadGazeError(
                ErrorCode.STATISTICS_VALIDATION_STALE,
                "The selected RTGCT source no longer resolves its pinned effective fixation-to-AOI assignment.",
            )
        staging = self.store.begin_dataset(recipe.project_id, recipe.recipe_id, recipe.revision_id)
        try:
            rows: list[dict[str, Any]] = []
            # A figure request needs fixation-level AOI identity even when the
            # user's ordinary table is WHOLE_CONDITION.  Keep this projection
            # separate so it cannot change scalar row grain or canonical
            # numeric outputs.
            rtgct_rows: list[dict[str, Any]] = []
            rtgct_recipe = (
                recipe.model_copy(update={"aoi_scope": "EFFECTIVE_FIXATION_AOI"})
                if self._recipe_selects_rtgct(recipe)
                else None
            )
            quality: list[dict[str, Any]] = []
            v2_memberships: dict[str, dict[str, Any]] = {}
            for index, snapshot in enumerate(recipe.source_snapshots):
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics materialization was cancelled.")
                source_rows = (
                    list(self._artifact_loader(snapshot))
                    if self._artifact_loader
                    else self._load_default_source_rows(recipe.project_id, snapshot)
                )
                if (
                    self._effective_fixation_aoi_loader is not None
                    and self._recipe_needs_effective_fixation_assignments(recipe)
                ):
                    self._attach_effective_fixation_aoi_assignments(
                        recipe.project_id, snapshot, source_rows
                    )
                v2_membership = self._apply_v2_section_membership(
                    recipe.project_id, snapshot, source_rows
                )
                if v2_membership is not None:
                    v2_memberships[snapshot.recording_id] = v2_membership
                if (
                    self._artifact_loader is None
                    or str(snapshot.analysis_source_id or "original_scene") != "original_scene"
                ):
                    self._assert_pinned_artifacts(recipe.project_id, snapshot)
                source_quality = self._quality_counts(snapshot, source_rows, recipe)
                normalized, excluded = self._normalize_rows(recipe, snapshot, source_rows)
                rows.extend(normalized)
                if rtgct_recipe is not None:
                    graph_rows, _graph_excluded = self._normalize_rows(
                        rtgct_recipe, snapshot, source_rows
                    )
                    rtgct_rows.extend(graph_rows)
                quality.append(
                    {
                        "recording_id": snapshot.recording_id,
                        # ``source_rows`` are frame-expanded source
                        # observations, not fixation/event counts.
                        "selected_source_observation_rows": len(source_rows),
                        "included_normalized_observation_rows": len(normalized),
                        "video_sha256": snapshot.video_sha256,
                        "event_run_id": snapshot.event_run_id,
                        "mapping_lineage_revision_id": snapshot.mapping_lineage_revision_id,
                        "epoch_revision_id": snapshot.epoch_revision_id,
                        **source_quality,
                        **(
                            {
                                "epoch_v2_revision_id": v2_membership.get("revision_id"),
                                "epoch_design_revision_id": v2_membership.get("design_revision_id"),
                                "v2_assigned_fixations": v2_membership.get("assigned_fixations"),
                                "v2_unassigned_fixations": v2_membership.get("unassigned_fixations"),
                                "assigned_fixation_epoch_events": v2_membership.get("assigned_fixations"),
                                "unassigned_fixation_epoch_events": v2_membership.get("unassigned_fixations"),
                                "assigned_saccade_epoch_events": v2_membership.get("assigned_saccades"),
                                "unassigned_saccade_epoch_events": v2_membership.get("unassigned_saccades"),
                            }
                            if v2_membership is not None
                            else {}
                        ),
                        "excluded_rows": excluded,
                    }
                )

            include_recording = self._recipe_includes_recording(recipe)
            include_session = self._recipe_includes_session(recipe)
            has_aoi_scope = self._recipe_has_aoi_scope(recipe)
            target_aois = self._recipe_target_aois(recipe, rows) if has_aoi_scope else None
            if any(row.get("section_id") for row in rows):
                # Epoch V2 rows aggregate section-first: per-section facts are
                # pooled per recording × condition instead of averaging
                # per-section means.
                cell_summaries = self._apply_validity_policy(
                    aggregate_condition_sections(
                        rows,
                        include_recording=include_recording,
                        include_session=include_session,
                        # The AOI dimension exists only when the request asks
                        # for it; overall condition statistics never split (or
                        # drop) rows because of AOI attribution or overlap.
                        include_aoi=has_aoi_scope,
                    ),
                    recipe,
                )
            else:
                cell_summaries = self._apply_validity_policy(
                    self._cell_summaries(
                        rows,
                        include_recording=include_recording,
                        include_session=include_session,
                        include_aoi=has_aoi_scope,
                    ),
                    recipe,
                )
            if has_aoi_scope and target_aois:
                cell_summaries = self._ensure_zero_hit_aoi_cells(
                    cell_summaries,
                    recipe=recipe,
                    target_aois=target_aois,
                )
            # A finalized V2 design is a complete Factor-Level pair catalog.
            # Keep a deterministic missing cell for a defined pair that has no
            # observed section in one recording, instead of silently dropping
            # that factor/level combination from the exported dataset.
            cell_summaries = self._ensure_v2_condition_cells(
                cell_summaries,
                recipe=recipe,
                snapshots=recipe.source_snapshots,
                v2_memberships=v2_memberships,
            )
            rtgct_sidecar: dict[str, Any] | None = None
            if self._recipe_selects_rtgct(recipe):
                if any(row.get("section_id") for row in rtgct_rows):
                    rtgct_summaries = self._apply_validity_policy(
                        aggregate_condition_sections(
                            rtgct_rows,
                            # A graph is always source-local, even when the
                            # ordinary scalar table intentionally pools
                            # repeated recordings at participant level.
                            include_recording=True,
                            include_session=include_session,
                            include_aoi=True,
                        ),
                        recipe,
                    )
                else:
                    rtgct_summaries = self._apply_validity_policy(
                        self._cell_summaries(
                            rtgct_rows,
                            include_recording=True,
                            include_session=include_session,
                            include_aoi=True,
                        ),
                        recipe,
                    )
                # Keep a condition visible as an explicit empty graph when a
                # finalized V2 condition has no observed AOI fixation rows.
                selected_condition_ids = {
                    str(item) for item in recipe.epoch_condition_ids if str(item)
                }
                snapshot_by_recording = {
                    str(item.recording_id): item for item in recipe.source_snapshots
                }
                placeholder_key_fields = ["recording_id", "condition_id"]
                if include_session:
                    placeholder_key_fields.append("session_id")
                placeholder_key_fields.extend(
                    f"factor_{factor.factor_id}" for factor in recipe.factor_definitions
                )
                existing_graph_groups = {
                    tuple(row.get(name) for name in placeholder_key_fields)
                    for row in rtgct_summaries
                }
                for recording_id, membership in v2_memberships.items():
                    snapshot = snapshot_by_recording.get(str(recording_id))
                    if snapshot is None:
                        continue
                    for condition_id, assignments in dict(
                        membership.get("condition_assignments") or {}
                    ).items():
                        condition_key = str(condition_id)
                        if selected_condition_ids and condition_key not in selected_condition_ids:
                            continue
                        placeholder = {
                            "participant_id": str(snapshot.participant_id or ""),
                            "recording_id": str(snapshot.recording_id),
                            "session_id": (
                                str(snapshot.session_id or snapshot.recording_id)
                                if include_session else None
                            ),
                            "condition_id": condition_key,
                            "epoch_label_id": condition_key,
                            "condition_display_name": str(
                                dict(membership.get("condition_names") or {}).get(condition_key)
                                or condition_key
                            ),
                            "aoi_id": None,
                        }
                        for factor_id, level_id in tuple(assignments or ()):
                            placeholder[f"factor_{factor_id}"] = str(level_id)
                        placeholder_key = tuple(
                            placeholder.get(name) for name in placeholder_key_fields
                        )
                        if placeholder_key in existing_graph_groups:
                            continue
                        rtgct_summaries.append(placeholder)
                        existing_graph_groups.add(placeholder_key)

                aoi_styles, aoi_style_provenance = self._load_aoi_styles(recipe.project_id)
                source_lineage_by_recording = {
                    str(snapshot.recording_id): {
                        "analysis_source_id": str(snapshot.analysis_source_id or "original_scene"),
                        "analysis_source_kind": str(snapshot.analysis_source_kind or "original_scene"),
                        "event_run_id": str(snapshot.event_run_id or ""),
                        "mapping_version_id": str(snapshot.mapping_version_id or ""),
                        "mapping_verification_id": str(snapshot.mapping_verification_id or ""),
                        "mapping_effective_snapshot_hash": str(snapshot.mapping_effective_snapshot_hash or ""),
                        "epoch_v2_revision_id": str(snapshot.epoch_v2_revision_id or ""),
                    }
                    for snapshot in recipe.source_snapshots
                }
                factor_display_names: dict[str, dict[str, str]] = {}
                for factor in recipe.factor_definitions:
                    factor_id = str(factor.factor_id)
                    factor_display_names[factor_id] = {"name": str(factor.display_name or factor_id)}
                    factor_display_names[factor_id].update({
                        str(level.level_id): str(level.display_name or level.level_id)
                        for level in factor.levels
                    })
                graph_specs = build_rtgct_graph_specs(
                    rtgct_summaries,
                    dataset_id=dataset_id,
                    recipe_id=recipe.recipe_id,
                    recipe_revision_id=recipe.revision_id,
                    group_fields=(
                        "participant_id", "recording_id", "condition_id",
                        *( ("session_id",) if include_session else () ),
                        *(f"factor_{factor.factor_id}" for factor in recipe.factor_definitions),
                    ),
                    aoi_styles=aoi_styles,
                    source_lineage_by_recording=source_lineage_by_recording,
                    metric_version="1.0.0",
                    recipe_context={
                        "filters": recipe.filters,
                        "selected_aoi_ids": list(recipe.selected_aoi_ids),
                        "epoch_condition_ids": list(recipe.epoch_condition_ids),
                        "membership_policy": recipe.membership_policy,
                        "aoi_assignment_policy": recipe.aoi_assignment_policy,
                        "validity_policy_id": recipe.validity_policy_id,
                        "aoi_style_provenance": aoi_style_provenance,
                    },
                    factor_display_names=factor_display_names,
                )
                rtgct_sidecar = {
                    "schema_version": "rtgct-sidecar/v1",
                    "graph_schema_version": RTGCT_GRAPH_SCHEMA_VERSION,
                    "dataset_id": dataset_id,
                    "recipe_id": recipe.recipe_id,
                    "recipe_revision_id": recipe.revision_id,
                    "aoi_style_provenance": aoi_style_provenance,
                    "graphs": graph_specs,
                }
            validity_excluded_by_recording: dict[str, int] = defaultdict(int)
            for summary in cell_summaries:
                if summary.get("exclusion_reason"):
                    validity_excluded_by_recording[str(summary.get("recording_id") or "")] += 1
            for item in quality:
                item["validity_excluded_cells"] = validity_excluded_by_recording.get(
                    str(item.get("recording_id") or ""),
                    0,
                )
            analysis_long = self.compiler.build_analysis_long_rows(
                dataset_id=dataset_id,
                recipe_id=recipe.recipe_id,
                recipe_revision_id=recipe.revision_id,
                analysis_schema_hash=recipe.analysis_schema_hash,
                feature_ids=recipe.feature_ids,
                cell_summaries=cell_summaries,
                factor_definitions=recipe.factor_definitions,
                source_snapshots=recipe.source_snapshots,
                validity_policy_id=recipe.validity_policy_id,
                project_id=recipe.project_id,
            )
            # New Page9 recipes carry explicit dimensions.  Their primary
            # artifact is the canonical cell table; the v2 Long rows remain
            # alongside it so older readers and audit tooling keep working.
            canonical_cells = (
                self.compiler.build_analysis_cell_rows(
                    dataset_id=dataset_id,
                    recipe_id=recipe.recipe_id,
                    recipe_revision_id=recipe.revision_id,
                    analysis_schema_hash=recipe.analysis_schema_hash,
                    feature_ids=recipe.feature_ids,
                    cell_summaries=cell_summaries,
                    factor_definitions=recipe.factor_definitions,
                    source_snapshots=recipe.source_snapshots,
                    validity_policy_id=recipe.validity_policy_id,
                    project_id=recipe.project_id,
                    dimensions=recipe.dimensions,
                )
                if recipe.dimensions
                else []
            )
            # ``UNMAPPED`` is an audit/QC state, never an experimental AOI
            # level.  Keep those rows in a separate immutable artifact when
            # AOI is part of the requested analysis identity (or an AOI
            # dependent measure is selected), while preserving the compiler's
            # direct-call behaviour for legacy integrations.
            aoi_dimension_requested = self._recipe_has_aoi_dimension(recipe)
            aoi_metric_selected = any(
                "aoi_membership" in descriptor.required_features
                for descriptor in self.compiler.selected_metrics(recipe.feature_ids)
            )
            unmapped_cells = [
                row for row in canonical_cells
                if self._is_unmapped_aoi(row)
                and not self._is_structural_missing_cell(row)
            ] if (aoi_dimension_requested or aoi_metric_selected) else []
            # Only the new explicit fixation-AOI grain promotes unmapped
            # fixation assignments into the primary canonical table. Legacy
            # AOI dimensions keep their historical mapped-cell projection;
            # unmapped rows remain available in the internal audit sidecar.
            if (
                aoi_dimension_requested or aoi_metric_selected
            ) and not self._recipe_retains_effective_fixation_unmapped(recipe):
                canonical_cells = [
                    row for row in canonical_cells
                    if not self._is_unmapped_aoi(row)
                    or self._is_structural_missing_cell(row)
                ]
            data_dictionary = self.compiler.data_dictionary_rows(
                recipe.feature_ids,
                factor_definitions=recipe.factor_definitions,
                dimensions=recipe.dimensions,
                aggregation=recipe.aggregation,
                canonical=bool(recipe.dimensions),
            )
            exclusion_report = [
                {
                    **item,
                    "exclusion_reason": "ROW_FILTER_OR_ASSIGNMENT",
                }
                for item in quality
                if int(item.get("excluded_rows", 0) or 0) > 0
            ]
            exclusion_report.extend(
                {
                    "recording_id": item.get("recording_id"),
                    "participant_id": item.get("participant_id"),
                    "epoch_label_id": item.get("epoch_label_id"),
                    "aoi_id": item.get("aoi_id"),
                    "excluded_rows": int(item.get("excluded_count", 0) or 0),
                    "exclusion_reason": item.get("exclusion_reason"),
                }
                for item in cell_summaries
                if item.get("exclusion_reason")
            )
            if recipe.dimensions:
                # v3 summary counts describe analysis-unit cells rather than
                # repeating once per selected measure.  Metric-level detail
                # remains available through each ``*_status`` column and the
                # compatibility Long artifact.
                missing_cell_statuses = {
                    "missing",
                    "missing_invalid_gaze",
                    "no_section",
                    "excluded",
                    "partial",
                    "partial_excluded",
                }
                missing_count = sum(
                    1
                    for item in canonical_cells
                    if str(item.get("cell_status") or "") in missing_cell_statuses
                )
                not_applicable_count = sum(
                    1
                    for item in canonical_cells
                    if str(item.get("cell_status") or "") == "not_applicable"
                )
                summary_denominator = len(canonical_cells)
            else:
                missing_count = sum(
                    1
                    for item in analysis_long
                    if str(item.get("value_status") or "") in {"MISSING", "EXCLUDED"}
                )
                not_applicable_count = sum(
                    1
                    for item in analysis_long
                    if str(item.get("value_status") or "") == "NOT_APPLICABLE"
                )
                summary_denominator = len(analysis_long)
            missing_ratio = (
                missing_count / summary_denominator
                if summary_denominator
                else None
            )
            source_versions = tuple(
                {
                    "recording_id": snapshot.recording_id,
                    "event_run_id": snapshot.event_run_id,
                    "mapping_effective_snapshot_hash": str(
                        snapshot.mapping_effective_snapshot_hash or ""
                    ),
                    "epoch_revision_id": str(snapshot.epoch_revision_id or ""),
                    "video_sha256": snapshot.video_sha256,
                }
                for snapshot in recipe.source_snapshots
            )

            target = self.store.root(recipe.project_id) / "datasets" / dataset_id
            dataset = StatisticsDataset(
                dataset_id=dataset_id,
                recipe_id=recipe.recipe_id,
                recipe_revision_id=recipe.revision_id,
                project_id=recipe.project_id,
                participant_id=recipe.participant_id,
                analysis_schema_hash=recipe.analysis_schema_hash,
                manifest_path=str(target / "manifest.json"),
                source_snapshot_path=str(target / "source_snapshot.json"),
                observations_path=str(target / "observations.parquet"),
                cell_summaries_path=str(target / "cell_summaries.parquet"),
                quality_report_path=str(target / "quality_report.parquet"),
                analysis_long_path=str(target / "analysis_long.parquet"),
                figure_specs_path=(
                    str(target / "figure_specs.json")
                    if rtgct_sidecar is not None
                    else None
                ),
                analysis_cell_path=(
                    str(target / "analysis_cell.parquet")
                    if recipe.dimensions
                    else None
                ),
                unmapped_observations_path=(
                    str(target / "unmapped_observations.parquet")
                    if recipe.dimensions
                    else None
                ),
                exclusion_report_path=str(target / "exclusion_report.parquet"),
                data_dictionary_path=str(target / "data_dictionary.parquet"),
                data_dictionary_json_path=str(target / "data_dictionary.json"),
                artifact_schema_version=(
                    self.compiler.canonical_artifact_schema_version
                    if recipe.dimensions
                    else self.compiler.artifact_schema_version
                ),
                participant_count=len({
                    str(row.get("participant_id"))
                    for row in rows
                    if row.get("participant_id") not in (None, "")
                }),
                recording_count=len(recipe.source_snapshots),
                row_count=len(canonical_cells) if recipe.dimensions else len(analysis_long),
                excluded_row_count=(
                    sum(
                        int(item.get("excluded_rows", 0) or 0)
                        for item in quality
                    )
                    + (
                        sum(
                            1
                            for item in canonical_cells
                            if str(item.get("cell_status") or "")
                            in {"excluded", "partial_excluded", "missing_invalid_gaze"}
                        )
                        if recipe.dimensions
                        else sum(
                            1
                            for item in analysis_long
                            if str(item.get("value_status") or "") == "EXCLUDED"
                        )
                    )
                ),
                # Missingness is metric-specific and is computed in the
                # Long layer.  An empty dataset has no denominator; a
                # one-row dataset still reports its exact 0/1 ratio.
                missing_count=missing_count,
                missing_ratio=missing_ratio,
                not_applicable_count=not_applicable_count,
                validity_policy_id=recipe.validity_policy_id,
                metric_ids=tuple(dict.fromkeys((
                    *(item.metric_id for item in self.compiler.selected_metrics(recipe.feature_ids)),
                    *(str(feature_id) for feature_id in recipe.feature_ids
                      if str(feature_id) == "aoi_radial_transition_graph"),
                ))),
                readiness_status=(
                    "LEGACY"
                    if not recipe.dimensions
                    else "WARNING"
                    if len({str(row.get("participant_id") or "") for row in canonical_cells if row.get("participant_id")}) <= 1
                    or bool(unmapped_cells)
                    or bool(missing_count)
                    else "READY"
                ),
                quality_status=(
                    "NO_OBSERVATIONS"
                    if not rows
                    else "READY_WITH_EXCLUSIONS"
                    if missing_count or sum(int(item.get("excluded_rows", 0) or 0) for item in quality)
                    else "READY"
                ),
                source_versions=source_versions,
                unmapped_row_count=len(unmapped_cells),
            )
            (staging / "source_snapshot.json").write_text(
                json.dumps([snapshot.model_dump(mode="json") for snapshot in recipe.source_snapshots], indent=2),
                encoding="utf-8",
            )
            self._write_table(staging / "observations.parquet", rows)
            self._write_table(staging / "cell_summaries.parquet", cell_summaries)
            self._write_table(staging / "analysis_long.parquet", analysis_long)
            if recipe.dimensions:
                self._write_table(
                    staging / "analysis_cell.parquet",
                    canonical_cells,
                    fieldnames=self._cell_field_order(canonical_cells, recipe),
                )
                self._write_table(
                    staging / "unmapped_observations.parquet",
                    unmapped_cells,
                    fieldnames=UNMAPPED_OBSERVATION_FIELDS,
                )
            self._write_table(
                staging / "quality_report.parquet",
                quality,
                fieldnames=QUALITY_REPORT_FIELDS,
            )
            self._write_table(
                staging / "exclusion_report.parquet",
                exclusion_report,
                fieldnames=EXCLUSION_REPORT_FIELDS,
            )
            self._write_table(staging / "data_dictionary.parquet", data_dictionary)
            if rtgct_sidecar is not None:
                (staging / "figure_specs.json").write_text(
                    json.dumps(rtgct_sidecar, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(
                    ErrorCode.STATISTICS_CANCELLED,
                    "Statistics materialization was cancelled.",
                )
            (staging / "data_dictionary.json").write_text(
                json.dumps(data_dictionary, indent=2, ensure_ascii=True),
                encoding="utf-8",
            )
            artifact_names = [
                "source_snapshot.json",
                "observations.parquet",
                "cell_summaries.parquet",
                "analysis_long.parquet",
            ]
            if recipe.dimensions:
                artifact_names.append("analysis_cell.parquet")
                artifact_names.append("unmapped_observations.parquet")
            artifact_names.extend((
                "quality_report.parquet",
                "exclusion_report.parquet",
                "data_dictionary.parquet",
                "data_dictionary.json",
            ))
            if rtgct_sidecar is not None:
                artifact_names.append("figure_specs.json")
            dataset = dataset.model_copy(update={
                "artifact_checksums": {
                    name: self._sha256_file(staging / name)
                    for name in artifact_names
                },
            })
            return self.store.commit_dataset(staging, dataset)
        except Exception:
            self.store.abort_dataset(staging)
            raise

    def get_dataset_summary(
        self,
        project_id: str,
        dataset_id: str,
    ) -> StatisticsDatasetSummary:
        """Return a path-free summary for one committed dataset.

        Summary reads the immutable manifest only.  In particular, it does
        not infer counts from the current recording files, so opening Page9
        after an upstream rerun cannot silently change the displayed dataset.
        """

        dataset = self.store.load_dataset(project_id, dataset_id)
        return StatisticsDatasetSummary(
            dataset_id=dataset.dataset_id,
            recipe_id=dataset.recipe_id,
            recipe_revision_id=dataset.recipe_revision_id,
            project_id=dataset.project_id,
            participant_id=dataset.participant_id,
            analysis_schema_hash=dataset.analysis_schema_hash,
            participant_count=dataset.participant_count,
            recording_count=dataset.recording_count,
            row_count=dataset.row_count,
            excluded_row_count=dataset.excluded_row_count,
            missing_count=dataset.missing_count,
            missing_ratio=dataset.missing_ratio,
            not_applicable_count=dataset.not_applicable_count,
            validity_policy_id=dataset.validity_policy_id,
            status=(
                "LEGACY"
                if dataset.artifact_schema_version == self.compiler.artifact_schema_version
                else (dataset.readiness_status or "READY")
            ),
            artifact_schema_version=dataset.artifact_schema_version,
            quality_status=dataset.quality_status,
            metric_ids=dataset.metric_ids,
            source_versions=dataset.source_versions,
            artifact_checksums=dataset.artifact_checksums,
            unmapped_row_count=dataset.unmapped_row_count,
            readiness_status=dataset.readiness_status,
            readiness_findings=dataset.readiness_findings,
            created_at_utc=dataset.created_at_utc,
        )

    def list_dataset_summaries(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[StatisticsDatasetSummary, ...]:
        """List persisted dataset summaries for a project, newest first."""

        if offset < 0 or limit < 1 or limit > 500:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Dataset summary pagination must use offset >= 0 and limit 1..500.",
            )
        summaries: list[StatisticsDatasetSummary] = []
        for dataset_id in self.store.list_datasets(project_id):
            try:
                summaries.append(self.get_dataset_summary(project_id, dataset_id))
            except HeadGazeError:
                # A partially removed/corrupt dataset is not surfaced as a
                # selectable Page9 item; direct lookup still reports its
                # precise error.
                continue
        summaries.sort(key=lambda item: item.created_at_utc, reverse=True)
        return tuple(summaries[offset: offset + limit])

    def validate_dataset_readiness(
        self,
        project_id: str,
        dataset_id: str,
        *,
        profile: DatasetExportProfile | None = None,
        _internal: bool = False,
    ) -> StatisticsDatasetReadiness:
        """Assess dataset shape/QC risks without invoking any statistic.

        The checks intentionally distinguish blocking schema/key errors from
        warnings such as one-subject pilots or incomplete grids.  Callers can
        therefore still export a truthful descriptive bundle while seeing the
        exact reason it is unsuitable for ordinary inferential workflows.
        """

        dataset = self.store.load_dataset(project_id, dataset_id)
        recipe = self.store.load_recipe_for_project(
            project_id,
            dataset.recipe_id,
            dataset.recipe_revision_id,
        )
        canonical = self._dataset_is_canonical(dataset)
        rows = self._dataset_long_rows(dataset, recipe)
        selected_metrics = self.compiler.selected_metrics(recipe.feature_ids)
        participants = {
            str(row.get("participant_id") or "")
            for row in rows
            if str(row.get("participant_id") or "")
        }
        recordings = {
            str(row.get("recording_id") or "")
            for row in rows
            if str(row.get("recording_id") or "")
        }
        findings: list[ValidationFinding] = []

        def add(
            severity: ValidationSeverity,
            code: str,
            message: str,
            action: str,
            *,
            feature_id: str | None = None,
        ) -> None:
            findings.append(
                ValidationFinding(
                    severity=severity,
                    code=code,
                    feature_id=feature_id,
                    message=message,
                    resolution_action=action,
                    navigation_target="results.statistics",
                )
            )

        if not canonical:
            add(
                ValidationSeverity.ERROR,
                ErrorCode.LEGACY_DATASET_REBUILD_REQUIRED.value,
                "Immutable analysis-dataset/v2 data is Fully Long interchange only; rebuild v3 for Analysis-ready or Psychology Wide export.",
                "Materialize a new v3 dataset from the saved recipe.",
            )

        if not selected_metrics and not self._recipe_selects_rtgct(recipe):
            add(
                ValidationSeverity.ERROR,
                "NO_ANALYSIS_MEASURE_SELECTED",
                "No available analysis measure is selected.",
                "Select at least one available measure in the Page9 builder.",
            )

        # Parquet schemas can legally carry duplicate names even though most
        # statistical applications cannot.  Inspect the schema itself rather
        # than a dict row (which has already lost duplicate keys).
        candidate_paths = []
        if canonical and dataset.analysis_cell_path:
            candidate_paths.append(Path(dataset.analysis_cell_path))
        if dataset.analysis_long_path:
            candidate_paths.append(Path(dataset.analysis_long_path))
        for candidate in candidate_paths:
            if candidate.exists():
                try:
                    names = list(pq.read_schema(candidate).names)
                except Exception:
                    names = []
                duplicates = sorted({name for name in names if names.count(name) > 1})
                if duplicates:
                    add(
                        ValidationSeverity.ERROR,
                        "DUPLICATE_VARIABLE_NAME",
                        "The materialized artifact contains duplicate variable names: " + ", ".join(duplicates),
                        "Rebuild the v3 dataset with unique public column names.",
                    )
                break

        aoi_scoped = self._recipe_has_aoi_dimension(recipe) or any(
            "aoi_membership" in descriptor.required_features
            for descriptor in selected_metrics
        )
        # v3 materialisation removes AOI-unmapped cells from the public
        # analysis_cell artifact and records them in a separate immutable
        # audit artifact.  Include that persisted count here; otherwise the
        # readiness endpoint would report a clean dataset immediately after
        # the very split that protects the primary table from an UNMAPPED
        # pseudo-level.  For global (non-AOI) measures, a missing ``aoi_id``
        # is expected and must not be mislabeled as an unmapped observation.
        unmapped_artifact_rows = self._artifact_rows(
            dataset.unmapped_observations_path,
            fallback=[],
        ) if canonical and aoi_scoped else []
        if aoi_scoped:
            # V2 condition-grid rows intentionally carry ``UNMAPPED`` as a
            # placeholder AOI while retaining their factor/level identity.
            # They are analysis cells with structural missingness, not
            # observation-level unmapped AOI records.
            mapped_rows = [
                row
                for row in rows
                if not self._is_unmapped_aoi(row)
                or self._is_structural_missing_cell(row)
            ]
            unmapped_count = max(
                len(rows) - len(mapped_rows),
                int(dataset.unmapped_row_count or 0),
                len(unmapped_artifact_rows),
            )
        else:
            mapped_rows = list(rows)
            unmapped_count = 0
        if canonical and unmapped_count:
            add(
                ValidationSeverity.WARNING,
                "UNMAPPED_ROWS_IN_PRIMARY_ANALYSIS",
                f"{unmapped_count} canonical cell row(s) have no mapped AOI and will be kept only in QC/audit output.",
                "Review AOI mapping coverage or exclude unmapped observations before inference.",
            )

        # Identity uniqueness is a hard requirement for both cell-long and
        # wide projections.  Factor columns are derived from readable names,
        # so duplicate keys are detected independently of raw UUID fields.
        duplicate_keys = 0
        if canonical:
            factor_columns: list[str] = []
            used: set[str] = set()
            for factor in recipe.factor_definitions:
                factor_columns.append(DatasetCompiler.factor_column_name(factor, used))
            identity_fields = ["participant_id"]
            if self._recipe_includes_session(recipe):
                identity_fields.append("session_id")
            if self._recipe_includes_recording(recipe):
                identity_fields.append("recording_id")
            identity_fields.extend(factor_columns)
            if self._recipe_has_aoi_dimension(recipe):
                identity_fields.append("aoi_id")
            if any(
                str(item).split(":", 1)[0].strip().casefold() in {"epoch", "epoch_label"}
                for item in recipe.dimensions
            ):
                identity_fields.append("epoch_label_id")
            seen_keys: set[tuple[Any, ...]] = set()
            for row in mapped_rows:
                key = tuple(row.get(field) for field in identity_fields)
                if key in seen_keys:
                    duplicate_keys += 1
                seen_keys.add(key)
            if duplicate_keys:
                add(
                    ValidationSeverity.ERROR,
                    "DUPLICATE_SUBJECT_CONDITION_CELL",
                    f"{duplicate_keys} duplicate subject/condition cell row(s) were found.",
                    "Choose an explicit recording/session dimension or fix aggregation before exporting Wide data.",
                )

        within_factors = [
            factor for factor in recipe.factor_definitions
            if str(factor.role or "").upper().startswith("WITHIN")
        ]
        expected_cell_count: int | None = None
        missing_cell_count = 0
        if canonical and within_factors and mapped_rows:
            factor_columns = []
            used = set()
            for factor in recipe.factor_definitions:
                factor_columns.append(DatasetCompiler.factor_column_name(factor, used))
            aoi_values = (
                sorted({str(row.get("aoi_id")) for row in mapped_rows if row.get("aoi_id")})
                if self._recipe_has_aoi_dimension(recipe)
                else [None]
            )
            epoch_values = (
                sorted({str(row.get("epoch_label_id")) for row in mapped_rows if row.get("epoch_label_id")})
                if any(
                    str(item).split(":", 1)[0].strip().casefold() in {"epoch", "epoch_label"}
                    for item in recipe.dimensions
                )
                else [None]
            )
            expected_levels = [
                [str(level.display_name) for level in factor.levels] or [None]
                for factor in within_factors
            ]
            from itertools import product
            expected_combinations = tuple(product(*expected_levels, aoi_values, epoch_values))
            subjects = sorted(participants)
            expected_cell_count = len(subjects) * len(expected_combinations)
            observed_keys = {
                (
                    str(row.get("participant_id") or ""),
                    *(str(row.get(column) or "") for column in factor_columns if any(
                        str(factor.display_name) == str(column) for factor in recipe.factor_definitions
                    )),
                    str(row.get("aoi_id") or ""),
                    str(row.get("epoch_label_id") or ""),
                )
                for row in mapped_rows
            }
            # Use a simpler count bound when readable factor values differ by
            # legacy label formatting; this still reports incomplete grids
            # without blocking a descriptive export.
            missing_cell_count = max(0, expected_cell_count - len(observed_keys))
            if missing_cell_count:
                add(
                    ValidationSeverity.WARNING,
                    "INCOMPLETE_WITHIN_SUBJECT_GRID",
                    f"{missing_cell_count} expected within-subject cell(s) are missing.",
                    "Inspect missing cells and keep explicit missing/status rows for descriptive reporting.",
                )

        for factor in recipe.factor_definitions:
            if str(factor.role or "").upper().startswith("BETWEEN"):
                column = DatasetCompiler.factor_column_name(factor, set())
                per_subject: dict[str, set[str]] = defaultdict(set)
                for row in mapped_rows:
                    subject = str(row.get("participant_id") or "")
                    value = row.get(column)
                    if subject and value not in (None, ""):
                        per_subject[subject].add(str(value))
                if any(len(values) > 1 for values in per_subject.values()):
                    add(
                        ValidationSeverity.ERROR,
                        "BETWEEN_FACTOR_MULTIPLE_LEVELS_PER_SUBJECT",
                        f"Between-subject factor '{factor.display_name}' has multiple levels for at least one subject.",
                        "Resolve subject-to-group assignment before group comparisons.",
                    )

        if len(participants) <= 1:
            add(
                ValidationSeverity.WARNING,
                "SINGLE_SUBJECT_PILOT_ONLY",
                "Only one subject is present; this dataset is suitable for a pilot or descriptive check only.",
                "Materialize additional subjects before inferential analysis.",
            )

        for descriptor in selected_metrics:
            if "aoi_membership" in descriptor.required_features and not self._recipe_has_aoi_dimension(recipe):
                add(
                    ValidationSeverity.ERROR,
                    "METRIC_DIMENSION_INCOMPATIBLE",
                    f"Metric '{descriptor.metric_id}' requires an AOI analysis dimension.",
                    "Add AOI to the analysis dimensions or choose a global metric.",
                    feature_id=descriptor.metric_id,
                )

        if profile is not None and (
            str(profile.file_format).casefold() in {"sav", "spss"}
            or str(profile.target_software).casefold() == "spss"
        ):
            add(
                ValidationSeverity.WARNING,
                "NATIVE_TARGET_NOT_AVAILABLE",
                "Native SPSS SAV writing is unavailable in this runtime; export includes UTF-8 CSV and SPSS syntax fallback.",
                "Use analysis.sps with the exported CSV, or install a verified pyreadstat build.",
            )

        errors = sum(item.severity == ValidationSeverity.ERROR for item in findings)
        warnings = sum(item.severity == ValidationSeverity.WARNING for item in findings)
        status = "BLOCKED" if errors else "WARNING" if warnings else "READY"
        return StatisticsDatasetReadiness(
            dataset_id=dataset.dataset_id,
            project_id=project_id,
            artifact_schema_version=dataset.artifact_schema_version,
            status=status,
            can_export_analysis_ready=canonical and errors == 0,
            can_export_wide=canonical and errors == 0,
            participant_count=len(participants),
            recording_count=len(recordings) or int(dataset.recording_count or 0),
            observed_cell_count=len(mapped_rows) if canonical else 0,
            expected_cell_count=expected_cell_count,
            missing_cell_count=missing_cell_count,
            unmapped_row_count=unmapped_count,
            duplicate_cell_count=duplicate_keys,
            selected_measure_ids=tuple(item.metric_id for item in selected_metrics),
            findings=tuple(findings),
            error_count=errors,
            warning_count=warnings,
            info_count=0,
        )

    # Public/readability aliases used by Page9 adapters and older callers.
    get_dataset_readiness = validate_dataset_readiness

    def get_dataset_preview(
        self,
        project_id: str,
        dataset_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        columns: Optional[tuple[str, ...]] = None,
        representation: str = "",
    ) -> StatisticsDatasetPreviewPage:
        """Read a bounded page from an immutable dataset artifact.

        This is an application service operation rather than a GUI file
        access path.  New Page9 compiler datasets are previewed from the
        canonical one-row-per-cell artifact; v2 manifests continue to read
        the historical Long artifact (and older manifests fall back to
        ``observations.parquet``).

        ``representation="recording_wide"`` returns the legacy recording-level
        projection. Page9's ``analysis_ready`` and ``aoi_analysis_ready``
        requests read canonical cell rows and echo the actual grain saved in
        the immutable recipe; a stale UI choice cannot reshape that dataset.
        The empty default preserves the historical artifact preview.
        """

        if offset < 0:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Preview offset must be non-negative.")
        if limit < 1 or limit > 1000:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Preview limit must be between 1 and 1000.")
        dataset = self.store.load_dataset(project_id, dataset_id)
        requested_representation = str(representation or "").strip().lower()
        if requested_representation in {"rtgct", "figure", "figure_only"}:
            graphs = self._read_rtgct_graph_specs(dataset)
            return StatisticsDatasetPreviewPage(
                dataset_id=dataset.dataset_id,
                columns=(),
                rows=(),
                offset=0,
                limit=limit,
                total_rows=0,
                artifact="figure_specs",
                representation="rtgct",
                figure_specs=tuple(graphs),
                figure_message=(
                    "No valid AOI fixation data"
                    if not graphs
                    else str(graphs[0].get("empty_message") or "")
                ),
            )
        if requested_representation == REPRESENTATION_RECORDING_WIDE:
            return self._recording_wide_preview_page(dataset, offset=offset, limit=limit)
        actual_representation = ""
        if requested_representation in {"analysis_ready", "aoi_analysis_ready"}:
            recipe = self.store.load_recipe_for_project(
                project_id,
                dataset.recipe_id,
                dataset.recipe_revision_id,
            )
            actual_representation = (
                "aoi_analysis_ready"
                if self._recipe_has_aoi_dimension(recipe)
                else "analysis_ready"
            )
        cell_path = Path(dataset.analysis_cell_path) if dataset.analysis_cell_path else None
        if cell_path is not None and cell_path.exists():
            path = cell_path
            artifact = "analysis_cell"
        else:
            long_path = Path(dataset.analysis_long_path) if dataset.analysis_long_path else None
            if long_path is not None and long_path.exists():
                path = long_path
                artifact = "analysis_long"
            else:
                path = Path(dataset.observations_path)
                artifact = "observations"
        if not path.exists():
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Dataset observations artifact is missing: {dataset_id}",
            )
        parquet_file = pq.ParquetFile(path)
        total_rows = int(parquet_file.metadata.num_rows)
        available_columns = tuple(parquet_file.schema_arrow.names)
        selected_columns = available_columns if columns is None else tuple(
            dict.fromkeys(str(item) for item in columns if str(item) in available_columns)
        )
        if columns is not None and not selected_columns:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Preview columns do not match the materialized observations schema.",
            )
        rows = self._read_parquet_window(
            parquet_file,
            columns=selected_columns,
            offset=offset,
            limit=limit,
        )
        return StatisticsDatasetPreviewPage(
            dataset_id=dataset.dataset_id,
            columns=selected_columns,
            rows=tuple(rows),
            offset=offset,
            limit=limit,
            total_rows=total_rows,
            artifact=artifact,
            representation=actual_representation,
            figure_specs=tuple(self._read_rtgct_graph_specs(dataset)),
        )

    def _read_rtgct_graph_specs(self, dataset: StatisticsDataset) -> list[dict[str, Any]]:
        path_value = getattr(dataset, "figure_specs_path", None)
        if not path_value:
            return []
        path = Path(path_value)
        if not path.is_file():
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Immutable RTGCT graph sidecar is missing for dataset {dataset.dataset_id}.",
            )
        expected = str(dataset.artifact_checksums.get(path.name) or "")
        if expected and self._sha256_file(path) != expected:
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Immutable RTGCT graph sidecar checksum failed for dataset {dataset.dataset_id}.",
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"RTGCT graph sidecar cannot be read for dataset {dataset.dataset_id}: {error}",
            ) from error
        if not isinstance(payload, Mapping) or not isinstance(payload.get("graphs"), list):
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"RTGCT graph sidecar has an invalid schema for dataset {dataset.dataset_id}.",
            )
        return [dict(item) for item in payload["graphs"] if isinstance(item, Mapping)]

    def _write_rtgct_bundle(
        self,
        *,
        dataset: StatisticsDataset,
        recipe: StatisticsDatasetRecipe,
        target_directory: Path,
        cancellation: Any = None,
    ) -> dict[str, str]:
        """Write graph specs, tidy node/edge rows, images, and their ID map."""

        if not self._recipe_selects_rtgct(recipe):
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "This immutable dataset does not include RTGCT; rebuild the recipe with Radial Transition Graph selected.",
            )
        graph_specs = self._read_rtgct_graph_specs(dataset)
        if not graph_specs:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "The selected RTGCT dataset has no immutable figure specifications to export.",
            )
        try:
            from headgaze_v01.application.statistics_rtgct_renderer import render_rtgct_bytes
        except Exception as error:  # pragma: no cover - environment-specific optional dependency
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"RTGCT image export requires Matplotlib: {error}",
            ) from error

        target_directory = Path(target_directory)
        rows_path = target_directory / "rtgct_data.csv"
        specs_path = target_directory / "figure_specs.json"
        manifest_path = target_directory / "rtgct_manifest.json"
        fixed_prefix = (
            "schema_version", "dataset_id", "recipe_id", "recipe_revision_id",
            "metric_id", "metric_version", "graph_id",
            "participant_id", "session_id", "recording_id", "condition_id",
        )
        fixed_suffix = (
            "row_type", "factor_conditions_json", "source_lineage_json",
            "aoi", "aoi_id", "aoi_label",
            "aoi_color", "dwell_time_ms", "dwell_time_status", "dwell_fraction",
            "dwell_fraction_status", "fixation_count", "fixation_count_status",
            "from_aoi", "to_aoi", "transition_count", "transition_count_status",
            "transition_probability", "transition_probability_status", "status",
            "empty_message",
        )
        # Factor display names are user controlled.  Seed the compiler's
        # established name allocator with the full fixed schema so a factor
        # named (for example) "graph_id" cannot overwrite that identity.
        used_factor_columns = set(fixed_prefix + fixed_suffix)
        factor_columns = tuple(
            (DatasetCompiler.factor_column_name(factor, used_factor_columns), factor)
            for factor in recipe.factor_definitions
        )
        fields = fixed_prefix + tuple(column for column, _factor in factor_columns) + fixed_suffix
        planned_images = []
        for graph in graph_specs:
            graph_id = str(graph.get("graph_id") or "")
            if not re.fullmatch(r"rtgct_[A-Za-z0-9_-]+", graph_id):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "RTGCT graph ID is not a safe image filename.",
                )
            planned_images.extend(
                target_directory / f"{graph_id}.{image_format}"
                for image_format in ("png", "svg")
            )
        ensure_path_budget(
            (target_directory, rows_path, specs_path, manifest_path, *planned_images),
            operation="export RTGCT figure bundle",
        )
        tidy_rows: list[dict[str, Any]] = []
        graph_files: list[dict[str, Any]] = []
        target_directory.mkdir(parents=True, exist_ok=False)
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
        specs_path.write_text(
            json.dumps(graph_specs, indent=2, ensure_ascii=False, allow_nan=False),
            encoding="utf-8",
        )

        for graph in graph_specs:
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
            graph_id = str(graph.get("graph_id") or "")
            if not re.fullmatch(r"rtgct_[A-Za-z0-9_-]+", graph_id):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "RTGCT graph ID is not a safe image filename.",
                )
            grouping = graph.get("grouping") if isinstance(graph.get("grouping"), Mapping) else {}
            base = {
                "schema_version": RTGCT_GRAPH_SCHEMA_VERSION,
                "dataset_id": dataset.dataset_id,
                "recipe_id": recipe.recipe_id,
                "recipe_revision_id": recipe.revision_id,
                "metric_id": graph.get("metric_id"),
                "metric_version": graph.get("metric_version"),
                "graph_id": graph_id,
                "participant_id": grouping.get("participant_id"),
                "session_id": grouping.get("session_id"),
                "recording_id": grouping.get("recording_id"),
                "condition_id": grouping.get("condition_id") or grouping.get("epoch_label_id"),
                "factor_conditions_json": json.dumps(
                    graph.get("factor_conditions") or {}, ensure_ascii=False, sort_keys=True
                ),
                "source_lineage_json": json.dumps(
                    graph.get("source_lineage") or {}, ensure_ascii=False, sort_keys=True
                ),
                "empty_message": graph.get("empty_message"),
            }
            factor_conditions = graph.get("factor_conditions") or {}
            for column, factor in factor_columns:
                raw_value = factor_conditions.get(f"factor_{factor.factor_id}")
                base[column] = DatasetCompiler._factor_level_value(factor, raw_value)
            for node in tuple(graph.get("nodes") or ()):
                if not isinstance(node, Mapping):
                    continue
                dwell = node.get("dwell_time_ms") if isinstance(node.get("dwell_time_ms"), Mapping) else {}
                fraction = node.get("dwell_fraction") if isinstance(node.get("dwell_fraction"), Mapping) else {}
                fixation = node.get("fixation_count") if isinstance(node.get("fixation_count"), Mapping) else {}
                tidy_rows.append({
                    **base,
                    "row_type": "node",
                    "aoi": node.get("label") or node.get("aoi") or node.get("aoi_id"),
                    "aoi_id": node.get("aoi_id") or node.get("aoi"),
                    "aoi_label": node.get("label"),
                    "aoi_color": node.get("color"),
                    "dwell_time_ms": dwell.get("value"),
                    "dwell_time_status": dwell.get("status"),
                    "dwell_fraction": fraction.get("value"),
                    "dwell_fraction_status": fraction.get("status"),
                    "fixation_count": fixation.get("value"),
                    "fixation_count_status": fixation.get("status"),
                    "status": node.get("status"),
                })
            for edge in tuple(graph.get("edges") or ()):
                if not isinstance(edge, Mapping):
                    continue
                transition_count = edge.get("transition_count") if isinstance(edge.get("transition_count"), Mapping) else {}
                transition_probability = edge.get("transition_probability") if isinstance(edge.get("transition_probability"), Mapping) else {}
                tidy_rows.append({
                    **base,
                    "row_type": "edge",
                    "from_aoi": edge.get("from_aoi"),
                    "to_aoi": edge.get("to_aoi"),
                    "transition_count": transition_count.get("value"),
                    "transition_count_status": transition_count.get("status"),
                    "transition_probability": transition_probability.get("value"),
                    "transition_probability_status": transition_probability.get("status"),
                    "status": edge.get("status"),
                })
            image_names: dict[str, str] = {}
            for image_format in ("png", "svg"):
                image_name = f"{graph_id}.{image_format}"
                image_path = target_directory / image_name
                try:
                    image_path.write_bytes(render_rtgct_bytes(graph, image_format))
                except Exception as error:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_EXPORT_FAILED,
                        f"RTGCT {image_format.upper()} rendering failed for {graph_id}: {error}",
                    ) from error
                image_names[image_format] = image_name
            graph_files.append({
                "graph_id": graph_id,
                "title": graph.get("title"),
                "grouping": grouping,
                "factor_conditions": graph.get("factor_conditions") or {},
                "source_lineage": graph.get("source_lineage") or {},
                "images": image_names,
            })

        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
        with rows_path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
            writer.writeheader()
            writer.writerows(tidy_rows)
        checksums = {
            path.name: self._sha256_file(path)
            for path in (rows_path, specs_path)
        }
        for item in graph_files:
            for image_name in item["images"].values():
                checksums[image_name] = self._sha256_file(target_directory / image_name)
        manifest = {
            "schema_version": "rtgct-export-bundle/v1",
            "dataset_id": dataset.dataset_id,
            "recipe_id": recipe.recipe_id,
            "recipe_revision_id": recipe.revision_id,
            "graph_schema_version": RTGCT_GRAPH_SCHEMA_VERSION,
            "graph_count": len(graph_specs),
            "tidy_data_file": rows_path.name,
            "figure_specs_file": specs_path.name,
            "graphs": graph_files,
            "artifact_checksums": checksums,
        }
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False),
            encoding="utf-8",
        )
        checksums[manifest_path.name] = self._sha256_file(manifest_path)
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
        return checksums

    #: One preview read advances row-group batches of at most this many rows, so
    #: a page never materialises the whole artifact.
    PREVIEW_BATCH_ROWS = 2048

    @classmethod
    def _read_parquet_window(
        cls,
        parquet_file: Any,
        *,
        columns: Sequence[str],
        offset: int,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Materialise only the requested window of one Parquet artifact.

        ``pq.read_table(...).slice(...)`` decodes the entire file before
        slicing, so a page's cost followed the artifact size instead of the
        page size.  Iterating row-group batches keeps it proportional to the
        window plus one batch, and skipping batches that end before the window
        means an offset near the end does not decode the head either.
        """

        if limit <= 0:
            return []
        start = max(0, int(offset))
        stop = start + int(limit)
        output: list[dict[str, Any]] = []
        position = 0
        for batch in parquet_file.iter_batches(
            batch_size=cls.PREVIEW_BATCH_ROWS,
            columns=list(columns) or None,
        ):
            batch_rows = int(batch.num_rows)
            batch_start = position
            position = batch_start + batch_rows
            if position <= start:
                continue
            local_start = max(0, start - batch_start)
            local_stop = min(batch_rows, stop - batch_start)
            if local_stop <= local_start:
                continue
            output.extend(batch.to_pylist()[local_start:local_stop])
            if position >= stop:
                break
        return output

    def _recording_wide_preview_page(
        self,
        dataset: Any,
        *,
        offset: int,
        limit: int,
    ) -> StatisticsDatasetPreviewPage:
        """Preview the shared recording-wide projection of one dataset.

        The projection is derived from the immutable cell artifact and the
        dataset's own recipe revision, so the preview cannot describe a shape
        the export would not produce.
        """

        recipe = self.store.load_recipe_for_project(
            str(getattr(dataset, "project_id", "") or ""),
            str(getattr(dataset, "recipe_id", "") or ""),
            str(getattr(dataset, "recipe_revision_id", "") or ""),
        )
        descriptors = DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        analysis_cell_path = (
            Path(dataset.analysis_cell_path)
            if getattr(dataset, "analysis_cell_path", None)
            else None
        )
        cell_path = Path(dataset.cell_summaries_path) if dataset.cell_summaries_path else None
        if analysis_cell_path is not None and analysis_cell_path.exists():
            source_rows = pq.read_table(analysis_cell_path).to_pylist()
        elif cell_path is not None and cell_path.exists():
            raw_rows = pq.read_table(cell_path).to_pylist()
            has_status_columns = bool(raw_rows) and any(
                f"{descriptor.metric_id}_status" in row
                for row in raw_rows
                for descriptor in descriptors
            )
            if has_status_columns or not self._dataset_is_canonical(dataset):
                source_rows = raw_rows
            else:
                cell_summaries = self._apply_validity_policy(raw_rows, recipe)
                source_rows = self.compiler.build_analysis_cell_rows(
                    dataset_id=dataset.dataset_id,
                    recipe_id=dataset.recipe_id,
                    recipe_revision_id=dataset.recipe_revision_id,
                    analysis_schema_hash=dataset.analysis_schema_hash,
                    feature_ids=recipe.feature_ids,
                    cell_summaries=cell_summaries,
                    factor_definitions=recipe.factor_definitions,
                    source_snapshots=recipe.source_snapshots,
                    validity_policy_id=recipe.validity_policy_id,
                    project_id=recipe.project_id,
                    dimensions=recipe.dimensions,
                )
        else:
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Dataset cell summaries artifact is missing: {dataset.dataset_id}",
            )
        if self._recipe_has_aoi_scope(recipe):
            source_rows = [
                row
                for row in source_rows
                if not self._is_unmapped_aoi(row) or self._is_structural_missing_cell(row)
            ]
        projection = build_recording_wide_projection(
            source_rows,
            factor_definitions=tuple(getattr(recipe, "factor_definitions", ()) or ()),
            metric_ids=tuple(descriptor.metric_id for descriptor in descriptors),
            metric_units={descriptor.metric_id: descriptor.unit for descriptor in descriptors},
            include_recording=self._recipe_includes_recording(recipe),
            include_session=self._recipe_includes_session(recipe),
            include_aoi=self._recipe_has_aoi_scope(recipe),
            selected_aoi_ids=tuple(getattr(recipe, "selected_aoi_ids", ()) or ()),
            aoi_display_names=self._load_aoi_display_names(
                str(getattr(dataset, "project_id", "") or "")
            ),
            offset=offset,
            limit=limit,
            recipe_sha256=str(getattr(recipe, "recipe_sha256", "") or ""),
        )
        return StatisticsDatasetPreviewPage(
            dataset_id=str(dataset.dataset_id),
            columns=tuple(projection.fieldnames()),
            rows=tuple(dict(row) for row in projection.rows),
            offset=projection.offset,
            limit=projection.limit,
            total_rows=projection.total_rows,
            artifact=REPRESENTATION_RECORDING_WIDE,
            representation=projection.representation,
            fingerprint=projection.fingerprint,
            has_more=projection.has_more,
            column_metadata=tuple(
                {
                    "code": column.code,
                    "label": column.label,
                    "kind": column.kind,
                    "metric_id": column.metric_id,
                    "unit": column.unit,
                    "condition_id": column.condition_id,
                    "factor_levels": [list(pair) for pair in column.factor_levels],
                    "aoi_id": column.aoi_id,
                }
                for column in projection.columns
            ),
        )

    def export_dataset(
        self,
        project_id: str,
        dataset_id: str,
        options: StatisticsDatasetExportOptions,
        cancellation: Any = None,
    ) -> StatisticsDatasetExportReceipt:
        """Export an immutable dataset without invoking a result/computation path."""

        output_directory = str(options.output_directory or "").strip()
        if not output_directory:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "An explicit output directory is required for dataset export.",
            )
        profile = options.export_profile
        requested_layout = str(profile.representation or options.layout or "analysis_ready").strip().lower()
        layout_aliases = {
            # ``long``/``wide`` were the v2 wire spellings.  Long was the
            # metric/value interchange table, so preserve that meaning for
            # old callers; the new explicit names are the only way to ask
            # for the v3 cell projection.
            "long": "fully_long",
            "wide": "psychology_wide",
        }
        layout = layout_aliases.get(requested_layout, requested_layout)
        if layout not in {"analysis_ready", "psychology_wide", "fully_long", "per_metric_long"}:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"Unsupported dataset export representation: {profile.representation}",
            )
        missing_encoding = str(profile.missing_encoding or "blank").strip()
        missing_encoding_key = missing_encoding.casefold()
        missing_tokens = {
            "blank": "",
            "na": "NA",
            "nan": "NaN",
        }
        if missing_encoding_key not in missing_tokens:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Unsupported missing-value encoding; choose blank, NA or NaN.",
            )
        missing_token = missing_tokens[missing_encoding_key]
        try:
            valid_project_id = validate_id(str(project_id), IdKind.PROJECT)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error

        export_id = f"STATEXPORT_{new_ulid()}"
        receipt_path = (
            self.store.filesystem_store.workspace_root
            / "projects"
            / valid_project_id
            / "derived"
            / "statistics"
            / "exports"
            / f"{export_id}.json"
        )

        is_single_csv_export = (
            layout in {"analysis_ready", "analysis"}
            and (
                not options.include_manifest
                or str(output_directory).lower().endswith(".csv")
            )
        )

        if is_single_csv_export:
            if str(output_directory).lower().endswith(".csv"):
                target_csv = Path(output_directory).expanduser().resolve()
                user_export_dir = target_csv.parent
            else:
                user_export_dir = Path(output_directory).expanduser().resolve()
                project_name = (
                    str(getattr(options, "project_name", "") or "").strip()
                    or self._load_project_name(valid_project_id)
                )
                safe_name = self._sanitize_export_stem(project_name)
                target_csv = user_export_dir / f"{safe_name}_analysis.csv"

            staging_csv = user_export_dir / f".{export_id}.tmp.csv"
            bundle_staging = user_export_dir / f".{export_id}.rtgct-staging"
            bundle_target = user_export_dir / f"{target_csv.stem}_{export_id}_rtgct_bundle"
            bundle_stage_exists = False
            bundle_target_committed = False
            ensure_path_budget(
                (
                    user_export_dir, target_csv, staging_csv, receipt_path,
                    *((bundle_staging, bundle_target) if options.include_rtgct_bundle else ()),
                ),
                operation="export Statistics analysis dataset",
            )
            dataset = self.store.load_dataset(project_id, dataset_id)
            recipe = self.store.load_recipe_for_project(
                project_id,
                dataset.recipe_id,
                dataset.recipe_revision_id,
            )
            canonical_rows = self._dataset_long_rows(dataset, recipe)
            transition_metric_ids = {
                "aoi_transition_count",
                "aoi_transition_probability",
            }
            has_transition_metrics = any(
                str(metric_id) in transition_metric_ids
                for metric_id in recipe.feature_ids
            )
            transition_rows = (
                self._dataset_fully_long_rows(dataset, recipe)
                if has_transition_metrics
                else None
            )
            aoi_names = self._load_aoi_display_names(project_id)
            fields, output_rows = self._user_facing_analysis_dataset(
                canonical_rows,
                recipe,
                aoi_names,
                transition_rows,
            )
            user_export_dir.mkdir(parents=True, exist_ok=True)
            try:
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                with open(staging_csv, "w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
                    writer.writeheader()
                    for row_data in output_rows:
                        writer.writerow({k: ("" if v is None else v) for k, v in row_data.items()})
                bundle_checksums: dict[str, str] = {}
                if options.include_rtgct_bundle:
                    if bundle_staging.exists():
                        shutil.rmtree(bundle_staging, ignore_errors=True)
                    bundle_stage_exists = True
                    bundle_checksums = self._write_rtgct_bundle(
                        dataset=dataset,
                        recipe=recipe,
                        target_directory=bundle_staging,
                        cancellation=cancellation,
                    )
                    if cancellation is not None and cancellation.is_cancel_requested():
                        raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                    os.replace(bundle_staging, bundle_target)
                    bundle_target_committed = True
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                os.replace(staging_csv, target_csv)
                checksum = self._sha256_file(target_csv)
                artifact_checksums = {target_csv.name: checksum}
                if bundle_stage_exists:
                    artifact_checksums.update({
                        f"{bundle_target.name}/{name}": value
                        for name, value in bundle_checksums.items()
                    })
                receipt = StatisticsDatasetExportReceipt(
                    export_id=export_id,
                    dataset_id=dataset.dataset_id,
                    output_directory=str(user_export_dir),
                    manifest_path=str(receipt_path),
                    artifact_checksums=artifact_checksums,
                )
                return self.store.commit_dataset_export_receipt(project_id, receipt)
            except Exception:
                if staging_csv.exists():
                    staging_csv.unlink(missing_ok=True)
                if bundle_stage_exists and bundle_staging.exists():
                    shutil.rmtree(bundle_staging, ignore_errors=True)
                if bundle_target_committed and bundle_target.exists():
                    shutil.rmtree(bundle_target, ignore_errors=True)
                raise

        target_root = Path(output_directory).expanduser().resolve()
        target = target_root / export_id
        staging = target_root / f".{export_id}.staging"
        export_names = (
            "analysis_cells.csv",
            "analysis_long.csv",
            "analysis_fully_long.csv",
            "analysis_cells.parquet",
            "analysis_wide.parquet",
            "analysis_fully_long.parquet",
            "analysis.sps",
            "analysis_wide.csv",
            "data_dictionary.csv",
            "conditions.csv",
            "exclusion_report.csv",
            "unmapped_observations.csv",
            "quality_report.csv",
            "README.md",
            "provenance_manifest.json",
        )
        if options.include_rtgct_bundle:
            export_names += ("rtgct_bundle",)
        planned_paths = [
            target_root,
            target,
            staging,
            receipt_path,
            receipt_path.parent / ".tmp_12345678.tmp.json",
        ]
        for name in export_names:
            planned_paths.extend((staging / name, target / name))
        ensure_path_budget(planned_paths, operation="export Statistics dataset")

        dataset = self.store.load_dataset(project_id, dataset_id)
        recipe = self.store.load_recipe_for_project(
            project_id,
            dataset.recipe_id,
            dataset.recipe_revision_id,
        )
        canonical = self._dataset_is_canonical(dataset)
        # An omitted representation on the v2 options object is retained for
        # backward compatibility as an interchange export.  Any explicit
        # request for analysis-ready or wide must stop with a structured
        # rebuild signal; silently relabelling metric/value rows is unsafe.
        if (
            not canonical
            and "profile" not in options.model_fields_set
            and "layout" not in options.model_fields_set
            and options.representation is None
        ):
            requested_layout = "fully_long"
            layout = "fully_long"
        if not canonical and layout != "fully_long":
            raise HeadGazeError(
                ErrorCode.LEGACY_DATASET_REBUILD_REQUIRED,
                "This immutable analysis-dataset/v2 dataset is readable only as Fully Long interchange data. Rebuild a v3 dataset before requesting Analysis-ready or Psychology Wide output.",
                {
                    "dataset_id": dataset.dataset_id,
                    "dataset_schema": dataset.artifact_schema_version,
                    "requested_representation": layout,
                    "required_action": "REBUILD_V3_DATASET",
                },
                recoverable=True,
                suggested_action="Rebuild a v3 analysis dataset from the saved recipe, then export again.",
            )
        canonical_rows = self._dataset_long_rows(dataset, recipe)
        fully_long_rows = self._dataset_fully_long_rows(dataset, recipe)
        readiness = self.validate_dataset_readiness(
            project_id,
            dataset.dataset_id,
            profile=profile,
            _internal=True,
        )
        if layout not in {"fully_long", "per_metric_long"} and readiness.error_count:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Dataset is not ready for the requested analysis projection: "
                + "; ".join(item.code for item in readiness.findings if item.severity == ValidationSeverity.ERROR),
                {
                    "findings": [item.model_dump(mode="json") for item in readiness.findings],
                    "requested_representation": layout,
                },
                recoverable=True,
                suggested_action="Resolve the blocking dataset findings or export Fully Long for audit/interchange.",
            )
        analysis_ready_rows: list[dict[str, Any]] = []
        analysis_ready_fields: list[str] = []
        wide_rows: list[dict[str, Any]] | None = None
        wide_fields: list[str] | None = None
        wide_column_map: list[dict[str, str]] = []
        if canonical:
            self._validate_cell_schema(canonical_rows, recipe)
            canonical_fields = self._cell_field_order(canonical_rows, recipe)
            self._validate_long_schema(fully_long_rows)
            fully_long_fields = self._long_field_order(fully_long_rows)
            if layout in {"fully_long", "per_metric_long"}:
                primary_rows = fully_long_rows
                primary_fields = fully_long_fields
            else:
                analysis_ready_rows = self._public_cell_rows(
                    canonical_rows,
                    recipe,
                    self._load_aoi_display_names(project_id),
                )
                analysis_ready_fields = self._public_cell_field_order(
                    analysis_ready_rows,
                    recipe,
                )
                if layout == "psychology_wide":
                    wide_rows, wide_fields, wide_column_map = self._wide_cell_rows(
                        [
                            row for row in canonical_rows
                            if not self._is_unmapped_aoi(row)
                            or self._is_structural_missing_cell(row)
                        ]
                        if self._recipe_has_aoi_scope(recipe)
                        else canonical_rows,
                        recipe,
                        self._load_aoi_display_names(project_id),
                    )
                    primary_rows = wide_rows
                    primary_fields = wide_fields
                else:
                    primary_rows = analysis_ready_rows
                    primary_fields = analysis_ready_fields
        else:
            # Historical v2 datasets have no canonical artifact.  Their
            # ``analysis_long`` file is already the fully-long interchange
            # representation; preserve that behavior for old API clients.
            self._validate_long_schema(canonical_rows)
            canonical_fields = self._long_field_order(canonical_rows)
            fully_long_rows = canonical_rows
            fully_long_fields = canonical_fields
            primary_rows = canonical_rows
            primary_fields = canonical_fields
        effective_representation = (
            "per_metric_long"
            if layout == "per_metric_long"
            else layout if canonical else "fully_long"
        )
        try:
            target_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"Export directory is not writable: {target_root}",
            ) from error

        staging.mkdir(parents=False, exist_ok=False)
        committed_target = False
        try:
            def check_cancelled() -> None:
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_CANCELLED,
                        "Statistics export was cancelled.",
                    )

            check_cancelled()

            if layout == "per_metric_long":
                metric_descriptors = self.compiler.selected_metrics(recipe.feature_ids)
                if not metric_descriptors:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_EXPORT_FAILED,
                        "The saved recipe has no available metric to export.",
                    )
                factor_definitions = tuple(recipe.factor_definitions)
                snapshot_names = {
                    str(snapshot.recording_id): str(
                        getattr(snapshot, "recording_name", "")
                        or getattr(snapshot, "participant_id", "")
                        or snapshot.recording_id
                    )
                    for snapshot in recipe.source_snapshots
                }
                aoi_names = self._load_aoi_display_names(project_id)
                identity_fields = [
                    "recording_name", "recording_id", "condition_id",
                    "factor_id", "factor_name", "level_id", "level_name",
                ]
                include_aoi = self._recipe_has_aoi_dimension(recipe)
                if include_aoi:
                    identity_fields.extend((
                        "aoi_id", "aoi_name", "aoi_assignment_status",
                        "aoi_missing_reason",
                    ))
                export_fields = [
                    *identity_fields,
                    *(("from_aoi", "to_aoi") if include_aoi else ()),
                    "metric_id",
                    "metric_value",
                    "metric_unit",
                    "metric_status",
                    "missing_reason",
                    "denominator_value",
                    "denominator_unit",
                ]
                output_checksums: dict[str, str] = {}
                for descriptor in metric_descriptors:
                    check_cancelled()
                    metric_id = str(descriptor.metric_id)
                    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", metric_id):
                        raise HeadGazeError(
                            ErrorCode.STATISTICS_EXPORT_FAILED,
                            f"Metric ID cannot be used safely as a filename: {metric_id}",
                        )
                    metric_rows: list[dict[str, Any]] = []
                    for source_row in fully_long_rows:
                        if str(source_row.get("metric_id") or "") != metric_id:
                            continue
                        if self._exclude_per_metric_unmapped_row(
                            recipe, source_row, metric_id
                        ):
                            continue
                        recording_id = str(source_row.get("recording_id") or "")
                        recording_name = str(
                            source_row.get("recording_name")
                            or snapshot_names.get(recording_id)
                            or recording_id
                        )
                        projected: dict[str, Any] = {
                            "recording_name": recording_name,
                            "recording_id": recording_id,
                            "condition_id": (
                                source_row.get("condition_id")
                                or source_row.get("epoch_label_id")
                            ),
                            "from_aoi": source_row.get("from_aoi"),
                            "to_aoi": source_row.get("to_aoi"),
                            "metric_version": source_row.get("metric_version") or descriptor.version,
                            "calculation_version": source_row.get("calculation_version") or descriptor.producer_version,
                        }
                        factor_rows: list[dict[str, Any]] = []
                        for factor in factor_definitions:
                            factor_id = str(factor.factor_id)
                            level_id = source_row.get(f"factor_{factor_id}")
                            if level_id in (None, ""):
                                continue
                            level = next(
                                (
                                    item for item in factor.levels
                                    if str(item.level_id) == str(level_id)
                                ),
                                None,
                            )
                            factor_rows.append({
                                "factor_id": factor_id,
                                "factor_name": factor.display_name,
                                "level_id": level_id,
                                "level_name": level.display_name if level is not None else None,
                            })
                        if not factor_rows:
                            factor_rows.append({
                                "factor_id": None,
                                "factor_name": None,
                                "level_id": None,
                                "level_name": None,
                            })
                        if include_aoi:
                            aoi_id = source_row.get("aoi_id")
                            projected.update({
                                "aoi_id": aoi_id,
                                "aoi_name": (
                                    aoi_names.get(str(aoi_id), str(aoi_id))
                                    if aoi_id not in (None, "", "UNMAPPED")
                                    else aoi_id
                                ),
                                "aoi_assignment_status": source_row.get("aoi_assignment_status"),
                                "aoi_missing_reason": source_row.get("aoi_missing_reason"),
                            })
                        status = str(source_row.get("value_status") or "MISSING")
                        projected.update({
                            "metric_id": metric_id,
                            "metric_value": (
                                source_row.get("value") if status == "OBSERVED" else None
                            ),
                            "metric_unit": source_row.get("unit") or descriptor.unit,
                            "metric_status": status,
                            "missing_reason": source_row.get("missing_reason"),
                            "denominator_value": source_row.get("denominator_value"),
                            "denominator_unit": source_row.get("denominator_unit"),
                        })
                        # Factor/level is a row dimension in this long
                        # projection. A composite Epoch condition can carry
                        # several assignments, so preserve each saved pair
                        # as its own row with the same condition identity.
                        metric_rows.extend(
                            {**projected, **factor_row} for factor_row in factor_rows
                        )
                    file_name = f"{metric_id}.csv"
                    self._write_csv(
                        staging / file_name,
                        metric_rows,
                        export_fields,
                        missing_token=missing_token,
                    )
                    output_checksums[file_name] = self._sha256_file(staging / file_name)
                check_cancelled()
                os.replace(staging, target)
                committed_target = True
                receipt = StatisticsDatasetExportReceipt(
                    export_id=export_id,
                    dataset_id=dataset.dataset_id,
                    output_directory=str(target),
                    # The internal project receipt is the only provenance
                    # object; the user-selected output directory has metric
                    # CSV files only.
                    manifest_path=str(receipt_path),
                    artifact_checksums=output_checksums,
                )
                return self.store.commit_dataset_export_receipt(project_id, receipt)

            files: list[str] = []
            artifact_metadata: dict[str, dict[str, Any]] = {}
            # Ancillary files explain the primary table and are therefore
            # mandatory even for old callers that still send false checkbox
            # values.  Keep the fields on the request for wire compatibility.
            include_dictionary = include_exclusions = include_readme = True
            if canonical and layout != "fully_long":
                # Canonical v3's public analysis-ready projection gets an
                # unambiguous name.  ``analysis_long.csv`` remains a tested
                # compatibility alias with byte-identical contents for older
                # consumers, but both files are truthfully cell-long.
                check_cancelled()
                for file_name in ("analysis_cells.csv", "analysis_long.csv"):
                    self._write_csv(
                        staging / file_name,
                        analysis_ready_rows,
                        analysis_ready_fields,
                        missing_token=missing_token,
                    )
                    files.append(file_name)
                    artifact_metadata[file_name] = {
                        "row_count": len(analysis_ready_rows),
                        "columns": analysis_ready_fields,
                        "representation": "analysis_ready",
                    }
                # A canonical bundle keeps the old measure/value view as an
                # explicit interchange artifact.  It is never the primary
                # Page9 preview or the recommended analysis-ready file.
                if canonical and layout != "fully_long":
                    self._write_csv(
                        staging / "analysis_fully_long.csv",
                        fully_long_rows,
                        fully_long_fields,
                        missing_token=missing_token,
                    )
                    files.append("analysis_fully_long.csv")
                    artifact_metadata["analysis_fully_long.csv"] = {
                        "row_count": len(fully_long_rows),
                        "columns": fully_long_fields,
                        "representation": "fully_long",
                    }
            elif layout == "fully_long" or options.include_long:
                check_cancelled()
                self._write_csv(
                    staging / "analysis_long.csv",
                    primary_rows,
                    primary_fields,
                    missing_token=missing_token,
                )
                files.append("analysis_long.csv")
                artifact_metadata["analysis_long.csv"] = {
                    "row_count": len(primary_rows),
                    "columns": primary_fields,
                    "representation": "fully_long",
                }
            native_writer_available = False
            effective_file_format = "csv"
            target_software = str(profile.target_software or "general_csv").casefold()
            requested_format = str(profile.file_format or "csv").casefold()
            if requested_format == "parquet" or target_software in {"r", "python"}:
                check_cancelled()
                if canonical and layout != "fully_long":
                    self._write_table(
                        staging / "analysis_cells.parquet",
                        analysis_ready_rows,
                        fieldnames=analysis_ready_fields,
                    )
                    files.append("analysis_cells.parquet")
                    artifact_metadata["analysis_cells.parquet"] = {
                        "row_count": len(analysis_ready_rows),
                        "columns": analysis_ready_fields,
                        "representation": "analysis_ready",
                    }
                    if layout == "psychology_wide" and wide_rows is not None and wide_fields is not None:
                        self._write_table(
                            staging / "analysis_wide.parquet",
                            wide_rows,
                            fieldnames=wide_fields,
                        )
                        files.append("analysis_wide.parquet")
                        artifact_metadata["analysis_wide.parquet"] = {
                            "row_count": len(wide_rows),
                            "columns": wide_fields,
                            "representation": "psychology_wide",
                        }
                else:
                    self._write_table(
                        staging / "analysis_fully_long.parquet",
                        fully_long_rows,
                        fieldnames=fully_long_fields,
                    )
                    files.append("analysis_fully_long.parquet")
                    artifact_metadata["analysis_fully_long.parquet"] = {
                        "row_count": len(fully_long_rows),
                        "columns": fully_long_fields,
                        "representation": "fully_long",
                    }
                effective_file_format = "parquet"
            if requested_format in {"sav", "spss"} or target_software == "spss":
                # pyreadstat is intentionally optional.  The current runtime
                # has no compatible build, so emit a truthful CSV + SPSS
                # syntax fallback rather than a misleading empty .sav file.
                check_cancelled()
                script = self._spss_import_script(
                    primary_file=(
                        "analysis_wide.csv"
                        if layout == "psychology_wide"
                        else
                        "analysis_cells.csv"
                        if canonical and layout != "fully_long"
                        else "analysis_long.csv"
                    ),
                    fields=primary_fields,
                )
                (staging / "analysis.sps").write_text(script, encoding="utf-8")
                files.append("analysis.sps")
                artifact_metadata["analysis.sps"] = {"row_count": 0, "columns": []}
                effective_file_format = "csv"
                native_writer_available = False
            if options.include_wide or layout == "psychology_wide":
                check_cancelled()
                if canonical:
                    if wide_rows is None or wide_fields is None:
                        wide_rows, wide_fields, wide_column_map = self._wide_cell_rows(
                            (
                                [
                                    row for row in canonical_rows
                                    if not self._is_unmapped_aoi(row)
                                    or self._is_structural_missing_cell(row)
                                ]
                                if self._recipe_has_aoi_scope(recipe)
                                else canonical_rows
                            ),
                            recipe,
                            self._load_aoi_display_names(project_id),
                        )
                else:
                    wide_rows, wide_fields = self._wide_rows(canonical_rows)
                    wide_column_map = []
                self._validate_wide_variable_names(wide_fields)
                self._write_csv(
                    staging / "analysis_wide.csv",
                    wide_rows,
                    wide_fields,
                    missing_token=missing_token,
                )
                files.append("analysis_wide.csv")
                artifact_metadata["analysis_wide.csv"] = {
                    "row_count": len(wide_rows),
                    "columns": wide_fields,
                    "representation": "psychology_wide",
                }
                if wide_column_map:
                    # Persist the stable variable-code mapping so a renamed
                    # display name can never silently change a column's
                    # identity for downstream consumers.
                    column_map_fields = [
                        "variable_code", "source_name", "metric_id", "aoi_id",
                        "aoi_name", "condition_id", "epoch_identity", "factor_tokens",
                    ]
                    self._write_csv(
                        staging / "column_map.csv",
                        wide_column_map,
                        column_map_fields,
                        missing_token=missing_token,
                    )
                    files.append("column_map.csv")
                    artifact_metadata["column_map.csv"] = {
                        "row_count": len(wide_column_map),
                        "columns": column_map_fields,
                    }

            if include_dictionary:
                check_cancelled()
                dictionary_rows = self._artifact_rows(
                    dataset.data_dictionary_path,
                    fallback=self.compiler.data_dictionary_rows(
                        recipe.feature_ids,
                        factor_definitions=recipe.factor_definitions,
                        dimensions=recipe.dimensions,
                        aggregation=recipe.aggregation,
                        canonical=canonical,
                    ),
                )
                dictionary_fields = self._union_field_order(dictionary_rows)
                self._write_csv(
                    staging / "data_dictionary.csv",
                    dictionary_rows,
                    dictionary_fields,
                    missing_token=missing_token,
                )
                files.append("data_dictionary.csv")
                artifact_metadata["data_dictionary.csv"] = {
                    "row_count": len(dictionary_rows),
                    "columns": dictionary_fields,
                }

            conditions = [
                {
                    "factor_id": factor.factor_id,
                    "factor_name": factor.display_name,
                    "source_kind": factor.source_kind,
                    "role": factor.role,
                    "level_id": level.level_id,
                    "level_name": level.display_name,
                    "level_order": level.order,
                }
                for factor in recipe.factor_definitions
                for level in factor.levels
            ]
            check_cancelled()
            condition_fields = self._union_field_order(conditions, (
                "factor_id", "factor_name", "source_kind", "role", "level_id", "level_name", "level_order"
            ))
            self._write_csv(
                staging / "conditions.csv",
                conditions,
                condition_fields,
                missing_token=missing_token,
            )
            files.append("conditions.csv")
            artifact_metadata["conditions.csv"] = {
                "row_count": len(conditions),
                "columns": condition_fields,
            }

            # Provenance: every pinned source snapshot with its immutable
            # revisions, so a bundle can be traced without re-opening the
            # project.  Required provenance is never omitted.
            check_cancelled()
            source_rows_out = [
                {
                    "recording_id": snapshot.recording_id,
                    "participant_id": snapshot.participant_id,
                    "analysis_source_id": snapshot.analysis_source_id,
                    "analysis_source_kind": snapshot.analysis_source_kind,
                    "event_run_id": snapshot.event_run_id,
                    "event_run_state": snapshot.event_run_state,
                    "mapping_version_id": snapshot.mapping_version_id or "",
                    "mapping_lineage_revision_id": snapshot.mapping_lineage_revision_id,
                    "epoch_revision_id": snapshot.epoch_revision_id or "",
                    "epoch_v2_revision_id": snapshot.epoch_v2_revision_id or "",
                    "epoch_v2_revision_status": snapshot.epoch_v2_revision_status or "",
                    "epoch_design_revision_id": snapshot.epoch_design_revision_id or "",
                    "membership_policy": snapshot.epoch_membership_policy,
                    "video_sha256": snapshot.video_sha256,
                    "total_frames": snapshot.total_frames,
                }
                for snapshot in recipe.source_snapshots
            ]
            source_fields = self._union_field_order(source_rows_out, (
                "recording_id", "participant_id", "analysis_source_id", "analysis_source_kind",
                "event_run_id", "event_run_state", "mapping_version_id", "mapping_lineage_revision_id",
                "epoch_revision_id", "epoch_v2_revision_id", "epoch_v2_revision_status",
                "epoch_design_revision_id", "membership_policy", "video_sha256", "total_frames",
            ))
            self._write_csv(
                staging / "sources.csv",
                source_rows_out,
                source_fields,
                missing_token=missing_token,
            )
            files.append("sources.csv")
            artifact_metadata["sources.csv"] = {
                "row_count": len(source_rows_out),
                "columns": source_fields,
            }

            # Epoch V2 section intervals actually present in the canonical
            # rows.  Omitted for datasets without V2 sections (the column
            # map covers the wide case; provenance stays mandatory).
            section_rows_out: list[dict[str, Any]] = []
            seen_sections: set[tuple[str, str]] = set()
            for row in canonical_rows:
                section_id = str(row.get("section_id") or "")
                if not section_id:
                    continue
                key = (str(row.get("recording_id") or ""), section_id)
                if key in seen_sections:
                    continue
                seen_sections.add(key)
                interval = row.get("section_interval_us") or (None, None)
                section_rows_out.append({
                    "recording_id": row.get("recording_id"),
                    "section_id": section_id,
                    "condition_id": row.get("section_condition_id") or "",
                    "start_frame_idx": row.get("frame_idx"),
                    "end_frame_idx": row.get("frame_idx"),
                    "start_time_us": interval[0],
                    "end_time_exclusive_us": interval[1],
                })
            if section_rows_out:
                # Section boundaries come from the pinned revision identity
                # carried on the rows; per-row frame fields are only a floor.
                section_fields = [
                    "recording_id", "section_id", "condition_id",
                    "start_frame_idx", "end_frame_idx", "start_time_us", "end_time_exclusive_us",
                ]
                self._write_csv(
                    staging / "sections.csv",
                    section_rows_out,
                    section_fields,
                    missing_token=missing_token,
                )
                files.append("sections.csv")
                artifact_metadata["sections.csv"] = {
                    "row_count": len(section_rows_out),
                    "columns": section_fields,
                }

            if include_exclusions:
                check_cancelled()
                exclusions = self._artifact_rows(
                    dataset.exclusion_report_path,
                    fallback=self._artifact_rows(dataset.quality_report_path, fallback=[]),
                )
                exclusion_fields = self._union_field_order(exclusions, tuple(EXCLUSION_REPORT_FIELDS))
                self._write_csv(
                    staging / "exclusion_report.csv",
                    exclusions,
                    exclusion_fields,
                    missing_token=missing_token,
                )
                files.append("exclusion_report.csv")
                artifact_metadata["exclusion_report.csv"] = {
                    "row_count": len(exclusions),
                    "columns": exclusion_fields,
                }

            if canonical:
                check_cancelled()
                unmapped_rows = self._artifact_rows(
                    dataset.unmapped_observations_path,
                    fallback=(
                        [
                            row
                            for row in canonical_rows
                            if self._is_unmapped_aoi(row)
                            and not self._is_structural_missing_cell(row)
                        ]
                        if self._recipe_has_aoi_scope(recipe)
                        else []
                    ),
                )
                unmapped_fields = self._union_field_order(
                    unmapped_rows,
                    tuple(UNMAPPED_OBSERVATION_FIELDS),
                )
                self._write_csv(
                    staging / "unmapped_observations.csv",
                    unmapped_rows,
                    unmapped_fields,
                    missing_token=missing_token,
                )
                files.append("unmapped_observations.csv")
                artifact_metadata["unmapped_observations.csv"] = {
                    "row_count": len(unmapped_rows),
                    "columns": unmapped_fields,
                    "representation": "quality_audit",
                }

            check_cancelled()
            quality = self._artifact_rows(dataset.quality_report_path, fallback=[])
            quality_fields = self._union_field_order(quality, tuple(QUALITY_REPORT_FIELDS))
            self._write_csv(
                staging / "quality_report.csv",
                quality,
                quality_fields,
                missing_token=missing_token,
            )
            files.append("quality_report.csv")
            artifact_metadata["quality_report.csv"] = {
                "row_count": len(quality),
                "columns": quality_fields,
            }

            if include_readme:
                check_cancelled()
                (staging / "README.md").write_text(
                    "# Analysis dataset export\n\n"
                    f"- Dataset: `{dataset.dataset_id}`\n"
                    f"- Recipe revision: `{dataset.recipe_id}/{dataset.recipe_revision_id}`\n"
                    f"- Target software: `{profile.target_software}`\n"
                    f"- Statistical use: `{profile.statistical_use}`\n"
                    f"- Requested representation: `{layout}`\n"
                    f"- Effective representation: `{effective_representation}`\n"
                    f"- File format: `{profile.file_format}` (CSV bundle is always included)\n"
                    + (
                        "- `analysis_wide.csv` is the primary one-row-per-subject Psychology Wide table; `analysis_cells.csv` remains the cell-level companion.\n"
                        if canonical and layout == "psychology_wide"
                        else
                        "- `analysis_cells.csv` is the primary one-row-per-analysis-cell table; `analysis_long.csv` is a compatibility alias.\n"
                        if canonical and layout != "fully_long"
                        else "- `analysis_long.csv` is the fully-long interchange representation.\n"
                    )
                    + (
                        "- `analysis_fully_long.csv` is retained as an interchange/audit view.\n"
                        if canonical and layout != "fully_long"
                        else ""
                    )
                    + "- `data_dictionary.csv`, `conditions.csv`, `quality_report.csv`, `exclusion_report.csv`, `unmapped_observations.csv` (when canonical), this README, and the provenance manifest are always included.\n"
                    + "- This bundle contains descriptive analysis-ready data only; "
                    "inferential statistics are not computed by HMET.\n",
                    encoding="utf-8",
                )
                files.append("README.md")
                artifact_metadata["README.md"] = {"row_count": 0, "columns": []}

            if options.include_rtgct_bundle:
                check_cancelled()
                bundle_checksums = self._write_rtgct_bundle(
                    dataset=dataset,
                    recipe=recipe,
                    target_directory=staging / "rtgct_bundle",
                    cancellation=cancellation,
                )
                files.extend(
                    f"rtgct_bundle/{name}"
                    for name in bundle_checksums
                )

            checksums = {
                name: self._sha256_file(staging / name)
                for name in files
                if (staging / name).exists()
            }
            manifest = {
                "schema_version": (
                    self.compiler.canonical_artifact_schema_version
                    if canonical
                    else self.compiler.artifact_schema_version
                ),
                "export_id": export_id,
                "project_id": project_id,
                "dataset_id": dataset.dataset_id,
                "recipe_id": dataset.recipe_id,
                "recipe_revision_id": dataset.recipe_revision_id,
                "analysis_schema_hash": dataset.analysis_schema_hash,
                "layout": layout,
                "requested_layout": requested_layout,
                "requested_representation": layout,
                "effective_representation": effective_representation,
                "target_software": profile.target_software,
                "export_target": profile.target_software,
                "file_format_requested": profile.file_format,
                "file_format_effective": effective_file_format,
                "statistical_use": profile.statistical_use,
                "row_count": len(primary_rows),
                "columns": primary_fields,
                "primary_representation": (
                    effective_representation
                ),
                "canonical_row_count": len(canonical_rows) if canonical else None,
                "fully_long_row_count": len(fully_long_rows),
                "fully_long_columns": fully_long_fields,
                "source_snapshots": [
                    item.model_dump(mode="json") for item in recipe.source_snapshots
                ],
                "metric_ids": [item.metric_id for item in self.compiler.selected_metrics(recipe.feature_ids)],
                "artifact_checksums": checksums,
                "artifact_metadata": {
                    name: {
                        **artifact_metadata.get(name, {}),
                        "sha256": checksum,
                    }
                    for name, checksum in checksums.items()
                },
                "validity_policy_id": dataset.validity_policy_id,
                "not_applicable_count": dataset.not_applicable_count,
                "missing_encoding": missing_encoding,
                "native_writer_available": native_writer_available,
                "readiness_findings": [
                    finding.model_dump(mode="json")
                    for finding in readiness.findings
                ],
                "exclusion_policy": "ROW_FILTER_OR_ASSIGNMENT",
                "missing_value_semantics": {
                    "zero": "zero_observed",
                    "missing": "no_valid_observations",
                    "excluded": "cell_excluded_or_assignment_policy",
                    "not_applicable": "required AOI or cell is absent",
                    "unavailable": "metric_not_selected_or_not_supported",
                },
                "compiler_version": (
                    self.compiler.canonical_artifact_schema_version
                    if canonical
                    else self.compiler.artifact_schema_version
                ),
                "software_version": "1.0.0",
                "created_at_utc": utc_now_iso(),
            }
            # A provenance manifest is part of the dataset-only contract.  A
            # caller may hide the checkbox in the UI for compatibility, but
            # an export without the manifest would not be reproducible.
            (staging / "provenance_manifest.json").write_text(
                json.dumps(manifest, indent=2, ensure_ascii=True),
                encoding="utf-8",
            )
            files.append("provenance_manifest.json")
            check_cancelled()
            os.replace(staging, target)
            committed_target = True
            receipt = StatisticsDatasetExportReceipt(
                export_id=export_id,
                dataset_id=dataset.dataset_id,
                output_directory=str(target),
                manifest_path=str(target / "provenance_manifest.json"),
                artifact_checksums=checksums,
            )
            # Keep a small immutable index under the project so a reopened
            # Page9 can recover the latest export receipt without scanning a
            # user-selected output directory.  The exported bundle itself is
            # already committed atomically; if the receipt cannot be indexed,
            # remove this newly-created bundle rather than reporting a false
            # successful export.
            return self.store.commit_dataset_export_receipt(project_id, receipt)
        except Exception:
            if committed_target:
                shutil.rmtree(target, ignore_errors=True)
            else:
                self.store.abort_dataset(staging)
            raise

    def _dataset_is_canonical(self, dataset: StatisticsDataset) -> bool:
        """Return whether a dataset has the v3 one-row-per-cell artifact."""

        if str(getattr(dataset, "artifact_schema_version", "")) == self.compiler.canonical_artifact_schema_version:
            return True
        path_value = getattr(dataset, "analysis_cell_path", None)
        return bool(path_value and Path(path_value).exists())

    def _dataset_long_rows(
        self,
        dataset: StatisticsDataset,
        recipe: StatisticsDatasetRecipe,
    ) -> list[dict[str, Any]]:
        if self._dataset_is_canonical(dataset):
            cell_path = Path(dataset.analysis_cell_path) if dataset.analysis_cell_path else None
            if cell_path is not None and cell_path.exists():
                return pq.read_table(cell_path).to_pylist()
            # A v3 manifest written by an early migration may not have
            # persisted the optional path.  Rebuild the canonical projection
            # from its immutable cell summaries rather than falling back to
            # metric/value rows.
            cell_path = Path(dataset.cell_summaries_path)
            if cell_path.exists():
                cell_summaries = self._apply_validity_policy(
                    pq.read_table(cell_path).to_pylist(),
                    recipe,
                )
                return self.compiler.build_analysis_cell_rows(
                    dataset_id=dataset.dataset_id,
                    recipe_id=dataset.recipe_id,
                    recipe_revision_id=dataset.recipe_revision_id,
                    analysis_schema_hash=dataset.analysis_schema_hash,
                    feature_ids=recipe.feature_ids,
                    cell_summaries=cell_summaries,
                    factor_definitions=recipe.factor_definitions,
                    source_snapshots=recipe.source_snapshots,
                    validity_policy_id=recipe.validity_policy_id,
                    project_id=recipe.project_id,
                    dimensions=recipe.dimensions,
                )
        path = Path(dataset.analysis_long_path) if dataset.analysis_long_path else None
        if path is not None and path.exists():
            return pq.read_table(path).to_pylist()
        cell_path = Path(dataset.cell_summaries_path)
        if not cell_path.exists():
            return []
        cell_summaries = self._apply_validity_policy(
            pq.read_table(cell_path).to_pylist(),
            recipe,
        )
        return self.compiler.build_analysis_long_rows(
            dataset_id=dataset.dataset_id,
            recipe_id=dataset.recipe_id,
            recipe_revision_id=dataset.recipe_revision_id,
            analysis_schema_hash=dataset.analysis_schema_hash,
            feature_ids=recipe.feature_ids,
            cell_summaries=cell_summaries,
            factor_definitions=recipe.factor_definitions,
            source_snapshots=recipe.source_snapshots,
            validity_policy_id=recipe.validity_policy_id,
            project_id=recipe.project_id,
        )

    def _dataset_fully_long_rows(
        self,
        dataset: StatisticsDataset,
        recipe: StatisticsDatasetRecipe,
    ) -> list[dict[str, Any]]:
        """Load the legacy metric/value view used for interchange exports.

        v3 stores this view beside ``analysis_cell.parquet`` so that export
        never recalculates metrics from raw gaze/events.  If a hand-created
        or early migration manifest is missing the file, rebuilding it from
        immutable cell summaries is the safe compatibility fallback.
        """

        path = Path(dataset.analysis_long_path) if dataset.analysis_long_path else None
        if path is not None and path.exists():
            return pq.read_table(path).to_pylist()
        cell_path = Path(dataset.cell_summaries_path)
        if not cell_path.exists():
            return []
        cell_summaries = self._apply_validity_policy(
            pq.read_table(cell_path).to_pylist(),
            recipe,
        )
        return self.compiler.build_analysis_long_rows(
            dataset_id=dataset.dataset_id,
            recipe_id=dataset.recipe_id,
            recipe_revision_id=dataset.recipe_revision_id,
            analysis_schema_hash=dataset.analysis_schema_hash,
            feature_ids=recipe.feature_ids,
            cell_summaries=cell_summaries,
            factor_definitions=recipe.factor_definitions,
            source_snapshots=recipe.source_snapshots,
            validity_policy_id=recipe.validity_policy_id,
            project_id=recipe.project_id,
        )

    @classmethod
    def _user_facing_analysis_dataset(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
        aoi_display_names: Mapping[str, str] | None = None,
        transition_rows: list[dict[str, Any]] | None = None,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """Build the clean user-facing semi-long analysis table.

        Column ordering:
          1. recording (display name preferred, fallback to recording_id)
          2. Factors... (each factor gets its own column named by factor display name;
             level value is pure level display name)
          3. AOI (AOI display label, or empty string if unmapped / not applicable)
          4. Dependent-variable metrics... (each metric gets its own column;
             observed numerical value or empty string for missing; 0 preserved as 0)

        Only actually existing analysis cells are returned. No internal/audit columns.
        """
        aoi_display_names = dict(aoi_display_names or {})
        factor_definitions = tuple(getattr(recipe, "factor_definitions", ()) or ())

        snapshot_names = {
            str(s.recording_id): str(
                getattr(s, "recording_name", "")
                or getattr(s, "participant_id", "")
                or s.recording_id
            ).strip()
            for s in getattr(recipe, "source_snapshots", ()) or ()
        }

        used_factor_names: set[str] = set()
        factor_specs: list[tuple[str, Any]] = []
        for factor in factor_definitions:
            raw_name = str(getattr(factor, "display_name", "") or getattr(factor, "factor_id", "") or "Factor").strip()
            header = raw_name
            suf = 2
            while header in used_factor_names:
                header = f"{raw_name}_{suf}"
                suf += 1
            used_factor_names.add(header)
            factor_specs.append((header, factor))

        metrics = DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        metric_descriptors = {descriptor.metric_id: descriptor for descriptor in metrics}
        metric_ids = [descriptor.metric_id for descriptor in metrics]

        include_transition_dimensions = transition_rows is not None
        fields = (
            ["recording"]
            + [spec[0] for spec in factor_specs]
            + ["AOI"]
            + (["from_aoi", "to_aoi"] if include_transition_dimensions else [])
            + metric_ids
        )

        has_aoi_dim = cls._recipe_has_aoi_dimension(recipe) or any(
            str(source.get("aoi_id") or "").strip().casefold() not in {"", "unmapped", "n/a", "na", "none"}
            for source in rows
        )
        filtered_sources = [
            source for source in rows
            if not has_aoi_dim or not cls._is_unmapped_aoi(source) or cls._is_structural_missing_cell(source)
        ]

        output_rows: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for source in filtered_sources:
            rec_id = str(source.get("recording_id") or "").strip()
            rec = (
                source.get("recording_name")
                or snapshot_names.get(rec_id)
                or rec_id
                or source.get("participant_id")
                or ""
            )
            row: dict[str, Any] = {"recording": str(rec).strip()}

            for header, factor in factor_specs:
                raw_val = source.get(f"factor_{factor.factor_id}")
                if raw_val in (None, ""):
                    raw_val = source.get(header)
                if raw_val in (None, ""):
                    raw_val = source.get(factor.factor_id)
                level_val = DatasetCompiler._factor_level_value(factor, raw_val)
                row[header] = level_val if level_val is not None else ""

            raw_aoi = source.get("aoi_id")
            if not has_aoi_dim:
                row["AOI"] = ""
            elif raw_aoi in (None, ""):
                row["AOI"] = ""
            elif str(raw_aoi).strip().casefold() in {"unmapped", "n/a", "na", "none"}:
                row["AOI"] = ""
            elif str(raw_aoi).strip().casefold() == "outside_aoi":
                row["AOI"] = "Outside_AOI"
            else:
                row["AOI"] = aoi_display_names.get(str(raw_aoi), str(raw_aoi))
            if include_transition_dimensions:
                row["from_aoi"] = ""
                row["to_aoi"] = ""

            for metric_id in metric_ids:
                status = str(source.get(f"{metric_id}_status") or "").strip().upper()
                val = source.get(metric_id)
                if status and status != "OBSERVED":
                    row[metric_id] = ""
                    continue
                if val is None or val == "":
                    row[metric_id] = ""
                    continue
                if isinstance(val, str) and val.strip().lower() in {"nan", "null", "none", "n/a", "na", "inf", "-inf"}:
                    row[metric_id] = ""
                    continue
                try:
                    f_val = float(val)
                    if math.isnan(f_val) or math.isinf(f_val):
                        row[metric_id] = ""
                        continue
                    desc = metric_descriptors.get(metric_id)
                    is_count = (desc.value_type == "count") if desc else metric_id.endswith("_count")
                    if is_count:
                        row[metric_id] = str(int(round(f_val)))
                    else:
                        row[metric_id] = f"{f_val:.5f}"
                except (ValueError, TypeError):
                    row[metric_id] = ""

            cell_key = tuple([row["recording"]] + [row[spec[0]] for spec in factor_specs] + [row["AOI"]])
            if cell_key in seen_keys:
                continue
            seen_keys.add(cell_key)
            output_rows.append(row)

        if transition_rows is not None:
            transition_metric_ids = {
                "aoi_transition_count",
                "aoi_transition_probability",
            }
            # The immutable fully-long artifact is the authority for directed
            # edges. It can repeat a condition-wide edge once per AOI cell, so
            # merge by recording, saved condition, factor tuple and ordered
            # edge endpoints. Keeping the ordered pair preserves A→B and B→A.
            edge_rows_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
            factor_ids = [str(factor.factor_id) for _header, factor in factor_specs]
            for source in transition_rows:
                metric_id = str(source.get("metric_id") or "")
                from_id = source.get("from_aoi")
                to_id = source.get("to_aoi")
                if (
                    metric_id not in transition_metric_ids
                    or metric_id not in metric_descriptors
                    or from_id in (None, "")
                    or to_id in (None, "")
                ):
                    continue
                factor_values = tuple(source.get(f"factor_{factor_id}") for factor_id in factor_ids)
                edge_key = (
                    str(source.get("recording_id") or source.get("participant_id") or ""),
                    source.get("session_id"),
                    source.get("condition_id"),
                    source.get("epoch_label_id"),
                    source.get("condition_key"),
                    factor_values,
                    str(from_id),
                    str(to_id),
                )
                edge_row = edge_rows_by_key.get(edge_key)
                if edge_row is None:
                    rec_id = str(source.get("recording_id") or "").strip()
                    recording = (
                        source.get("recording_name")
                        or snapshot_names.get(rec_id)
                        or rec_id
                        or source.get("participant_id")
                        or ""
                    )
                    edge_row = {field: "" for field in fields}
                    edge_row["recording"] = str(recording).strip()
                    for (header, factor), raw_value in zip(factor_specs, factor_values):
                        if raw_value in (None, ""):
                            raw_value = source.get(header) or source.get(factor.factor_id)
                        level_value = DatasetCompiler._factor_level_value(factor, raw_value)
                        edge_row[header] = level_value if level_value is not None else ""
                    edge_row["from_aoi"] = aoi_display_names.get(str(from_id), str(from_id))
                    edge_row["to_aoi"] = aoi_display_names.get(str(to_id), str(to_id))
                    edge_rows_by_key[edge_key] = edge_row

                status = str(source.get("value_status") or "MISSING").strip().upper()
                value = source.get("value")
                formatted = ""
                if status == "OBSERVED" and value not in (None, ""):
                    try:
                        numeric_value = float(value)
                        if math.isfinite(numeric_value):
                            descriptor = metric_descriptors.get(metric_id)
                            is_count = descriptor.value_type == "count" if descriptor else metric_id.endswith("_count")
                            formatted = str(int(round(numeric_value))) if is_count else f"{numeric_value:.5f}"
                    except (ValueError, TypeError):
                        pass
                edge_rows_by_key[edge_key][metric_id] = formatted

            output_rows.extend(edge_rows_by_key.values())

        return fields, output_rows

    @classmethod
    def _public_cell_rows(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
        aoi_display_names: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Project internal v3 cells into a readable one-row-per-cell table."""

        aoi_display_names = dict(aoi_display_names or {})
        used: set[str] = set()
        factor_specs = [
            (DatasetCompiler.factor_column_name(factor, used), factor)
            for factor in recipe.factor_definitions
        ]
        measure_ids = [
            descriptor.metric_id
            for descriptor in DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        ]
        quality_fields = [
            "valid_sample_count", "valid_gaze_duration_ms", "valid_viewing_time_ms",
            "epoch_duration_ms", "valid_gaze_ratio", "n_frames", "n_valid_samples",
            "n_events", "n_fixations", "n_saccades", "n_blinks",
        ]
        output: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for source in rows:
            row: dict[str, Any] = {"participant_id": source.get("participant_id")}
            if cls._recipe_includes_session(recipe) and "session_id" in source:
                row["session_id"] = source.get("session_id")
            if cls._recipe_includes_recording(recipe) and "recording_id" in source:
                row["recording_id"] = source.get("recording_id")
            for column, factor in factor_specs:
                # Canonical v3 stores the readable factor projection (for
                # example ``Condition=A1``) rather than requiring consumers
                # to know the opaque ``factor_<id>`` source key.  Hand-built
                #/early rows may still carry that raw key, so prefer it when
                # present and fall back to the canonical public column.
                raw_value = source.get(f"factor_{factor.factor_id}")
                if raw_value in (None, "") and column in source:
                    raw_value = source.get(column)
                row[column] = DatasetCompiler._factor_level_value(factor, raw_value)
            if any(
                str(item).split(":", 1)[0].strip().casefold() in {"epoch", "epoch_label"}
                for item in recipe.dimensions
            ):
                row["Epoch"] = source.get("epoch_label_id")
            aoi_id = source.get("aoi_id")
            row["AOI"] = (
                "UNMAPPED"
                if str(aoi_id or "").strip().upper() == "UNMAPPED"
                else aoi_display_names.get(str(aoi_id), str(aoi_id))
                if aoi_id not in (None, "")
                else None
            )
            for metric_id in measure_ids:
                row[metric_id] = source.get(metric_id)
                row[f"{metric_id}_status"] = source.get(f"{metric_id}_status")
                row[f"{metric_id}_missing_reason"] = source.get(f"{metric_id}_missing_reason")
            for field in quality_fields:
                if field in source:
                    row[field] = source.get(field)
            row["cell_status"] = source.get("cell_status")
            row["cell_status_reason"] = source.get("cell_status_reason")
            row["aoi_assignment_status"] = source.get("aoi_assignment_status")
            row["aoi_missing_reason"] = source.get("aoi_missing_reason")
            # Detect a collision before serialisation (e.g., two factors both
            # normalising to the same public column name).
            key = tuple(row.get(field) for field in row if field not in measure_ids)
            if key in seen_keys:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "Canonical analysis cell projection contains duplicate subject/condition cells.",
                    {"code": "DUPLICATE_SUBJECT_CONDITION_CELL"},
                )
            seen_keys.add(key)
            output.append(row)
        return output

    @classmethod
    def _public_cell_field_order(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> list[str]:
        used: set[str] = set()
        factor_fields = [
            DatasetCompiler.factor_column_name(factor, used)
            for factor in recipe.factor_definitions
        ]
        measures = [
            descriptor.metric_id
            for descriptor in DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        ]
        status_fields = [f"{metric}_status" for metric in measures]
        reason_fields = [f"{metric}_missing_reason" for metric in measures]
        quality = [
            "valid_sample_count", "valid_gaze_duration_ms", "valid_viewing_time_ms",
            "epoch_duration_ms", "valid_gaze_ratio", "n_frames", "n_valid_samples",
            "n_events", "n_fixations", "n_saccades", "n_blinks",
            "cell_status", "cell_status_reason", "aoi_assignment_status",
            "aoi_missing_reason",
        ]
        identity = ["participant_id"]
        if cls._recipe_includes_session(recipe):
            identity.append("session_id")
        if cls._recipe_includes_recording(recipe):
            identity.append("recording_id")
        if any(
            str(item).split(":", 1)[0].strip().casefold() in {"epoch", "epoch_label"}
            for item in recipe.dimensions
        ):
            identity.append("Epoch")
        identity.extend(factor_fields)
        identity.append("AOI")
        ordered = identity + measures + status_fields + reason_fields + quality
        available = set().union(*(row.keys() for row in rows)) if rows else set()
        return [field for field in dict.fromkeys(ordered) if not rows or field in available]

    def _load_aoi_display_names(self, project_id: str) -> dict[str, str]:
        """Read AOI labels without creating/mutating the project library."""

        path = self.store.filesystem_store.project_path(project_id) / "derived" / "aoi_library" / "library.json"
        if path.is_symlink():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                "AOI library cannot be read: symbolic-link paths are not supported.",
            )
        library = read_aoi_library_file(path)
        output: dict[str, str] = {}
        for item in library.aois:
            identifier = item.aoi_id.strip()
            label = str(item.name or item.semantic_label or "").strip()
            if identifier and label:
                output[identifier] = label
        return output

    def _load_aoi_styles(
        self, project_id: str
    ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        """Freeze library labels, colors, and order into a dataset sidecar."""
        relative_path = "derived/aoi_library/library.json"
        path = self.store.filesystem_store.project_path(project_id) / relative_path
        if path.is_symlink():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                "AOI library cannot be read: symbolic-link paths are not supported.",
            )
        try:
            payload_bytes = path.read_bytes()
        except FileNotFoundError:
            return {}, {"source": "project_aoi_library", "path": relative_path, "available": False}
        except OSError as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"AOI library cannot be read: {exc}",
            ) from exc
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError, TypeError) as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"AOI library cannot be read: {exc}",
            ) from exc
        library = decode_aoi_library_payload(payload)
        styles: dict[str, dict[str, Any]] = {}
        for order, item in enumerate(library.aois):
            identifier = item.aoi_id.strip()
            if not identifier:
                continue
            styles[identifier] = {
                "label": str(item.name or item.semantic_label or identifier),
                "color": item.color_hex,
                "order": order,
            }
        return styles, {
            "source": "project_aoi_library",
            "path": relative_path,
            "available": True,
            "sha256": hashlib.sha256(payload_bytes).hexdigest(),
            "schema_version": str(library.schema_version) if library.schema_version > 1 else "",
        }

    def _load_project_name(self, project_id: str) -> str:
        """Read project human-readable display name from project manifest."""
        try:
            manifest_path = self.store.filesystem_store.project_path(project_id) / "project.json"
            if manifest_path.is_file():
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                name = str(payload.get("name") or payload.get("project_name") or "").strip()
                if name:
                    return name
        except (OSError, TypeError, ValueError):
            pass
        return str(project_id).strip()

    @staticmethod
    def _sanitize_export_stem(name: str) -> str:
        """Sanitize project name for Windows filesystem while preserving Unicode/Chinese characters."""
        cleaned = re.sub(r'[\s_]*[<>:"/\\|?*\x00-\x1f\x7f]+[\s_]*', "_", str(name or "").strip())
        cleaned = re.sub(r"\s+", " ", cleaned).strip(". _")
        return cleaned or "analysis"

    @staticmethod
    def _spss_import_script(*, primary_file: str, fields: list[str]) -> str:
        safe_fields = [
            re.sub(r"[^A-Za-z0-9_]", "_", str(field)).strip("_") or "VAR"
            for field in fields
        ]
        variable_list = " ".join(safe_fields)
        labels = "\n".join(
            f"VARIABLE LABELS {safe} '{str(field).replace(chr(39), chr(39) + chr(39))}'."
            for safe, field in zip(safe_fields, fields)
        )
        return (
            "* HMET Page9 fallback import syntax; no native SAV was written.\n"
            "* The CSV bundle remains the source of truth.\n"
            "GET DATA /TYPE=TXT\n"
            f"  /FILE='{primary_file}'\n"
            "  /DELCASE=LINE /DELIMITERS=',' /QUALIFIER='\"'\n"
            "  /ARRANGEMENT=DELIMITED\n"
            f"  /FIRSTCASE=2 /VARIABLES={variable_list}.\n"
            "CACHE.\n"
            "EXECUTE.\n"
            f"{labels}\n"
        )

    @staticmethod
    def _cell_field_order(
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> list[str]:
        """Keep canonical Long columns deterministic and analysis-friendly."""

        preferred = [
            "dataset_id", "recipe_id", "recipe_revision_id", "analysis_schema_hash",
            "project_id", "participant_id",
        ]
        if StatisticsService._recipe_includes_session(recipe):
            preferred.append("session_id")
        if StatisticsService._recipe_includes_recording(recipe):
            preferred.append("recording_id")
            preferred.append("recording_name")
        factor_columns: list[str] = []
        used: set[str] = set()
        for factor in recipe.factor_definitions:
            column = DatasetCompiler.factor_column_name(factor, used)
            factor_columns.append(column)
        condition = [
            "epoch_label_id", "aoi_id", "cell_id", "condition_key", "factor_id",
            "factor_level_id", "factor_level_name",
        ]
        quality = [
            "cell_status", "cell_status_reason", "valid_sample_count",
            "valid_gaze_duration_ms", "valid_viewing_time_ms", "epoch_duration_ms",
            "valid_gaze_ratio", "n_frames",
            "n_valid_samples", "n_events", "n_fixations", "n_saccades",
            "n_blinks", "excluded_count", "excluded_reason", "validity_policy_id",
        ]
        metric_ids = [
            descriptor.metric_id
            for descriptor in StatisticsService._metric_registry_for_recipe(recipe)
        ]
        metric_status = [f"{metric_id}_status" for metric_id in metric_ids]
        metric_reasons = [f"{metric_id}_missing_reason" for metric_id in metric_ids]
        available = set().union(*(row.keys() for row in rows)) if rows else set()
        # Hand-built/legacy v3 rows may omit FactorDefinition metadata.  Keep
        # their already-safe public ``factor_*`` projections instead of
        # silently dropping condition columns from an export.
        stable_factor_fields = {"factor_id", "factor_level_id", "factor_level_name"}
        dynamic_factor_columns = sorted(
            key
            for key in available
            if str(key).startswith("factor_") and str(key) not in stable_factor_fields
            and key not in factor_columns
        )
        factor_columns.extend(dynamic_factor_columns)
        # Dynamic factor projections can occur when a legacy recipe omits its
        # definitions.  Keep them after known columns without exposing raw
        # ``factor_<id>`` fields as the public analysis columns.
        known = set(preferred + factor_columns + condition + quality + metric_ids + metric_status + metric_reasons)
        dynamic = sorted(
            key for key in available
            if key not in known and not str(key).startswith("factor_")
        )
        ordered = preferred + factor_columns + condition + quality + metric_ids + metric_status + metric_reasons + dynamic
        if not rows:
            return list(dict.fromkeys(ordered))
        return [key for key in dict.fromkeys(ordered) if key in available]

    @staticmethod
    def _metric_registry_for_recipe(recipe: StatisticsDatasetRecipe):
        # This small indirection keeps the static field-order helper free of
        # a service instance while preserving the single registry source.
        return DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)

    @staticmethod
    def _validate_cell_schema(
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> None:
        """Validate the v3 cell table before writing an external bundle."""

        if not rows:
            return
        available = set().union(*(row.keys() for row in rows))
        required = {"dataset_id", "project_id", "participant_id", "aoi_id", "cell_status"}
        required.update(
            descriptor.metric_id
            for descriptor in DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        )
        missing = sorted(required - available)
        if missing:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Canonical analysis cell schema is missing required columns: " + ", ".join(missing),
            )
        allowed_statuses = {
            "observed", "zero_observed", "missing", "missing_invalid_gaze",
            "mapping_missing", "no_section", "excluded", "not_applicable", "partial",
            "partial_excluded", "empty",
        }
        invalid = sorted({
            str(row.get("cell_status") or "")
            for row in rows
            if str(row.get("cell_status") or "") not in allowed_statuses
        })
        if invalid:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Canonical analysis cell schema contains unsupported cell_status: " + ", ".join(invalid),
            )
        for row in rows:
            for field, value in row.items():
                if field.endswith("_status") or field.endswith("_missing_reason") or field in {"cell_status", "cell_status_reason"}:
                    continue
                if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(float(value)):
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_EXPORT_FAILED,
                        f"Canonical analysis cell schema contains a non-finite value in '{field}'.",
                    )

    @staticmethod
    def _artifact_rows(path_value: str | None, *, fallback: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not path_value:
            return fallback
        path = Path(path_value)
        if not path.exists():
            return fallback
        return pq.read_table(path).to_pylist()

    @staticmethod
    def _long_field_order(rows: list[dict[str, Any]]) -> list[str]:
        preferred = [
            "dataset_id", "recipe_id", "recipe_revision_id", "analysis_schema_hash",
            "project_id", "participant_id", "session_id", "recording_id", "recording_name", "event_run_id",
            "mapping_effective_snapshot_hash", "epoch_revision_id", "video_sha256",
            "epoch_label_id", "aoi_id", "cell_id", "condition_key",
            "from_aoi", "to_aoi",
            "factor_id", "factor_level_id", "factor_level_name",
            "metric_id", "metric_version", "calculation_version", "value", "unit", "value_type",
            "value_status", "missing_reason", "denominator_value", "denominator_unit",
            "validity_policy_id", "excluded_reason", "excluded_count", "n_frames", "n_valid_samples",
            "valid_sample_count", "coverage_ratio", "valid_gaze_duration_ms", "valid_viewing_time_ms",
            "epoch_duration_ms", "n_events", "n_fixations", "n_saccades", "n_blinks",
        ]
        dynamic = sorted({key for row in rows for key in row if key.startswith("factor_")})
        if not rows:
            return preferred
        return [key for key in preferred + dynamic if any(key in row for row in rows)]

    @staticmethod
    def _validate_long_schema(rows: list[dict[str, Any]]) -> None:
        """Reject malformed compiler output before creating an export bundle."""

        if not rows:
            return
        required = {
            "dataset_id",
            "project_id",
            "participant_id",
            "recording_id",
            "metric_id",
            "metric_version",
            "value",
            "unit",
            "value_type",
            "value_status",
            "missing_reason",
        }
        available = set().union(*(row.keys() for row in rows))
        missing = sorted(required - available)
        if missing:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Analysis Long schema is missing required columns: " + ", ".join(missing),
            )
        allowed_statuses = {"OBSERVED", "MISSING", "UNAVAILABLE", "EXCLUDED", "NOT_APPLICABLE"}
        invalid_statuses = sorted(
            {
                str(row.get("value_status") or "")
                for row in rows
                if str(row.get("value_status") or "") not in allowed_statuses
            }
        )
        if invalid_statuses:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Analysis Long schema contains unsupported value_status: "
                + ", ".join(invalid_statuses),
            )
        for row in rows:
            metric_id = str(row.get("metric_id") or "").strip()
            if not metric_id:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "Analysis Long schema requires a non-empty metric_id.",
                )
            value = row.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(float(value)):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    f"Analysis Long schema contains a non-finite value for metric '{metric_id}'.",
                )

    @staticmethod
    def _validate_wide_variable_names(fields: list[str]) -> None:
        """Validate metric columns against a conservative SPSS-safe subset."""

        identity_fields = {
            "participant_id",
            "session_id",
            "recording_id",
            "epoch_label_id",
            "aoi_id",
            "cell_id",
        }
        metric_fields = [field for field in fields if field not in identity_fields and not field.startswith("factor_")]
        invalid = [
            field
            for field in metric_fields
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", str(field))
        ]
        if invalid:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Wide export contains SPSS-unsafe variable names: " + ", ".join(invalid),
            )
        if len(metric_fields) != len(set(metric_fields)):
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Wide export contains duplicate variable names.",
            )

    @staticmethod
    def _union_field_order(
        rows: list[dict[str, Any]],
        preferred: tuple[str, ...] = (),
    ) -> list[str]:
        if not rows and preferred:
            return list(dict.fromkeys(preferred))
        available = list(dict.fromkeys(key for row in rows for key in row))
        return [key for key in preferred if key in available] + [
            key for key in available if key not in preferred
        ]

    @classmethod
    def _wide_rows(cls, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        if not rows:
            return [], ["participant_id", "recording_id"]
        factor_fields = sorted({key for row in rows for key in row if key.startswith("factor_")})
        identity_fields = [
            key for key in ("participant_id", "session_id", "recording_id", "epoch_label_id", "aoi_id", "cell_id")
            if any(key in row for row in rows)
        ] + factor_fields
        output: dict[tuple[Any, ...], dict[str, Any]] = {}
        metric_columns: list[str] = []
        for row in rows:
            identity = tuple(row.get(key) for key in identity_fields)
            metric_id = str(row.get("metric_id") or "").strip()
            if not metric_id:
                continue
            if metric_id not in metric_columns:
                metric_columns.append(metric_id)
            target = output.setdefault(identity, {key: row.get(key) for key in identity_fields})
            if metric_id in target:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    f"Wide export has duplicate identity/metric key: {metric_id}",
                )
            target[metric_id] = row.get("value") if row.get("value_status") == "OBSERVED" else None
        fields = identity_fields + metric_columns
        return list(output.values()), fields

    @classmethod
    @staticmethod
    def allocate_variable_codes(requests) -> dict[str, str]:
        """Allocate stable, SPSS-safe wide-table variable codes.

        Delegates to :func:`statistics_projection.allocate_variable_codes`;
        both copies were byte-identical (including the name sanitizer), so the
        projection module owns the single implementation.  ``requests`` is an
        ordered sequence of ``(key, desired_name)`` pairs.
        """

        return _allocate_variable_codes(requests)

    @classmethod
    def _wide_cell_rows(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
        aoi_display_names: Mapping[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str], list[dict[str, str]]]:
        """Pivot canonical cell rows into one row per recording.

        The transformation lives in
        :mod:`headgaze_v01.application.statistics_projection` so the preview and
        the CSV export describe exactly the same table: the column set comes
        from the request (selected metrics, pinned design, explicit AOI scope)
        instead of whichever observations happened to be present.  This adapter
        keeps the historical ``(rows, fields, column_map)`` return contract for
        the export writer.
        """

        descriptors = DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        projection = build_recording_wide_projection(
            rows,
            factor_definitions=tuple(getattr(recipe, "factor_definitions", ()) or ()),
            metric_ids=tuple(descriptor.metric_id for descriptor in descriptors),
            metric_units={descriptor.metric_id: descriptor.unit for descriptor in descriptors},
            include_recording=cls._recipe_includes_recording(recipe),
            include_session=cls._recipe_includes_session(recipe),
            include_aoi=cls._recipe_has_aoi_scope(recipe),
            selected_aoi_ids=tuple(getattr(recipe, "selected_aoi_ids", ()) or ()),
            aoi_display_names=aoi_display_names,
            recipe_sha256=str(getattr(recipe, "recipe_sha256", "") or ""),
        )
        names = {str(key): str(value) for key, value in dict(aoi_display_names or {}).items()}
        column_map = [
            {
                "variable_code": column.code,
                "source_name": column.label or column.code,
                "metric_id": column.metric_id,
                "unit": column.unit,
                "aoi_id": column.aoi_id,
                "aoi_name": names.get(column.aoi_id, column.aoi_id) if column.aoi_id else "",
                "condition_id": column.condition_id,
                "epoch_identity": column.condition_id,
                "factor_tokens": "__".join(
                    f"{factor_id}_{level_id}" for factor_id, level_id in column.factor_levels
                ),
            }
            for column in projection.columns
            if column.kind == "metric"
        ]
        return [dict(row) for row in projection.rows], projection.fieldnames(), column_map

    @staticmethod
    def _write_csv(
        path: Path,
        rows: list[dict[str, Any]],
        fieldnames: list[str],
        *,
        missing_token: str = "",
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
            if fieldnames:
                writer.writeheader()
                writer.writerows(
                    {
                        key: missing_token if row.get(key) is None else row.get(key)
                        for key in fieldnames
                    }
                    for row in rows
                )

    

    def compute_results(
        self,
        request: StatisticsComputationSpec,
        cancellation: Any = None,
    ) -> StatisticsResultBundle:
        """Compute a result bundle from an existing dataset only.

        The first backend slice intentionally keeps the result contract small:
        it reads the inference-safe cell summary table, reports denominator
        metadata, and emits a figure specification. More specialised test
        adapters can consume the same rows without rematerializing sources.
        """

        if request.metric_id not in METRIC_SOURCE_FIELDS:
            raise HeadGazeError(
                ErrorCode.STATISTICS_METRIC_UNAVAILABLE,
                f"Metric is not available in the R1 cell-summary schema: {request.metric_id}",
            )
        dataset, project_id = self._find_dataset(request.dataset_id)
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics computation was cancelled.")
        if request.analysis_unit not in {"CELL_SUMMARY", "EVENT", "FRAME"}:
            raise HeadGazeError(ErrorCode.STATISTICS_RECIPE_INVALID, f"Unsupported analysis unit: {request.analysis_unit}")
        method = str((request.statistical_test or {}).get("method", "")).upper()
        if request.analysis_unit == "FRAME" and method in {"INDEPENDENT_T", "INDEPENDENT_TTEST", "WELCH_T", "T_TEST"} and request.group_by_factor_ids:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "Independent group inference cannot use raw frame rows; materialize CELL_SUMMARY or EVENT units first.",
            )
        rows = pq.read_table(dataset.cell_summaries_path).to_pylist()
        descriptive = self._descriptive_rows(rows, request.metric_id, request.group_by_factor_ids)
        inference = self._inference_rows(request, descriptive)
        figure = self._figure_spec(request, descriptive)
        result_id = f"STATRES_{new_ulid()}"
        target = self.store.root(project_id) / "result_bundles" / result_id
        bundle = StatisticsResultBundle(
            result_bundle_id=result_id,
            dataset_id=dataset.dataset_id,
            computation_sha256=request.computation_sha256,
            result_path=str(target / "result.json"),
            descriptive_path=str(target / "descriptive.parquet"),
            inference_path=str(target / "inference.parquet"),
            figure_specs_path=str(target / "figure_specs.json"),
            status="READY" if descriptive else "INSUFFICIENT_DATA",
            descriptive_rows=tuple(descriptive),
            inference_rows=tuple(inference),
            figure_specs=(figure,),
        )
        staging = self.store.begin_result_bundle(project_id, result_id)
        try:
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics computation was cancelled.")
            self._write_table(staging / "descriptive.parquet", descriptive)
            self._write_table(staging / "inference.parquet", inference)
            (staging / "figure_specs.json").write_text(json.dumps([figure], indent=2), encoding="utf-8")
            return self.store.commit_result_bundle(project_id, staging, bundle)
        except Exception:
            self.store.abort_dataset(staging)
            raise

    def compute_group_results(self, request, cancellation: Any = None) -> StatisticsResultBundle:
        """Compute one group result from compatible immutable datasets."""
        dataset_ids = tuple(getattr(request, "dataset_ids", ()))
        if not dataset_ids:
            raise HeadGazeError(ErrorCode.STATISTICS_RECIPE_INVALID, "Group computation requires dataset IDs")
        datasets: list[tuple[StatisticsDataset, str]] = [self._find_dataset(dataset_id) for dataset_id in dataset_ids]
        schema_hashes = {dataset.analysis_schema_hash for dataset, _project_id in datasets}
        if len(schema_hashes) != 1:
            raise HeadGazeError(ErrorCode.STATISTICS_SCHEMA_INCOMPATIBLE, "Selected group datasets have incompatible analysis schemas.")
        if request.metric_id not in METRIC_SOURCE_FIELDS:
            raise HeadGazeError(
                ErrorCode.STATISTICS_METRIC_UNAVAILABLE,
                f"Metric is not available in the R1 cell-summary schema: {request.metric_id}",
            )
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Group statistics computation was cancelled.")
        rows: list[dict[str, Any]] = []
        project_id = datasets[0][1]
        for dataset, _dataset_project_id in datasets:
            rows.extend(pq.read_table(dataset.cell_summaries_path).to_pylist())
        spec = StatisticsComputationSpec(
            computation_id=request.computation_id,
            dataset_id=dataset_ids[0],
            metric_id=request.metric_id,
            group_by_factor_ids=request.group_by_factor_ids,
            analysis_unit=request.analysis_unit,
            statistical_test=request.statistical_test,
            multiplicity_family_id=request.multiplicity_family_id,
            correction_method=request.correction_method,
            figure_request=request.figure_request,
        )
        descriptive = self._descriptive_rows(rows, spec.metric_id, spec.group_by_factor_ids)
        inference = self._inference_rows(spec, descriptive)
        figure = self._figure_spec(spec, descriptive)
        figure["dataset_ids"] = list(dataset_ids)
        result_id = f"STATRES_{new_ulid()}"
        target = self.store.root(project_id) / "result_bundles" / result_id
        bundle = StatisticsResultBundle(
            result_bundle_id=result_id,
            dataset_id=dataset_ids[0],
            dataset_ids=dataset_ids,
            computation_sha256=request.computation_sha256,
            result_path=str(target / "result.json"),
            descriptive_path=str(target / "descriptive.parquet"),
            inference_path=str(target / "inference.parquet"),
            figure_specs_path=str(target / "figure_specs.json"),
            status="READY" if descriptive else "INSUFFICIENT_DATA",
            descriptive_rows=tuple(descriptive),
            inference_rows=tuple(inference),
            figure_specs=(figure,),
        )
        staging = self.store.begin_result_bundle(project_id, result_id)
        try:
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Group statistics computation was cancelled.")
            self._write_table(staging / "descriptive.parquet", descriptive)
            self._write_table(staging / "inference.parquet", inference)
            (staging / "figure_specs.json").write_text(json.dumps([figure], indent=2), encoding="utf-8")
            return self.store.commit_result_bundle(project_id, staging, bundle)
        except Exception:
            self.store.abort_dataset(staging)
            raise

    def export_result_bundle(
        self,
        project_id: str,
        dataset_id: str,
        result_bundle_id: str,
        output_directory: str = "",
        cancellation: Any = None,
    ) -> dict[str, str]:
        """Copy one immutable dataset/result pair into an explicit export ID."""

        try:
            valid_project_id = validate_id(str(project_id), IdKind.PROJECT)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error
        statistics_root = (
            self.store.filesystem_store.workspace_root
            / "projects"
            / valid_project_id
            / "derived"
            / "statistics"
        )
        export_id = f"STATEXPORT_{new_ulid()}"
        target_root = (
            Path(output_directory).expanduser().resolve()
            if output_directory
            else statistics_root / "exports"
        )
        target = target_root / export_id
        staging = target_root / f".{export_id}.staging"
        ensure_path_budget(
            (target_root, target, staging),
            operation="export Statistics result bundle",
        )

        dataset = self.store.load_dataset(project_id, dataset_id)
        bundle = self.store.load_result_bundle(project_id, result_bundle_id)
        result_path = Path(bundle.result_path)
        if bundle.dataset_id != dataset_id:
            raise HeadGazeError(ErrorCode.STATISTICS_EXPORT_FAILED, "Result bundle does not belong to the selected dataset")
        recipe_path = (
            statistics_root
            / "recipes"
            / dataset.recipe_id
            / f"{dataset.recipe_revision_id}.json"
        )
        export_sources = (
            (result_path, f"result_bundle_{result_bundle_id}.json"),
            (Path(dataset.manifest_path), f"dataset_manifest_{dataset_id}.json"),
            (Path(dataset.source_snapshot_path), f"source_snapshot_{dataset_id}.json"),
            (Path(dataset.observations_path), f"observations_{dataset_id}.parquet"),
            (Path(dataset.cell_summaries_path), f"cell_summaries_{dataset_id}.parquet"),
            (Path(dataset.quality_report_path), f"quality_report_{dataset_id}.parquet"),
        )
        export_names = tuple(name for _source, name in export_sources) + (
            f"recipe_{dataset.recipe_id}_{dataset.recipe_revision_id}.json",
            "manifest.json",
            "audit_report.md",
        )
        planned_paths = [target_root, target, staging]
        for name in export_names:
            planned_paths.extend((staging / name, target / name))
        ensure_path_budget(planned_paths, operation="export Statistics result bundle")
        target_root.mkdir(parents=True, exist_ok=True)
        staging.mkdir(parents=True, exist_ok=False)
        try:
            for source, name in export_sources:
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                if source.exists():
                    shutil.copy2(source, staging / name)
            if recipe_path.exists():
                shutil.copy2(recipe_path, staging / f"recipe_{dataset.recipe_id}_{dataset.recipe_revision_id}.json")
            manifest = {
                "export_id": export_id,
                "project_id": project_id,
                "dataset_id": dataset_id,
                "dataset_ids": list(bundle.dataset_ids or (dataset_id,)),
                "result_bundle_id": result_bundle_id,
                "recipe_id": dataset.recipe_id,
                "recipe_revision_id": dataset.recipe_revision_id,
                "analysis_schema_hash": dataset.analysis_schema_hash,
                "created_at_utc": utc_now_iso(),
            }
            (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            (staging / "audit_report.md").write_text(
                "# Statistics export audit\n\n"
                f"- Dataset: `{dataset_id}`\n"
                f"- Dataset IDs: `{', '.join(bundle.dataset_ids or (dataset_id,))}`\n"
                f"- Result bundle: `{result_bundle_id}`\n"
                f"- Analysis schema: `{dataset.analysis_schema_hash}`\n",
                encoding="utf-8",
            )
            os.replace(staging, target)
            return {"export_id": export_id, "output_directory": str(target), "manifest_path": str(target / "manifest.json")}
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def _find_dataset(self, dataset_id: str) -> tuple[StatisticsDataset, str]:
        matches: list[tuple[StatisticsDataset, str]] = []
        for project_dir in self.store.filesystem_store.projects_dir().iterdir():
            try:
                matches.append((self.store.load_dataset(project_dir.name, dataset_id), project_dir.name))
            except HeadGazeError:
                continue
        if len(matches) != 1:
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, f"Statistics dataset not found: {dataset_id}")
        return matches[0]

    @staticmethod
    def _descriptive_rows(
        rows: list[dict[str, Any]],
        metric_id: str,
        group_by_factor_ids: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        if not rows:
            return []
        value_key = METRIC_SOURCE_FIELDS.get(metric_id, metric_id)
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            group_id = "ALL"
            if group_by_factor_ids:
                group_id = "|".join(
                    f"{factor_id}={row.get(f'factor_{factor_id}', 'UNMAPPED')}"
                    for factor_id in group_by_factor_ids
                )
            grouped[group_id].append(row)
        output: list[dict[str, Any]] = []
        for group_id, group_rows in grouped.items():
            values = [
                float(value)
                for row in group_rows
                for value in (row.get(value_key),)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
            ]
            if not values:
                continue
            mean = sum(values) / len(values)
            ordered = sorted(values)
            median = ordered[len(ordered) // 2] if len(ordered) % 2 else (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
            variance = sum((value - mean) ** 2 for value in values) / max(1, len(values) - 1)
            record: dict[str, Any] = {
                "metric_id": metric_id,
                "group_id": group_id,
                "n": len(values),
                "missing": len(group_rows) - len(values),
                "excluded": sum(int(row.get("excluded_count", 0) or 0) for row in group_rows),
                "mean": mean,
                "median": median,
                "sd": variance ** 0.5,
                "min": min(values),
                "max": max(values),
                "coverage_ratio": sum(float(row.get("coverage_ratio", 0.0) or 0.0) for row in group_rows) / len(group_rows),
                "denominator_text": "inference-safe cell summaries",
                "unit": METRIC_UNITS.get(metric_id, "unknown"),
                "metric_source_field": value_key,
                "metric_definition_version": "1",
                # Kept in the bundle for deterministic inference and figure
                # regeneration.  It is not used as a substitute for the
                # immutable observations table.
                "values": values,
            }
            for factor_id in group_by_factor_ids:
                record[f"factor_{factor_id}"] = group_rows[0].get(f"factor_{factor_id}")
            output.append(record)
        return output

    @staticmethod
    def _inference_rows(request: StatisticsComputationSpec, descriptive: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not request.statistical_test:
            return []
        method = str(request.statistical_test.get("method", "")).upper()
        base = {
            "method": method,
            "multiplicity_family_id": request.multiplicity_family_id,
            "correction_method": request.correction_method,
        }
        if not descriptive:
            return [{**base, "status": "INSUFFICIENT_DATA", "message": "No valid observations."}]
        group_map = {str(row.get("group_id")): list(row.get("values") or []) for row in descriptive}
        requested_a = request.statistical_test.get("group_a")
        requested_b = request.statistical_test.get("group_b")
        if requested_a is not None and requested_b is not None:
            groups = [str(requested_a), str(requested_b)]
        else:
            groups = list(group_map)
        if method in {"ONE_SAMPLE_T", "ONE_SAMPLE_TTEST"}:
            values = group_map.get(groups[0], []) if groups else []
            null = float(request.statistical_test.get("population_mean", 0.0))
            if len(values) < 2:
                return [{**base, "status": "INSUFFICIENT_DATA", "message": "At least two observations are required."}]
            try:
                from scipy import stats
                result = stats.ttest_1samp(values, null, nan_policy="omit")
                return [{**base, "status": "READY", "n": len(values), "statistic": float(result.statistic), "p_value": float(result.pvalue), "effect_size": _cohens_d_one_sample(values, null)}]
            except Exception as error:
                return [{**base, "status": "MODEL_FAILED", "message": str(error)}]
        if len(groups) < 2 or groups[0] not in group_map or groups[1] not in group_map:
            return [{**base, "status": "INSUFFICIENT_DATA", "message": "Two factor cells are required for this inference request."}]
        left, right = group_map[groups[0]], group_map[groups[1]]
        if len(left) < 2 or len(right) < 2:
            return [{**base, "status": "INSUFFICIENT_DATA", "message": "Each factor cell needs at least two observations."}]
        try:
            from scipy import stats
            if method in {"INDEPENDENT_T", "INDEPENDENT_TTEST", "WELCH_T", "T_TEST"}:
                result = stats.ttest_ind(left, right, equal_var=False, nan_policy="omit")
                statistic = float(result.statistic)
                p_value = float(result.pvalue)
                effect_size = _cohens_d(left, right)
                mean_difference = (sum(left) / len(left)) - (sum(right) / len(right))
                left_var = sum((value - sum(left) / len(left)) ** 2 for value in left) / max(1, len(left) - 1)
                right_var = sum((value - sum(right) / len(right)) ** 2 for value in right) / max(1, len(right) - 1)
                standard_error = math.sqrt(left_var / len(left) + right_var / len(right))
                degrees_of_freedom = ((left_var / len(left) + right_var / len(right)) ** 2) / max(1e-12, ((left_var / len(left)) ** 2 / max(1, len(left) - 1)) + ((right_var / len(right)) ** 2 / max(1, len(right) - 1)))
            elif method in {"PAIRED_T", "PAIRED_TTEST"}:
                n = min(len(left), len(right))
                result = stats.ttest_rel(left[:n], right[:n], nan_policy="omit")
                statistic = float(result.statistic)
                p_value = float(result.pvalue)
                effect_size = _cohens_d([left[i] - right[i] for i in range(n)], [0.0] * n)
                differences = [left[i] - right[i] for i in range(n)]
                mean_difference = sum(differences) / n
                standard_error = math.sqrt(sum((value - mean_difference) ** 2 for value in differences) / max(1, n - 1)) / math.sqrt(n)
                degrees_of_freedom = n - 1
            elif method in {"MANN_WHITNEY", "MANN_WHITNEY_U", "MWU"}:
                result = stats.mannwhitneyu(left, right, alternative="two-sided")
                statistic = float(result.statistic)
                p_value = float(result.pvalue)
                effect_size = _rank_biserial(left, right)
                mean_difference = (sum(left) / len(left)) - (sum(right) / len(right))
                standard_error = None
                degrees_of_freedom = None
            elif method in {"WILCOXON", "PAIRED_WILCOXON"}:
                n = min(len(left), len(right))
                result = stats.wilcoxon(left[:n], right[:n])
                statistic = float(result.statistic)
                p_value = float(result.pvalue)
                effect_size = _rank_biserial([left[i] for i in range(n)], [right[i] for i in range(n)])
                mean_difference = (sum(left[:n]) / n) - (sum(right[:n]) / n)
                standard_error = None
                degrees_of_freedom = None
            else:
                return [{**base, "status": "MODEL_FAILED", "message": f"Unsupported statistical test: {method}"}]
            corrected = _correct_p_values([p_value], request.correction_method)[0]
            ci_low = ci_high = None
            if standard_error is not None and degrees_of_freedom is not None and degrees_of_freedom > 0:
                critical = float(stats.t.ppf(0.975, degrees_of_freedom))
                ci_low = mean_difference - critical * standard_error
                ci_high = mean_difference + critical * standard_error
            return [{
                **base,
                "status": "READY",
                "group_a": groups[0],
                "group_b": groups[1],
                "n_a": len(left),
                "n_b": len(right),
                "statistic": statistic,
                "p_value": p_value,
                "p_value_corrected": corrected,
                "effect_size": effect_size,
                "mean_difference": mean_difference,
                "ci_low": ci_low,
                "ci_high": ci_high,
                "assumption_status": "WARNING_SMALL_SAMPLE" if min(len(left), len(right)) < 5 else "NOT_CHECKED",
                "diagnostics": "Normality/homoscedasticity diagnostics are not automatic; inspect the cell-level quality report.",
            }]
        except Exception as error:
            return [{**base, "status": "MODEL_FAILED", "message": str(error)}]

    @staticmethod
    def _figure_spec(request: StatisticsComputationSpec, descriptive: list[dict[str, Any]]) -> dict[str, Any]:
        figure_request = request.figure_request or {"figure_type": "table"}
        return {
            "figure_type": figure_request.get("figure_type", "table"),
            "metric_id": request.metric_id,
            "unit": METRIC_UNITS.get(request.metric_id, "unknown"),
            "x": [row["group_id"] for row in descriptive],
            "y": [row["mean"] for row in descriptive],
            "error_low": [],
            "error_high": [],
            "normalisation": figure_request.get("normalisation", "count"),
            "table_rows": descriptive,
            "dataset_id": request.dataset_id,
        }

    @staticmethod
    def _quality_counts(
        snapshot: RecordingSourceSnapshot,
        source_rows: list[Mapping[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> dict[str, int]:
        counts = {
            "selected_fixation_events": 0,
            "selected_saccade_events": 0,
            "assigned_fixation_aoi_events": 0,
            "unassigned_fixation_aoi_events": 0,
            "no_hit_aoi": 0,
            "multi_hit_aoi": 0,
            "no_hit_epoch": 0,
            "multi_hit_epoch": 0,
            "out_of_bounds": 0,
            "unmapped_factor_rows": 0,
            "ambiguous_rows": 0,
            "unmapped_transfer_rows": 0,
            "manual_review_transfer_rows": 0,
            "not_evidence_backed_transfer_rows": 0,
            "unmapped_event_rows": 0,
            "source_rows_without_frame": 0,
        }
        factor_source_ids = {
            (binding.source_kind, binding.source_id)
            for binding in recipe.label_bindings
        }
        # A transfer interval is expanded into one observation per action
        # frame.  Deduplicate quality counts by the canonical source IDs so
        # the report describes source rows rather than frame expansion.
        seen_transfer_ids: set[str] = set()
        seen_event_ids: set[str] = set()
        seen_orphan_ids: set[str] = set()
        seen_aoi_entities: set[str] = set()
        seen_typed_event_ids: set[tuple[str, str]] = set()
        for raw in source_rows:
            aoi_ids = StatisticsService._ids(raw, "aoi_ids", "aoi_id")
            epoch_ids = ((str(raw.get("section_condition_id")),) if raw.get("section_condition_id") else ())
            event_ids = StatisticsService._ids(raw, "event_ids", "event_id")
            event_types = tuple(raw.get("event_types") or ())
            event_aoi_ids = raw.get("event_aoi_ids")
            transfer_id = str(
                raw.get("transfer_fixation_id") or raw.get("fixation_id") or ""
            ).strip()
            if event_ids:
                for event_index, event_id in enumerate(event_ids):
                    event_type = str(
                        event_types[event_index]
                        if event_index < len(event_types)
                        else raw.get("event_type") or ""
                    ).casefold()
                    # Effective AOI assignment is fixation scoped. Count
                    # event types separately and deduplicate by event ID,
                    # never by the transfer interval that may contain more
                    # than one event.
                    if event_type not in {"fixation", "saccade"}:
                        continue
                    entity_id = str(event_id or transfer_id)
                    typed_key = (entity_id, event_type)
                    if entity_id and typed_key not in seen_typed_event_ids:
                        seen_typed_event_ids.add(typed_key)
                        if event_type == "saccade":
                            counts["selected_saccade_events"] += 1
                            continue
                        counts["selected_fixation_events"] += 1
                        if event_aoi_ids is not None:
                            aoi_value = (
                                event_aoi_ids[event_index]
                                if event_index < len(event_aoi_ids)
                                else None
                            )
                            assigned = str(aoi_value or "").strip().casefold() not in {
                                "", "unmapped", "n/a", "na", "none"
                            }
                            counts[
                                "assigned_fixation_aoi_events"
                                if assigned
                                else "unassigned_fixation_aoi_events"
                            ] += 1
                            entity_aoi_ids = (str(aoi_value),) if assigned else ()
                        else:
                            entity_aoi_ids = (
                                ()
                                if StatisticsService._recipe_has_aoi_dimension(recipe)
                                else aoi_ids
                            )
                        counts["no_hit_aoi"] += not bool(entity_aoi_ids)
                        counts["multi_hit_aoi"] += len(entity_aoi_ids) > 1
            elif transfer_id:
                if transfer_id not in seen_aoi_entities:
                    seen_aoi_entities.add(transfer_id)
                    if event_aoi_ids is not None:
                        event_aoi_value = next(
                            (value for value in event_aoi_ids if value not in (None, "")),
                            None,
                        )
                        entity_aoi_ids = (str(event_aoi_value),) if event_aoi_value else ()
                    else:
                        entity_aoi_ids = aoi_ids
                    counts["no_hit_aoi"] += not bool(entity_aoi_ids)
                    counts["multi_hit_aoi"] += len(entity_aoi_ids) > 1
            else:
                # Frame-only gaze sources have no event key.  Count each
                # distinct frame once, rather than each expanded join row.
                frame_key = str(raw.get("frame_idx") if raw.get("frame_idx") is not None else repr(raw))
                if frame_key not in seen_aoi_entities:
                    seen_aoi_entities.add(frame_key)
                    counts["no_hit_aoi"] += not bool(aoi_ids)
                    counts["multi_hit_aoi"] += len(aoi_ids) > 1
            counts["no_hit_epoch"] += not bool(epoch_ids)
            counts["multi_hit_epoch"] += len(epoch_ids) > 1
            frame_value = raw.get("frame_idx")
            if frame_value is not None and not (snapshot.frame_index_base <= int(frame_value) < snapshot.frame_index_base + snapshot.total_frames):
                counts["out_of_bounds"] += 1
            if len(aoi_ids) > 1 or len(epoch_ids) > 1:
                counts["ambiguous_rows"] += 1
            has_v2_factor_assignment = bool(raw.get("section_factor_assignments"))
            has_aoi_factor_assignment = any(("AOI", source_id) in factor_source_ids for source_id in aoi_ids)
            if factor_source_ids and not (has_aoi_factor_assignment or has_v2_factor_assignment):
                counts["unmapped_factor_rows"] += 1
            source_kind = str(raw.get("source_row_kind") or "")
            transfer_id = str(
                raw.get("transfer_fixation_id")
                or raw.get("fixation_id")
                or raw.get("event_id")
                or ""
            ).strip()
            event_id = str(raw.get("event_id") or "").strip()
            if "transfer" in source_kind or raw.get("mapping_status") not in (None, ""):
                transfer_key = transfer_id or repr(
                    (
                        raw.get("action_frame_start"),
                        raw.get("action_frame_end"),
                        event_id,
                    )
                )
                if transfer_key not in seen_transfer_ids:
                    seen_transfer_ids.add(transfer_key)
                    if str(raw.get("mapping_status") or "").upper() != "MAPPED":
                        counts["unmapped_transfer_rows"] += 1
                    if StatisticsService._as_quality_bool(raw.get("manual_review_required")):
                        counts["manual_review_transfer_rows"] += 1
                    if raw.get("evidence_backed") not in (None, "") and not StatisticsService._as_quality_bool(raw.get("evidence_backed")):
                        counts["not_evidence_backed_transfer_rows"] += 1
            projection_statuses = tuple(raw.get("projection_statuses") or ())
            row_event_ids = tuple(raw.get("event_ids") or ())
            if not row_event_ids and event_id:
                row_event_ids = (event_id,)
            if "event" in source_kind or raw.get("projection_status") not in (None, ""):
                row_event_ids = row_event_ids or (
                    event_id
                    or repr(
                        (
                            raw.get("action_frame_start"),
                            raw.get("action_frame_end"),
                            raw.get("event_type"),
                        )
                    ),
                )
                row_statuses = projection_statuses or (
                    str(raw.get("projection_status") or "").upper(),
                )
                for event_index, event_key in enumerate(row_event_ids):
                    event_key = str(event_key or "").strip() or repr(
                        (raw.get("action_frame_start"), raw.get("action_frame_end"), event_index)
                    )
                    if event_key in seen_event_ids:
                        continue
                    seen_event_ids.add(event_key)
                    status = row_statuses[event_index] if event_index < len(row_statuses) else ""
                    if str(status or "").upper() != "MAPPED":
                        counts["unmapped_event_rows"] += 1
            if raw.get("frame_idx") in (None, ""):
                orphan_key = transfer_id or event_id or repr(raw)
                if orphan_key not in seen_orphan_ids:
                    seen_orphan_ids.add(orphan_key)
                    counts["source_rows_without_frame"] += 1
        return {key: int(value) for key, value in counts.items()}

    @staticmethod
    def _as_quality_bool(value: Any) -> bool:
        """Parse source quality flags without treating missing as false."""

        if isinstance(value, bool):
            return value
        return str(value or "").strip().casefold() in {"1", "true", "yes", "y", "t"}

    def _normalize_rows(
        self,
        recipe: StatisticsDatasetRecipe,
        snapshot: RecordingSourceSnapshot,
        source_rows: Iterable[Mapping[str, Any]],
    ) -> tuple[list[dict[str, Any]], int]:
        # A recipe source can carry more than one factor assignment. Preserve
        # every assignment instead of silently overwriting all but the last.
        binding_lookup: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
        for binding in recipe.label_bindings:
            key = (str(binding.source_kind), str(binding.source_id))
            assignment = (str(binding.factor_id), str(binding.level_id))
            if assignment not in binding_lookup[key]:
                binding_lookup[key].append(assignment)
        normalized: list[dict[str, Any]] = []
        excluded = 0
        for raw in source_rows:
            if "frame_idx" not in raw:
                excluded += 1
                continue
            try:
                frame_idx = int(raw["frame_idx"])
            except (TypeError, ValueError, OverflowError):
                # Canonical external readers retain source rows/events that
                # have no projected action frame.  They remain available in
                # the quality report, but cannot participate in a
                # frame-indexed analysis cell.
                excluded += 1
                continue
            if frame_idx < snapshot.frame_index_base or frame_idx >= snapshot.frame_index_base + snapshot.total_frames:
                excluded += 1
                continue
            base = dict(raw)
            base.update(
                project_id=recipe.project_id,
                # Each snapshot keeps its own participant identity so a
                # project-level recipe can span several participants without
                # merging distinct subjects under one recipe-level label.
                participant_id=str(snapshot.participant_id or recipe.participant_id),
                recording_id=snapshot.recording_id,
                # Composite event identity (recording|source|event_run|event)
                # requires the pinned run on every row.
                event_run_id=snapshot.event_run_id,
                frame_idx=frame_idx,
            )
            # AOI observations are not an implicit analysis dimension.  Frame
            # AOI joins can be present on every source row even for a global
            # measure such as valid-gaze rate; ignore them unless the recipe
            # explicitly asks for AOI identity or selects an AOI-dependent
            # measure.
            aoi_ids = (
                self._ids(raw, "aoi_ids", "aoi_id")
                if self._recipe_has_aoi_scope(recipe)
                else ()
            )
            event_ids = self._ids(raw, "event_ids", "event_id")
            event_types = tuple(raw.get("event_types") or ())
            effective_fixation_aoi_scope = (
                str(getattr(recipe, "aoi_scope", "") or "").strip().upper()
                == "EFFECTIVE_FIXATION_AOI"
            )
            transfer_id = str(
                raw.get("transfer_fixation_id") or raw.get("fixation_id") or ""
            ).strip()
            aoi_row_groups: list[tuple[str | None, tuple[int, ...], str | None]] = []
            if effective_fixation_aoi_scope:
                # AOI-grain rows follow exactly one pinned effective AOI per
                # fixation event. Do not fall back to frame-level AOI joins:
                # one source frame may contain several events with different
                # AOI assignments, or an event may be unassigned.
                event_aoi_values = raw.get("event_aoi_ids")
                if event_ids:
                    by_aoi: dict[str, list[int]] = defaultdict(list)
                    for event_index, event_id in enumerate(event_ids):
                        event_type = str(
                            event_types[event_index]
                            if event_index < len(event_types)
                            else raw.get("event_type") or ""
                        ).casefold()
                        value = (
                            event_aoi_values[event_index]
                            if event_aoi_values is not None
                            and event_index < len(event_aoi_values)
                            and event_type == "fixation"
                            else None
                        )
                        value_text = str(value or "").strip()
                        aoi_id = (
                            value_text
                            if value_text and value_text.casefold() not in {"unmapped", "n/a", "na", "none"}
                            else "UNMAPPED"
                        )
                        by_aoi[aoi_id].append(event_index)
                    for aoi_id, indices in by_aoi.items():
                        event_group_types = [
                            str(event_types[index] if index < len(event_types) else "").casefold()
                            for index in indices
                        ]
                        reason = None
                        if aoi_id == "UNMAPPED":
                            if event_aoi_values is None:
                                reason = "EFFECTIVE_FIXATION_AOI_UNAVAILABLE"
                            elif any(item != "fixation" for item in event_group_types):
                                reason = "AOI_ASSIGNMENT_NOT_DEFINED_FOR_EVENT_TYPE"
                            else:
                                reason = "NO_EFFECTIVE_FIXATION_AOI"
                        aoi_row_groups.append((aoi_id, tuple(indices), reason))
                elif transfer_id:
                    value = (
                        tuple(event_aoi_values or ())[0]
                        if event_aoi_values is not None and tuple(event_aoi_values)
                        else None
                    )
                    aoi_id = str(value or "").strip()
                    aoi_id = aoi_id if aoi_id and aoi_id.casefold() not in {"unmapped", "n/a", "na", "none"} else "UNMAPPED"
                    reason = None if aoi_id != "UNMAPPED" else (
                        "NO_EFFECTIVE_FIXATION_AOI"
                        if event_aoi_values is not None
                        else "EFFECTIVE_FIXATION_AOI_UNAVAILABLE"
                    )
                    aoi_row_groups.append((aoi_id, (), reason))
                else:
                    aoi_row_groups.append(("UNMAPPED", (), "NO_FIXATION_EVENT"))
            else:
                aoi_row_groups = [(aoi_id, (), None) for aoi_id in aoi_ids]
                if not aoi_row_groups:
                    aoi_row_groups = [(None, (), None)]

            # V1 label IDs are not statistical conditions. V2 membership is attached below.
            epoch_ids = ()
            epoch_assignments = apply_assignment_policy(
                epoch_ids, recipe.epoch_assignment_policy, recipe.epoch_priority_order
            ) or (None,)
            for aoi_id, event_indices, aoi_missing_reason in aoi_row_groups:
                row_source = dict(base)
                if self._recipe_has_aoi_dimension(recipe):
                    if effective_fixation_aoi_scope and event_ids:
                        selected_event_ids = tuple(event_ids[index] for index in event_indices)
                        aligned_fields = (
                            "event_ids", "event_types", "event_durations_ms", "event_aoi_ids",
                "projection_statuses", "event_saccade_amplitude_deg",
                            "event_amplitude_deg", "event_amplitude_unit",
                            "event_centroid_x_px", "event_centroid_y_px", "event_cx_px",
                            "event_cy_px", "event_start_x_px", "event_start_y_px",
                            "event_end_x_px", "event_end_y_px", "event_start_gaze_ray",
                            "event_end_gaze_ray", "event_camera_intrinsics",
                            "event_camera_intrinsic_matrix", "event_valid",
                            "event_is_valid", "event_rejected", "event_status",
                            "event_vendor_event_type_raw", "event_vendor_event_id",
                            "event_vendor_native_event_id", "event_event_origin",
                            "event_algorithm_id",
                        )
                        for field in aligned_fields:
                            values = raw.get(field)
                            if values is not None:
                                row_source[field] = tuple(
                                    values[index] for index in event_indices if index < len(values)
                                )
                        selected_id_set = set(selected_event_ids)
                        if raw.get("event_intervals_us") is not None:
                            row_source["event_intervals_us"] = tuple(
                                interval for interval in raw.get("event_intervals_us") or ()
                                if len(tuple(interval)) >= 1 and str(tuple(interval)[0]) in selected_id_set
                            )
                        if raw.get("fixation_section_pairs") is not None:
                            row_source["fixation_section_pairs"] = tuple(
                                pair for pair in raw.get("fixation_section_pairs") or ()
                                if len(tuple(pair)) >= 1 and str(tuple(pair)[0]) in selected_id_set
                            )
                    row_source["aoi_ids"] = (aoi_id,)
                    row_source["aoi_id"] = aoi_id
                    row_source["aoi_assignment_status"] = (
                        "UNMAPPED" if aoi_id == "UNMAPPED"
                        else "ASSIGNED" if aoi_id
                        else None
                    )
                    row_source["aoi_missing_reason"] = aoi_missing_reason
                if effective_fixation_aoi_scope:
                    aoi_assignments = (
                        (None,)
                        if aoi_id == "UNMAPPED"
                        else (Assignment(
                            source_id=aoi_id,
                            assignment_policy="PINNED_EFFECTIVE_FIXATION",
                            assignment_count=1,
                            assignment_weight=1.0,
                            is_ambiguous=False,
                        ),)
                    )
                else:
                    aoi_assignments = (
                        apply_assignment_policy(
                            (aoi_id,), recipe.aoi_assignment_policy, recipe.aoi_priority_order
                        )
                        if aoi_id not in (None, "")
                        else (None,)
                    )
                for aoi_assignment in aoi_assignments:
                    for epoch_assignment in epoch_assignments:
                        if (aoi_assignment and aoi_assignment.excluded) or (epoch_assignment and epoch_assignment.excluded):
                            excluded += 1
                            continue
                        row = dict(row_source)
                        row["aoi_id"] = (
                            "UNMAPPED"
                            if effective_fixation_aoi_scope and aoi_id == "UNMAPPED"
                            else aoi_assignment.source_id if aoi_assignment else None
                        )
                        row["epoch_label_id"] = epoch_assignment.source_id if epoch_assignment else None
                        row["aoi_assignment_policy"] = aoi_assignment.assignment_policy if aoi_assignment else recipe.aoi_assignment_policy
                        row["epoch_assignment_policy"] = epoch_assignment.assignment_policy if epoch_assignment else recipe.epoch_assignment_policy
                        row["aoi_assignment_count"] = aoi_assignment.assignment_count if aoi_assignment else 0
                        row["epoch_assignment_count"] = epoch_assignment.assignment_count if epoch_assignment else 0
                        row["aoi_assignment_weight"] = aoi_assignment.assignment_weight if aoi_assignment else 1.0
                        row["epoch_assignment_weight"] = epoch_assignment.assignment_weight if epoch_assignment else 1.0
                        row["is_ambiguous"] = bool((aoi_assignment and aoi_assignment.is_ambiguous) or (epoch_assignment and epoch_assignment.is_ambiguous))
                        if aoi_assignment and aoi_assignment.excluded:
                            row["exclusion_reason"] = aoi_assignment.exclusion_reason
                        elif epoch_assignment and epoch_assignment.excluded:
                            row["exclusion_reason"] = epoch_assignment.exclusion_reason
                        for kind, source_id in (("AOI", row["aoi_id"]), ("EPOCH", row["epoch_label_id"])):
                            for factor_id, level_id in binding_lookup.get((kind, source_id), ()):
                                row[f"factor_{factor_id}"] = level_id
                        # Each Epoch V2 section carries one authoritative
                        # Factor-Level pair; never infer it from V1 labels.
                        for factor_id, level_id in tuple(raw.get("section_factor_assignments") or ()):
                            row[f"factor_{factor_id}"] = level_id
                        normalized.append(row)
        return normalized, excluded

    @staticmethod
    def _ids(raw: Mapping[str, Any], plural: str, singular: str) -> tuple[str, ...]:
        values = raw.get(plural)
        if values is None and raw.get(singular) is not None:
            values = (raw.get(singular),)
        if isinstance(values, str):
            values = (values,)
        return tuple(str(value) for value in (values or ()) if value is not None)

    def _load_default_source_rows(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> list[dict[str, Any]]:
        """Join canonical gaze, pinned events, AOI and Epoch artifacts by frame.

        This intentionally operates on the persisted artifacts rather than on
        a mutable service cache.  A custom ``artifact_loader`` remains
        available for integrations/tests, while a normal V01 installation now
        produces a useful dataset without an adapter-specific callback.
        """
        if str(snapshot.analysis_source_id or "original_scene") != "original_scene":
            return self._load_external_source_rows(project_id, snapshot)
        filesystem = self.store.filesystem_store
        recording_dir = filesystem.recording_path(project_id, snapshot.recording_id)
        gaze_path = recording_dir / "gaze_samples.parquet"
        if not gaze_path.exists():
            return []
        schema = pq.read_schema(gaze_path)
        available = set(schema.names)
        columns = [name for name in (
            "sample_id", "t_session_us", "scene_frame_index", "gaze_valid",
            "gaze_x_px", "gaze_y_px", "left_pupil_size_mm", "right_pupil_size_mm",
            "source_timestamp_ms", "scene_frame_time_us",
        ) if name in available]
        optional_sample_fields = (
            "pupil_left_valid", "left_pupil_valid", "pupil_valid_left",
            "pupil_right_valid", "right_pupil_valid", "pupil_valid_right",
            "pupil_valid", "pupil_occluded", "occluded", "eye_occluded",
            "gaze_ray_x", "gaze_ray_y", "gaze_ray_z",
            "gaze_direction_x", "gaze_direction_y", "gaze_direction_z",
            "vendor_event_type", "vendor_event_number_raw", "vendor_event_id",
        )
        columns.extend(name for name in optional_sample_fields if name in available and name not in columns)
        gaze_rows = pq.read_table(gaze_path, columns=columns).to_pylist()
        pupil_channel_present = bool({"left_pupil_size_mm", "right_pupil_size_mm", "pupil_left_mm", "pupil_right_mm"}.intersection(available))
        vendor_event_channel_present = {"vendor_event_type", "vendor_event_number_raw"}.issubset(available)

        # Events are interval artifacts.  We attach every event intersecting a
        # frame timestamp; downstream cell summaries deduplicate event IDs.
        events: list[dict[str, Any]] = []
        event_path = recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet"
        if not event_path.exists():
            legacy = recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet"
            event_path = legacy if legacy.exists() else event_path
        if event_path.exists():
            events = pq.read_table(event_path).to_pylist()

        aoi_by_frame: dict[int, list[str]] = defaultdict(list)
        effective_mapping = self._load_effective_mapping(project_id, snapshot)
        if effective_mapping is not None:
            frame_assignments, _snapshot_hash = effective_mapping
            for frame, aoi_ids in frame_assignments.items():
                for aoi_id in aoi_ids:
                    normalized_aoi_id = str(aoi_id or "").strip()
                    if normalized_aoi_id and normalized_aoi_id not in aoi_by_frame[int(frame)]:
                        aoi_by_frame[int(frame)].append(normalized_aoi_id)
        else:
            aoi_path = self._mapping_artifact_file(project_id, snapshot, "track_state.parquet")
            if aoi_path.exists():
                for row in pq.read_table(aoi_path).to_pylist():
                    state = str(row.get("state") or "").upper()
                    if state in {"VISIBLE", "UNKNOWN", "TRACKED", "VERIFIED"}:
                        frame = row.get("frame_idx")
                        aoi_id = row.get("aoi_id")
                        if frame is not None and aoi_id is not None and str(aoi_id) not in aoi_by_frame[int(frame)]:
                            aoi_by_frame[int(frame)].append(str(aoi_id))

        # Rows without a frame index are skipped below, so only attach events
        # for rows that will be emitted.
        attached_events = _attach_events_by_time(
            [
                source.get("t_session_us") if source.get("scene_frame_index") is not None else None
                for source in gaze_rows
            ],
            events,
        )
        rows: list[dict[str, Any]] = []
        previous_time: int | None = None
        for row_number, source in enumerate(gaze_rows):
            frame_value = source.get("scene_frame_index")
            if frame_value is None:
                continue
            frame_idx = int(frame_value)
            timestamp = source.get("t_session_us")
            frame_events = attached_events[row_number]
            event_ids = [str(event.get("event_id")) for event in frame_events if event.get("event_id") is not None]
            event_types = [str(event.get("event_type") or "other") for event in frame_events]
            event_durations_ms = [
                float(event.get("duration_ms"))
                if event.get("duration_ms") is not None
                else float(event.get("duration_us")) / 1000.0
                if event.get("duration_us") is not None
                else (
                    max(0.0, (float(event.get("offset_us")) - float(event.get("onset_us"))) / 1000.0)
                    if event.get("offset_us") is not None and event.get("onset_us") is not None
                    else None
                )
                for event in frame_events
            ]
            interval_us = None
            if timestamp is not None and previous_time is not None and int(timestamp) >= previous_time:
                interval_us = int(timestamp) - previous_time
            if timestamp is not None:
                previous_time = int(timestamp)
            row = dict(source)
            row.update({
                "frame_idx": frame_idx,
                "aoi_ids": tuple(aoi_by_frame.get(frame_idx, ())),
                "event_ids": tuple(event_ids),
                "event_types": tuple(event_types),
                "event_durations_ms": tuple(event_durations_ms),
                # Interval facts let the V2 membership layer assign fixations
                # without re-reading artifacts.
                "event_intervals_us": tuple(
                    (
                        str(event.get("event_id")),
                        int(event.get("onset_us") or 0),
                        int(event.get("offset_us") or event.get("onset_us") or 0),
                    )
                    for event in frame_events
                    if event.get("event_id") is not None
                ),
                "frame_duration_us": interval_us,
                "gaze_channel_present": True,
                "event_channel_present": event_path.exists(),
                "pupil_channel_present": pupil_channel_present,
                "vendor_event_channel_present": vendor_event_channel_present,
            })
            for field in optional_sample_fields:
                if field in source:
                    row[field] = source[field]
            if vendor_event_channel_present:
                row["vendor_event_type_raw"] = source.get("vendor_event_type")
                row["vendor_event_native_id"] = source.get("vendor_event_id") or source.get("vendor_event_number_raw")
            if event_ids:
                row["event_id"] = event_ids[0]
                row["event_type"] = event_types[0]
                row["event_duration_ms"] = event_durations_ms[0]
                optional_event_fields = (
                    "saccade_amplitude_deg", "event_amplitude_deg", "amplitude_deg",
                    "amplitude_unit", "centroid_x_px", "centroid_y_px", "cx_px", "cy_px",
                    "start_x_px", "start_y_px", "end_x_px", "end_y_px",
                    "start_gaze_ray", "end_gaze_ray", "camera_intrinsics",
                    "camera_intrinsic_matrix", "event_valid", "event_is_valid",
                    "event_rejected", "event_status", "vendor_event_type_raw",
                    "vendor_event_id", "vendor_native_event_id", "event_origin",
                )
                for field in optional_event_fields:
                    if any(field in event for event in frame_events):
                        key = field if field.startswith("event_") else f"event_{field}"
                        row[key] = tuple(event.get(field) for event in frame_events)
                if any("algorithm_id" in event for event in frame_events):
                    row["event_algorithm_id"] = tuple(event.get("algorithm_id") for event in frame_events)
            rows.append(row)
        return rows

    def _load_external_source_rows(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> list[dict[str, Any]]:
        """Build Statistics observations exclusively from one Sync source.

        The external source has no canonical ``gaze_samples.parquet`` in the
        scene coordinate space.  Its authoritative gaze/fixation rows are the
        published transfer table and its event rows are the published time
        projection table.  AOI and Epoch membership are joined in action-frame
        space only after their artifacts have passed source-provenance
        validation.
        """
        if self._analysis_source_service is None:
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                "The AnalysisSource catalog is required to materialize an external Statistics source.",
            )
        source = self._resolve_analysis_source(project_id, snapshot)
        if source is None or not bool(getattr(source, "available", False)):
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                f"External source '{snapshot.analysis_source_id}' is not READY.",
            )

        transfer_rows = list(
            self._analysis_source_service.fixation_transfer_rows(
                project_id,
                snapshot.recording_id,
                snapshot.analysis_source_id,
            )
        )
        projection_rows = list(
            self._analysis_source_service.event_time_projection_rows(
                project_id,
                snapshot.recording_id,
                snapshot.analysis_source_id,
            )
        )

        # The catalog pins the files, while these row-level checks pin their
        # declared lineage.  A replaced CSV with a valid path/checksum from a
        # different source must not become a valid Statistics observation just
        # because its columns happen to be compatible.
        expected_transfer = str(snapshot.sync_transfer_run_id or "")
        expected_alignment = str(snapshot.sync_alignment_id or "")
        expected_projection = str(snapshot.sync_event_projection_id or "")
        expected_event_run = str(snapshot.event_run_id or "")

        def assert_row_lineage(
            rows: Sequence[Mapping[str, Any]],
            fields: Sequence[tuple[str, str]],
            label: str,
        ) -> None:
            for row in rows:
                for field, expected in fields:
                    if not expected:
                        continue
                    actual = str(row.get(field) or "").strip()
                    if (
                        field == "event_run_id"
                        and expected == "vendor_native"
                        and not actual
                        and (
                            str(row.get("event_source_id") or "").strip() == "vendor_native"
                            or str(row.get("event_source_kind") or "").strip() == "vendor_native_fallback"
                            or str(row.get("event_id") or "").strip().startswith("evt_vendor_native:")
                        )
                    ):
                        actual = "vendor_native"
                    if not actual or actual != expected:
                        raise HeadGazeError(
                            ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                            f"External {label} row has mismatched or missing '{field}' provenance.",
                        )

        assert_row_lineage(
            transfer_rows,
            (
                ("transfer_run_id", expected_transfer),
                ("event_run_id", expected_event_run),
            ),
            "fixation transfer",
        )
        assert_row_lineage(
            projection_rows,
            (
                ("transfer_run_id", expected_transfer),
                ("event_run_id", expected_event_run),
                ("alignment_id", expected_alignment),
                ("event_projection_id", expected_projection),
            ),
            "event projection",
        )

        def as_int(value) -> int | None:
            try:
                if value in (None, ""):
                    return None
                return int(float(value))
            except (TypeError, ValueError, OverflowError):
                return None

        def as_float(value) -> float | None:
            try:
                if value in (None, ""):
                    return None
                number = float(value)
                return number if math.isfinite(number) else None
            except (TypeError, ValueError, OverflowError):
                return None

        # AOI mapping is deliberately looked up only through the pinned
        # version artifact.  When Review has published an effective snapshot,
        # use that same assignment projection (including UNASSIGN tombstones)
        # instead of resurrecting rows from the raw track_state table.  Never
        # inspect the original flat mapping files for an external snapshot.
        aoi_by_frame: dict[int, list[str]] = defaultdict(list)
        effective_mapping = self._load_effective_mapping(project_id, snapshot)
        if effective_mapping is not None:
            frame_assignments, _snapshot_hash = effective_mapping
            for frame, aoi_ids in frame_assignments.items():
                for aoi_id in aoi_ids:
                    normalized_aoi_id = str(aoi_id or "").strip()
                    if normalized_aoi_id and normalized_aoi_id not in aoi_by_frame[int(frame)]:
                        aoi_by_frame[int(frame)].append(normalized_aoi_id)
        elif snapshot.mapping_artifact_ref:
            try:
                mapping_path = self._mapping_artifact_file(
                    project_id, snapshot, "track_state.parquet"
                )
            except HeadGazeError:
                mapping_path = None
            if mapping_path is not None and mapping_path.is_file():
                try:
                    mapping_rows = pq.read_table(mapping_path).to_pylist()
                except Exception:
                    mapping_rows = []
                for row in mapping_rows:
                    if str(row.get("analysis_source_id") or "") != snapshot.analysis_source_id:
                        continue
                    state = str(row.get("state") or "").upper()
                    frame = as_int(row.get("frame_idx"))
                    aoi_id = str(row.get("aoi_id") or "").strip()
                    if frame is None or not aoi_id or state not in {
                        "VISIBLE", "UNKNOWN", "TRACKED", "VERIFIED"
                    }:
                        continue
                    if aoi_id not in aoi_by_frame[frame]:
                        aoi_by_frame[frame].append(aoi_id)

        events_by_frame: dict[int, list[dict[str, Any]]] = defaultdict(list)
        projection_by_event_id: dict[str, Mapping[str, Any]] = {}
        orphan_events: list[Mapping[str, Any]] = []
        for event in projection_rows:
            # ``event_time_projection_rows`` is the canonical source reader.
            # Projection status is source quality, not an eligibility filter:
            # retain UNMAPPED/STALE rows and their event IDs for Statistics QC.
            event_id = str(event.get("event_id") or "").strip()
            start = as_int(event.get("action_frame_start"))
            end = as_int(event.get("action_frame_end"))
            if event_id:
                projection_by_event_id[event_id] = event
            if not event_id or start is None:
                if event_id:
                    orphan_events.append(event)
                continue
            end = end if end is not None and end >= start else start
            onset_us = as_float(event.get("action_onset_us"))
            offset_us = as_float(event.get("action_offset_us"))
            duration_ms = (
                max(0.0, (offset_us - onset_us) / 1000.0)
                if onset_us is not None and offset_us is not None
                else None
            )
            event_record = {
                "event_id": event_id,
                "event_type": str(event.get("event_type") or "other"),
                "event_duration_ms": duration_ms,
                "event_interval_us": (
                    (int(onset_us), int(offset_us))
                    if onset_us is not None and offset_us is not None
                    else None
                ),
                "projection_status": str(event.get("projection_status") or "UNMAPPED").upper(),
                "projection_reason": str(event.get("projection_reason") or event.get("reason") or ""),
                "event_projection_id": event.get("event_projection_id"),
            }
            # Avoid expanding malformed very large ranges indefinitely.
            max_frame = max(0, int(snapshot.total_frames) - 1)
            frame_range = range(max(0, start), min(max_frame, end) + 1)
            frames = tuple(frame_range)
            for frame in frames:
                if event_id not in {item["event_id"] for item in events_by_frame[frame]}:
                    events_by_frame[frame].append(event_record)
            if not frames:
                orphan_events.append(event)

        transfer_by_frame: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
        orphan_transfers: list[Mapping[str, Any]] = []
        for transfer in transfer_rows:
            # Mapping status/manual confidence are diagnostic source fields;
            # they do not decide whether a canonical transfer row is read.
            start = as_int(transfer.get("action_frame_start"))
            end = as_int(transfer.get("action_frame_end"))
            if start is None:
                start = as_int(transfer.get("action_frame"))
            if start is None:
                orphan_transfers.append(transfer)
                continue
            end = end if end is not None and end >= start else start
            max_frame = max(0, int(snapshot.total_frames) - 1)
            frames = tuple(range(max(0, start), min(max_frame, end) + 1))
            if not frames:
                orphan_transfers.append(transfer)
                continue
            for frame in frames:
                # Keep every canonical transfer row, including overlapping
                # ranges.  De-duplicating here would lose fixation IDs.
                transfer_by_frame[frame].append(transfer)

        frame_ids = sorted(set(transfer_by_frame) | set(events_by_frame))
        fps = float(getattr(source, "fps", 0.0) or 0.0)
        frame_duration_us = int(round(1_000_000.0 / fps)) if fps > 0 else None
        rows: list[dict[str, Any]] = []
        for frame_idx in frame_ids:
            projected = list(events_by_frame.get(frame_idx, ()))
            transfers = transfer_by_frame.get(frame_idx) or ({},)
            for transfer in transfers:
                transfer = dict(transfer)
                transfer_event_id = str(transfer.get("event_id") or "").strip()
                if transfer_event_id and transfer_event_id not in {item["event_id"] for item in projected}:
                    source_event = projection_by_event_id.get(transfer_event_id, {})
                    onset_us = as_float(transfer.get("action_onset_us"))
                    offset_us = as_float(transfer.get("action_offset_us"))
                    synthetic_event = {
                        "event_id": transfer_event_id,
                        "event_type": str(source_event.get("event_type") or "fixation"),
                        "event_duration_ms": (
                            max(0.0, (offset_us - onset_us) / 1000.0)
                            if onset_us is not None and offset_us is not None
                            else None
                        ),
                        "event_interval_us": (
                            (int(onset_us), int(offset_us))
                            if onset_us is not None and offset_us is not None
                            else None
                        ),
                    }
                    if source_event:
                        synthetic_event.update(
                            {
                                "projection_status": str(
                                    source_event.get("projection_status") or "UNMAPPED"
                                ).upper(),
                                "projection_reason": str(
                                    source_event.get("projection_reason")
                                    or source_event.get("reason")
                                    or ""
                                ),
                                "event_projection_id": source_event.get("event_projection_id"),
                            }
                        )
                    projected.append(synthetic_event)
                event_ids = tuple(item["event_id"] for item in projected)
                event_types = tuple(item["event_type"] for item in projected)
                event_durations = tuple(item.get("event_duration_ms") for item in projected)
                projection_statuses = tuple(
                    str(item.get("projection_status") or "").upper()
                    for item in projected
                )
                gaze_x = as_float(transfer.get("action_gaze_x"))
                gaze_y = as_float(transfer.get("action_gaze_y"))
                timestamp_us = as_int(transfer.get("action_onset_us"))
                row: dict[str, Any] = {
                    "frame_idx": frame_idx,
                    "action_frame_index": frame_idx,
                    "gaze_x_px": gaze_x,
                    "gaze_y_px": gaze_y,
                    # Coordinates describe candidate availability.  Strict
                    # source validity remains in source_gaze_valid/source_valid
                    # and the mapping quality fields below.
                    "gaze_valid": gaze_x is not None and gaze_y is not None,
                    "t_session_us": timestamp_us,
                    "frame_duration_us": frame_duration_us,
                    "aoi_ids": tuple(aoi_by_frame.get(frame_idx, ())),
                        "event_ids": event_ids,
                    "event_types": event_types,
                    "event_durations_ms": event_durations,
                    "event_intervals_us": tuple(
                        (str(item["event_id"]), *item["event_interval_us"])
                        for item in projected
                        if item.get("event_interval_us")
                    ),
                    "projection_statuses": projection_statuses,
                    "analysis_source_id": snapshot.analysis_source_id,
                    "analysis_source_kind": snapshot.analysis_source_kind,
                    "source_video_sha256": snapshot.video_sha256,
                    "transfer_run_id": snapshot.sync_transfer_run_id,
                    "alignment_id": snapshot.sync_alignment_id,
                    "event_projection_id": snapshot.sync_event_projection_id,
                    "source_row_kind": (
                        "fixation_transfer+event_projection"
                        if transfer and any(projection_statuses)
                        else "fixation_transfer"
                        if transfer
                        else "event_projection"
                    ),
                    "gaze_channel_present": True,
                    "event_channel_present": bool(snapshot.sync_event_projection_id) or bool(projection_rows),
                    "pupil_channel_present": False,
                    "vendor_event_channel_present": False,
                }
                # Keep canonical transfer identity and quality metadata on
                # every expanded row; downstream summaries can aggregate it,
                # while quality_report counts source IDs once.
                for field in (
                    "transfer_fixation_id", "fixation_id", "mapping_status",
                    "mapping_method", "mapping_confidence", "confidence_level",
                    "manual_review_required", "evidence_backed", "mapping_reason",
                    "valid_transfer_count", "source_valid", "source_gaze_valid",
                ):
                    if transfer.get(field) not in (None, ""):
                        row[field] = transfer.get(field)
                if transfer.get("source_valid") is not None:
                    row["source_valid"] = bool(transfer.get("source_valid"))
                if transfer.get("transfer_fixation_id") in (None, "") and transfer.get("fixation_id") not in (None, ""):
                    row["transfer_fixation_id"] = transfer.get("fixation_id")
                if any(projection_statuses):
                    row["projection_status"] = next(
                        status for status in projection_statuses if status
                    )
                    row["projection_reason"] = str(
                        next(
                            (
                                item.get("projection_reason")
                                for item in projected
                                if item.get("projection_status") not in (None, "")
                            ),
                            "",
                        )
                    )
                if event_ids:
                    row["event_id"] = event_ids[0]
                    row["event_type"] = event_types[0]
                    row["event_duration_ms"] = event_durations[0]
                rows.append(row)

        # Keep canonical IDs for rows without an action frame as diagnostic
        # observations.  `_normalize_rows` places them in exclusion/QC rather
        # than fabricating a frame or substituting scene coordinates.
        for transfer in orphan_transfers:
            row = self._external_orphan_row(snapshot, transfer, source_kind="fixation_transfer")
            rows.append(row)
        for event in orphan_events:
            row = self._external_orphan_row(snapshot, event, source_kind="event_projection")
            rows.append(row)
        return rows

    @staticmethod
    def _external_orphan_row(
        snapshot: RecordingSourceSnapshot,
        source_row: Mapping[str, Any],
        *,
        source_kind: str,
    ) -> dict[str, Any]:
        """Represent a source row with no action frame without inventing one."""

        event_id = str(source_row.get("event_id") or "").strip()
        row: dict[str, Any] = {
            "frame_idx": None,
            "event_ids": (event_id,) if event_id else (),
            "event_types": (str(source_row.get("event_type") or "other"),) if event_id else (),
            "event_durations_ms": (),
            "analysis_source_id": snapshot.analysis_source_id,
            "analysis_source_kind": snapshot.analysis_source_kind,
            "source_video_sha256": snapshot.video_sha256,
            "transfer_run_id": snapshot.sync_transfer_run_id,
            "alignment_id": snapshot.sync_alignment_id,
            "event_projection_id": snapshot.sync_event_projection_id,
            "source_row_kind": source_kind,
        }
        for field in (
            "event_id", "event_type", "transfer_fixation_id", "fixation_id",
            "mapping_status", "mapping_method", "mapping_confidence",
            "confidence_level", "manual_review_required", "evidence_backed",
            "mapping_reason", "projection_status", "projection_reason",
        ):
            if source_row.get(field) not in (None, ""):
                row[field] = source_row.get(field)
        if source_kind == "event_projection":
            row["projection_status"] = str(
                source_row.get("projection_status") or "UNMAPPED"
            ).upper()
        return row

    def _assert_pinned_artifacts(self, project_id: str, snapshot: RecordingSourceSnapshot) -> None:
        """Reject a materialization if pinned reviewed artifacts disappeared or changed."""
        recording_dir = self.store.filesystem_store.recording_path(project_id, snapshot.recording_id)
        if str(snapshot.analysis_source_id or "original_scene") != "original_scene":
            source = self._resolve_analysis_source(project_id, snapshot)
            if source is None or not bool(getattr(source, "available", False)):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    f"External source '{snapshot.analysis_source_id}' is no longer READY.",
                )
            source_artifacts = dict(getattr(source, "artifact_paths", {}) or {})
            for key in ("fixation_transfer_csv", "event_time_projection_csv"):
                path = Path(str(source_artifacts.get(key) or ""))
                if not path.is_file():
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                        f"Pinned external source artifact '{key}' is missing.",
                    )
            if not snapshot.mapping_artifact_ref:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "External Statistics requires a source-specific approved AOI mapping artifact.",
                )
            mapping_path = self._mapping_artifact_file(project_id, snapshot, "track_state.parquet")
            mapping_root = mapping_path.parent
            mapping_manifest_path = mapping_root / "manifest.json"
            if not mapping_manifest_path.is_file():
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "Pinned external AOI mapping manifest is missing.",
                )
            try:
                mapping_manifest = json.loads(
                    mapping_manifest_path.read_text(encoding="utf-8")
                )
            except (OSError, ValueError, TypeError) as error:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "Pinned external AOI mapping manifest is unreadable.",
                ) from error
            if (
                not isinstance(mapping_manifest, dict)
                or str(mapping_manifest.get("analysis_source_id") or "") != snapshot.analysis_source_id
                or str(mapping_manifest.get("analysis_source_kind") or "") != "synced_external"
                or str(mapping_manifest.get("source_video_sha256") or "") != snapshot.video_sha256
                or str(mapping_manifest.get("transfer_run_id") or "")
                != str(snapshot.sync_transfer_run_id or "")
                or str(mapping_manifest.get("alignment_id") or "")
                != str(snapshot.sync_alignment_id or "")
                or str(mapping_manifest.get("event_projection_id") or "")
                != str(snapshot.sync_event_projection_id or "")
            ):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_VALIDATION_STALE,
                    "Pinned external AOI mapping provenance no longer matches the source snapshot.",
                )
            # The recipe pins the reviewed mapping bytes, not just its
            # directory name.  Re-check both source-specific tables at
            # materialization time so a post-validation replacement cannot
            # smuggle original-scene rows into an external dataset.
            masks_path = mapping_root / "masks.parquet"
            track_state_path = mapping_root / "track_state.parquet"
            for candidate in (masks_path, track_state_path):
                if not candidate.is_file():
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                        f"Pinned external AOI mapping artifact is missing {candidate.name}.",
                    )
                try:
                    fields = set(pq.read_schema(candidate).names)
                    expected_source_fields = {
                        "analysis_source_id": str(snapshot.analysis_source_id or ""),
                        "analysis_source_kind": "synced_external",
                        "source_video_sha256": str(snapshot.video_sha256 or ""),
                        "transfer_run_id": str(snapshot.sync_transfer_run_id or ""),
                        "alignment_id": str(snapshot.sync_alignment_id or ""),
                        "event_projection_id": str(snapshot.sync_event_projection_id or ""),
                    }
                    missing_source_fields = set(expected_source_fields) - fields
                    if missing_source_fields:
                        raise ValueError(
                            "source provenance columns are missing: "
                            + ", ".join(sorted(missing_source_fields))
                        )
                    source_rows = pq.read_table(
                        candidate,
                        columns=sorted(expected_source_fields),
                    ).to_pylist()
                except Exception as error:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                        f"Pinned external AOI mapping artifact {candidate.name} is unreadable.",
                    ) from error
                for field, expected_value in expected_source_fields.items():
                    values = {
                        str(row.get(field) or "")
                        for row in source_rows
                        if str(row.get(field) or "")
                    }
                    if values and values != {expected_value}:
                        raise HeadGazeError(
                            ErrorCode.STATISTICS_VALIDATION_STALE,
                            f"Pinned external AOI mapping artifact {candidate.name} has mismatched '{field}'.",
                        )
            if snapshot.mapping_review_data_hash:
                digest = self._sha256_file(masks_path)
                if digest != snapshot.mapping_review_data_hash:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_VALIDATION_STALE,
                        "The reviewed external AOI mapping changed after the recipe was validated.",
                    )
            return
        event_paths = (
            recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet",
            recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet",
        )
        if not any(path.exists() for path in event_paths):
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                f"Pinned Event artifacts are missing for run '{snapshot.event_run_id}'.",
            )
        masks_path = self._mapping_artifact_file(project_id, snapshot, "masks.parquet")
        mapped_artifact_path = masks_path
        if not mapped_artifact_path.exists():
            mapped_artifact_path = self._mapping_artifact_file(
                project_id,
                snapshot,
                "track_state.parquet",
            )
        if mapped_artifact_path.exists() and snapshot.mapping_review_data_hash:
            digest = hashlib.sha256(mapped_artifact_path.read_bytes()).hexdigest()
            if digest != snapshot.mapping_review_data_hash:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_VALIDATION_STALE,
                    "The reviewed AOI mapping artifact changed after the recipe was validated.",
                )
        if snapshot.mapping_effective_snapshot_hash:
            effective_mapping = self._load_effective_mapping(project_id, snapshot)
            if effective_mapping is None:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "The pinned EffectiveMappingSnapshot resolver is unavailable.",
                )
            _frame_assignments, effective_hash = effective_mapping
            if effective_hash != snapshot.mapping_effective_snapshot_hash:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_VALIDATION_STALE,
                    "The effective AOI mapping snapshot changed after the recipe was validated.",
                )
    def _mapping_artifact_file(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        filename: str,
    ) -> Path:
        recording_dir = self.store.filesystem_store.recording_path(
            project_id, snapshot.recording_id
        )
        external = str(snapshot.analysis_source_id or "original_scene") != "original_scene"
        # External AOI artifacts are immutable source-version outputs.  Never
        # fall back to the legacy flat mapping files: doing so would silently
        # project scene-camera masks onto action-camera frames after a source
        # switch.  Callers that need a diagnostic for a missing explicit
        # artifact still receive its safely resolved candidate path below.
        if external and not snapshot.mapping_artifact_ref:
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                "External Statistics requires an explicit source-specific AOI mapping artifact.",
            )
        if snapshot.mapping_artifact_ref:
            candidate = (recording_dir / snapshot.mapping_artifact_ref / filename).resolve()
            try:
                candidate.relative_to(recording_dir.resolve())
            except ValueError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Pinned mapping artifact escapes the recording directory.",
                ) from error
            if candidate.exists():
                return candidate
            if external:
                return candidate
        return recording_dir / "derived" / "aoi" / filename

    def _load_effective_mapping(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> tuple[Mapping[int, Iterable[str]], str] | None:
        if self._effective_mapping_loader is None:
            return None
        return self._effective_mapping_loader(project_id, snapshot)

    def _load_effective_fixation_aoi_assignments(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> Mapping[str, str | None] | None:
        if self._effective_fixation_aoi_loader is None:
            return None
        return self._effective_fixation_aoi_loader(project_id, snapshot)

    def _attach_effective_fixation_aoi_assignments(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        source_rows: list[dict[str, Any]],
    ) -> None:
        """Annotate frame-expanded rows from the immutable fixation table.

        The returned tuple is aligned with ``event_ids`` for convenience in
        the section-first aggregators.  It is computed from the pinned
        Review snapshot, so each source event keeps one effective AOI across
        every frame row that happens to contain it.
        """
        assignments = self._load_effective_fixation_aoi_assignments(
            project_id, snapshot
        )
        if assignments is None:
            return
        for row in source_rows:
            event_ids = self._ids(row, "event_ids", "event_id")
            event_types = tuple(row.get("event_types") or ())
            transfer_id = str(
                row.get("transfer_fixation_id") or row.get("fixation_id") or ""
            ).strip()
            gaze_valid = bool(row.get("gaze_valid", True))
            if event_ids:
                row["event_aoi_ids"] = tuple(
                    (
                        (
                            assignments.get(event_id, assignments.get(transfer_id))
                            or ("Outside_AOI" if gaze_valid else None)
                        )
                        if index < len(event_types)
                        and str(event_types[index] or "").casefold() == "fixation"
                        else None
                    )
                    for index, event_id in enumerate(event_ids)
                )
            elif transfer_id:
                row["event_aoi_ids"] = (
                    assignments.get(transfer_id) or ("Outside_AOI" if gaze_valid else None),
                )
            else:
                row["event_aoi_ids"] = ()
            row["event_aoi_assignment_source"] = "PINNED_EFFECTIVE_FIXATION"

    def _load_v2_section_revision(self, project_id: str, snapshot: RecordingSourceSnapshot):
        """Read the pinned immutable Epoch V2 section revision (read-only)."""

        revision_id = str(getattr(snapshot, "epoch_v2_revision_id", "") or "")
        if not revision_id:
            return None
        store = self._epoch_store
        if store is None:
            from headgaze_v01.infrastructure.epoch_store import EpochStore

            store = EpochStore(self.store.filesystem_store)
            self._epoch_store = store
        try:
            return store.load_section_revision(
                project_id,
                snapshot.recording_id,
                revision_id,
                str(
                    getattr(snapshot, "analysis_source_id", "original_scene")
                    or "original_scene"
                ),
            )
        except HeadGazeError as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                f"The pinned Epoch V2 section revision is unavailable: {error.message}",
            ) from error

    def _apply_v2_section_membership(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        source_rows: list[dict[str, Any]],
    ):
        """Tag loaded rows with immutable V2 section identity before normalization.

        Frame rows join their section by the section's inclusive frame range
        (Epoch V2 sections are frame-defined and mutually non-overlapping).
        Fixation counts use MAX_OVERLAP time membership so every fixation
        belongs to exactly one section with a stable tie-break; rows carry
        ``fixation_section_pairs`` for the section-first aggregation.  A
        snapshot without a V2 pin receives no Epoch condition membership;
        legacy V1 labels are not mapped into statistical conditions.
        """

        revision = self._load_v2_section_revision(project_id, snapshot)
        if revision is None:
            return None
        raw_revision_status = getattr(revision, "status", "")
        if str(getattr(raw_revision_status, "value", raw_revision_status) or "").upper() != "FINALIZED":
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "The pinned Epoch V2 revision is not FINALIZED; finalize the sections on the Epoch page before materializing.",
            )
        used_condition_ids = {
            str(section.condition_id) for section in revision.sections
        }
        conditions_by_id = {
            str(condition.condition_id): condition
            for condition in revision.conditions
            if str(condition.condition_id) in used_condition_ids
        }
        legacy_condition_ids = tuple(dict.fromkeys(
            str(section.condition_id)
            for section in revision.sections
            if len(tuple(
                getattr(conditions_by_id.get(str(section.condition_id)), "assignments", ()) or ()
            )) != 1
        ))
        if legacy_condition_ids:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "EPOCH_RESELECTION_REQUIRED: pinned Epoch sections contain multiple or missing Factor-Level assignments ("
                + ", ".join(legacy_condition_ids)
                + "). Preserve the old revision and explicitly reselect one Factor and one Level for each marked interval before materializing.",
            )
        sections = tuple(
            SectionSpan(
                section_id=str(section.section_id),
                condition_id=str(section.condition_id),
                start_frame_idx=int(section.start_frame_idx),
                end_frame_idx=int(section.end_frame_idx),
                start_time_us=section.start_time_us,
                end_time_exclusive_us=section.end_time_exclusive_us,
                time_quality=str(
                    getattr(section.time_quality, "value", section.time_quality) or ""
                ),
            )
            for section in revision.sections
        )
        # Fixation intervals come from the already-loaded rows so membership
        # never re-reads artifacts and never invents events.
        intervals: dict[str, tuple[int, int]] = {}
        interval_types: dict[str, str] = {}
        for row in source_rows:
            event_ids = self._ids(row, "event_ids", "event_id")
            event_types = tuple(row.get("event_types") or ())
            event_type_by_id = {
                str(event_id): str(event_types[index] or "").casefold()
                for index, event_id in enumerate(event_ids)
                if index < len(event_types)
            }
            for interval in tuple(row.get("event_intervals_us") or ()):
                if len(tuple(interval)) < 3:
                    continue
                event_id, onset, offset = tuple(interval)[:3]
                identity = str(event_id)
                event_type = event_type_by_id.get(identity, "").casefold()
                span = (int(onset or 0), int(offset or 0))
                if not identity or span[1] <= span[0]:
                    continue
                previous = intervals.get(identity)
                intervals[identity] = (
                    min(previous[0], span[0]) if previous else span[0],
                    max(previous[1], span[1]) if previous else span[1],
                )
                interval_types[identity] = event_type
        fixations = tuple(
            FixationSpan(event_id=event_id, onset_us=onset, offset_us=offset)
            for event_id, (onset, offset) in sorted(intervals.items())
        )
        assignments = assign_fixations_to_sections(fixations, sections)
        assignment_by_event = {item.event_id: item for item in assignments}
        # Keep the revision itself immutable. Statistics derives an effective
        # interval per section by extending the saved window to the complete
        # bounds of every MAX_OVERLAP-assigned fixation/saccade event.
        effective_intervals = {
            section.section_id: (
                int(section.start_time_us),
                int(section.end_time_exclusive_us),
            )
            for section in sections
            if section.time_resolved
        }
        for event_id, assignment in assignment_by_event.items():
            if not assignment.section_id:
                continue
            onset, offset = intervals[event_id]
            previous = effective_intervals.get(assignment.section_id)
            if previous is not None:
                effective_intervals[assignment.section_id] = (
                    min(previous[0], onset),
                    max(previous[1], offset),
                )
        condition_assignments = {
            str(condition.condition_id): tuple(
                (str(item.factor_id), str(item.level_id))
                for item in condition.assignments
            )
            for condition in revision.conditions
            if str(condition.condition_id) in used_condition_ids
        }
        section_counts: dict[str, int] = defaultdict(int)
        for section in sections:
            section_counts[str(section.condition_id)] += 1
        for row in source_rows:
            frame_idx = row.get("frame_idx")
            if frame_idx is None:
                continue
            section = resolve_frame_section(int(frame_idx), sections)
            if section is None:
                continue
            row["section_id"] = section.section_id
            row["section_condition_id"] = section.condition_id
            row["section_factor_assignments"] = condition_assignments.get(
                section.condition_id, ()
            )
            row["section_interval_us"] = (
                effective_intervals.get(
                    section.section_id,
                    (section.start_time_us, section.end_time_exclusive_us),
                )
            )
            row["section_start_time_us"] = section.start_time_us
            row["section_end_exclusive_time_us"] = section.end_time_exclusive_us
            event_pairs = []
            fixation_pairs = []
            for event_id in row.get("event_ids") or ():
                assignment = assignment_by_event.get(str(event_id))
                if assignment is not None and assignment.section_id:
                    pair = (
                        (str(event_id), assignment.section_id, assignment.overlap_us)
                    )
                    event_pairs.append(pair)
                    if interval_types.get(str(event_id)) in {"fixation", "saccade"}:
                        fixation_pairs.append(pair)
            if event_pairs:
                row["event_section_pairs"] = tuple(event_pairs)
            if fixation_pairs:
                row["fixation_section_pairs"] = tuple(fixation_pairs)
        return {
            "revision_id": revision.epoch_revision_id,
            "design_revision_id": revision.design_revision_id,
            "assigned_fixations": sum(
                1 for item in assignments
                if item.section_id and interval_types.get(item.event_id) == "fixation"
            ),
            "unassigned_fixations": sum(
                1 for item in assignments
                if item.reason and interval_types.get(item.event_id) == "fixation"
            ),
            "assigned_saccades": sum(
                1 for item in assignments
                if item.section_id and interval_types.get(item.event_id) == "saccade"
            ),
            "unassigned_saccades": sum(
                1 for item in assignments
                if item.reason and interval_types.get(item.event_id) == "saccade"
            ),
            "condition_assignments": condition_assignments,
            "condition_names": {
                str(condition.condition_id): str(condition.display_name or condition.condition_id)
                for condition in revision.conditions
                if str(condition.condition_id) in used_condition_ids
            },
            "condition_section_counts": dict(section_counts),
        }

    def _apply_validity_policy(
        self,
        summaries: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> list[dict[str, Any]]:
        """Apply the recipe's explicit cell-level gaze validity threshold.

        The Page9 control is intentionally a dataset policy rather than a
        hidden replacement of invalid values.  A cell below the configured
        threshold is retained for audit and Long-schema shape, but selected
        metric values become ``EXCLUDED`` with an actionable reason.  This
        preserves the distinction between a measured zero and a cell that
        should not contribute to a downstream analysis.
        """

        raw_threshold = recipe.filters.get("min_valid_gaze_ratio")
        if raw_threshold in (None, ""):
            return summaries
        try:
            threshold = float(raw_threshold)
        except (TypeError, ValueError) as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "min_valid_gaze_ratio must be a number between 0 and 1.",
            ) from error
        if not 0.0 <= threshold <= 1.0:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "min_valid_gaze_ratio must be a number between 0 and 1.",
            )
        if threshold == 0.0:
            return summaries
        selected_metrics = self.compiler.selected_metrics(recipe.feature_ids)
        output: list[dict[str, Any]] = []
        for original in summaries:
            summary = dict(original)
            coverage = summary.get("coverage_ratio")
            try:
                below_threshold = coverage is not None and float(coverage) < threshold
            except (TypeError, ValueError):
                below_threshold = True
            if below_threshold:
                summary["exclusion_reason"] = "VALIDITY_BELOW_THRESHOLD"
                summary["excluded_count"] = max(
                    1,
                    int(summary.get("excluded_count", 0) or 0),
                )
                for descriptor in selected_metrics:
                    summary[descriptor.source_field] = None
            output.append(summary)
        return output

    @staticmethod
    def _recipe_includes_recording(recipe: StatisticsDatasetRecipe) -> bool:
        """Resolve the identity role from the recipe contract, then legacy dims.

        A recipe that states its row identity is authoritative: the default
        recording-wide table must not silently fall back to participant-level
        merging just because a legacy ``dimensions`` list is also present.
        """

        row_identity = str(getattr(recipe, "row_identity", "") or "").strip().upper()
        if row_identity:
            return row_identity in {
                "RECORDING_WIDE", "RECORDING_FACTOR", "RECORDING_AOI_FACTOR"
            }
        # Empty dimensions are legacy recipes created before Page9 exposed an
        # explicit analysis unit; retain their recording-level semantics.
        dimensions = tuple(getattr(recipe, "dimensions", ()) or ())
        if not dimensions:
            return True
        names = {
            str(item).split(":", 1)[0].strip().casefold()
            for item in dimensions
            if str(item).strip()
        }
        return "recording" in names

    @staticmethod
    def _recipe_includes_session(recipe: StatisticsDatasetRecipe) -> bool:
        """Return whether session is an explicit canonical identity role."""

        dimensions = tuple(getattr(recipe, "dimensions", ()) or ())
        if not dimensions:
            return False
        names = {
            str(item).split(":", 1)[0].strip().casefold()
            for item in dimensions
            if str(item).strip()
        }
        return "session" in names

    @staticmethod
    def _recipe_has_aoi_dimension(recipe: StatisticsDatasetRecipe) -> bool:
        explicit = str(getattr(recipe, "aoi_scope", "") or "").strip().upper()
        if explicit in {"SELECTED_AOI", "EFFECTIVE_FIXATION_AOI"}:
            return True
        dimensions = tuple(getattr(recipe, "dimensions", ()) or ())
        return any(
            str(item).split(":", 1)[0].strip().casefold() in {"aoi", "area", "region"}
            for item in dimensions
            if str(item).strip()
        )

    @staticmethod
    def _recipe_requires_aoi_metrics(recipe: StatisticsDatasetRecipe) -> bool:
        """Whether a selected measure needs AOI attribution evidence."""

        return any(
            descriptor.output_kind == "scalar"
            and "aoi_membership" in descriptor.required_features
            for descriptor in DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        )

    @staticmethod
    def _recipe_selects_rtgct(recipe: StatisticsDatasetRecipe) -> bool:
        return "aoi_radial_transition_graph" in {
            str(item).strip() for item in tuple(getattr(recipe, "feature_ids", ()) or ())
        }

    @classmethod
    def _recipe_needs_effective_fixation_assignments(
        cls, recipe: StatisticsDatasetRecipe
    ) -> bool:
        return (
            cls._recipe_has_aoi_dimension(recipe)
            or cls._recipe_requires_aoi_metrics(recipe)
            or cls._recipe_selects_rtgct(recipe)
        )

    def _has_pinned_effective_fixation_assignment(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> bool:
        """Verify that this source resolves an immutable effective fixation map."""
        if (
            self._effective_fixation_aoi_loader is None
            or str(snapshot.mapping_status or "").strip().upper() != "VERIFIED"
            or not str(snapshot.mapping_version_id or "").strip()
            or not str(snapshot.mapping_verification_id or "").strip()
            or not str(snapshot.mapping_review_data_hash or "").strip()
            or (
                snapshot.mapping_review_enabled
                and (
                    str(snapshot.mapping_version_status or "").strip().upper() != "APPROVED"
                    or not snapshot.mapping_approved_for_statistics
                )
            )
        ):
            return False
        try:
            assignments = self._load_effective_fixation_aoi_assignments(
                project_id, snapshot
            )
        except Exception:
            return False
        return bool(
            isinstance(assignments, Mapping)
            and any(str(aoi_id or "").strip() for aoi_id in assignments.values())
        )

    @staticmethod
    def _recipe_has_aoi_scope(recipe: StatisticsDatasetRecipe) -> bool:
        """Return whether missing AOI IDs carry analysis meaning.

        Global quality/event measures legitimately have no AOI column.  Only
        an explicit AOI scope, legacy AOI identity dimension, or an
        AOI-dependent measure makes an empty/UNMAPPED AOI an audit finding and
        a row eligible for the unmapped-observations side table.
        """

        explicit = str(getattr(recipe, "aoi_scope", "") or "").strip().upper()
        if explicit == "SELECTED_AOI":
            return True
        if explicit == "WHOLE_CONDITION":
            # The user's explicit row grain wins over source capabilities: a
            # source that carries an AOI mapping must not split whole-condition
            # rows by AOI.
            return StatisticsService._recipe_has_aoi_dimension(recipe) or (
                StatisticsService._recipe_requires_aoi_metrics(recipe)
            )
        if any(
            str(getattr(s, "analysis_source_id", "") or "original_scene") != "original_scene"
            and getattr(s, "mapping_artifact_ref", None)
            for s in getattr(recipe, "source_snapshots", ()) or ()
        ):
            return True
        if explicit == "WHOLE_CONDITION":
            # An explicitly selected AOI row grain remains AOI-dependent even
            # when its measures do not require AOI membership themselves.
            return StatisticsService._recipe_has_aoi_dimension(recipe) or (
                StatisticsService._recipe_requires_aoi_metrics(recipe)
            )
        return StatisticsService._recipe_has_aoi_dimension(recipe) or StatisticsService._recipe_requires_aoi_metrics(recipe)

    @staticmethod
    def _recipe_retains_effective_fixation_unmapped(
        recipe: StatisticsDatasetRecipe,
    ) -> bool:
        """Whether the new fixation-AOI grain keeps unmapped rows primary."""

        return (
            str(getattr(recipe, "aoi_scope", "") or "").strip().upper()
            == "EFFECTIVE_FIXATION_AOI"
        )

    @staticmethod
    def _is_unmapped_aoi(row: Mapping[str, Any]) -> bool:
        return str(row.get("aoi_id") or "").strip().casefold() in {
            "", "unmapped", "n/a", "na", "none",
        }

    @classmethod
    def _exclude_per_metric_unmapped_row(
        cls,
        recipe: StatisticsDatasetRecipe,
        row: Mapping[str, Any],
        metric_id: str,
    ) -> bool:
        """Exclude AOI audit cells while retaining condition-wide edge tables."""

        if metric_id in {"aoi_transition_count", "aoi_transition_probability"}:
            return False
        return (
            cls._recipe_has_aoi_dimension(recipe)
            and not cls._recipe_retains_effective_fixation_unmapped(recipe)
            and cls._is_unmapped_aoi(row)
            and str(row.get("missing_reason") or "").upper()
            not in {"NO_SECTION", "NOT_ANNOTATED"}
        )

    @staticmethod
    def _is_structural_missing_cell(row: Mapping[str, Any]) -> bool:
        """Keep V2 condition-grid rows visible even when AOI is unset.

        ``no_section`` and ``missing`` rows are generated from the finalized
        factor/level catalog.  They are structural evidence that a condition
        was defined but had no usable interval/observations for a recording;
        they must remain in analysis-ready and wide exports.  Other
        ``UNMAPPED`` rows are observation-level QC records and continue to be
        filtered from the public AOI projection.
        """

        return str(row.get("cell_status") or "").strip().casefold() in {
            "no_section", "missing",
        }

    def _recipe_target_aois(
        self,
        recipe: StatisticsDatasetRecipe,
        rows: list[dict[str, Any]],
    ) -> list[str]:
        target_aois: list[str] = []
        if getattr(recipe, "selected_aoi_ids", None):
            for aoi_id in recipe.selected_aoi_ids:
                clean = str(aoi_id).strip()
                if clean and clean not in target_aois:
                    target_aois.append(clean)
        else:
            project_aois = self._load_aoi_display_names(recipe.project_id)
            for aoi_id in project_aois:
                clean = str(aoi_id).strip()
                if clean and clean not in target_aois:
                    target_aois.append(clean)
            for row in rows:
                clean = str(row.get("aoi_id") or "").strip()
                if (
                    clean
                    and clean.casefold() not in {"unmapped", "outside_aoi", "n/a", "na", "none"}
                    and clean not in target_aois
                ):
                    target_aois.append(clean)
        if "Outside_AOI" not in target_aois:
            target_aois.append("Outside_AOI")
        return target_aois

    _AOI_SCOPED_ZERO_HIT_METRICS = frozenset({
        "fixation_count",
        "n_fixations",
        "aoi_dwell_time_ms",
        "aoi_dwell_proportion",
        "aoi_entry_count",
        "aoi_transition_count",
        "aoi_transition_probability",
        "aoi_transition_edges",
        "first_fixation_latency_ms",
        "fixation_rate_hz",
        "fixation_duration_mean_ms",
        "fixation_duration_median_ms",
        "fixation_duration_sd_ms",
    })
    _AOI_SCOPED_ZERO_HIT_SUFFIXES = (
        "_status",
        "_missing_reason",
        "_numerator_value",
        "_denominator_value",
        "_sample_count",
    )

    @classmethod
    def _is_aoi_scoped_zero_hit_field(cls, key: str) -> bool:
        if key in cls._AOI_SCOPED_ZERO_HIT_METRICS:
            return True
        return any(
            key.endswith(suffix) and key[: -len(suffix)] in cls._AOI_SCOPED_ZERO_HIT_METRICS
            for suffix in cls._AOI_SCOPED_ZERO_HIT_SUFFIXES
        )

    @staticmethod
    def _positive_number_or_none(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) and number > 0 else None

    @staticmethod
    def _set_zero_hit_metric(
        cell: dict[str, Any],
        metric_id: str,
        value: Any,
        status: str,
        *,
        reason: str | None = None,
        numerator: Any = None,
        denominator: Any = None,
        sample_count: Any = None,
    ) -> None:
        cell[metric_id] = value
        cell[f"{metric_id}_status"] = status
        cell[f"{metric_id}_missing_reason"] = reason
        if numerator is not None:
            cell[f"{metric_id}_numerator_value"] = numerator
        if denominator is not None:
            cell[f"{metric_id}_denominator_value"] = denominator
        if sample_count is not None:
            cell[f"{metric_id}_sample_count"] = sample_count

    @classmethod
    def _ensure_zero_hit_aoi_cells(
        cls,
        cell_summaries: list[dict[str, Any]],
        *,
        recipe: StatisticsDatasetRecipe,
        target_aois: Sequence[str],
    ) -> list[dict[str, Any]]:
        """Ensure every actually observed condition has an analysis cell for every target AOI.

        Zero-hit cells preserve experimental balance (e.g. RM-ANOVA cell completeness):
        - fixation_count = 0
        - aoi_dwell_time_ms = 0.0
        - aoi_dwell_proportion = 0.0
        - aoi_entry_count = 0
        - mean, median, sd as NOT_APPLICABLE
        """
        output = [dict(item) for item in cell_summaries]
        include_recording = cls._recipe_includes_recording(recipe)
        existing: set[tuple[str, str, str]] = set()
        observed_conditions: dict[tuple[str, str], dict[str, Any]] = {}

        for item in output:
            rec_id = str(item.get("recording_id") or "") if include_recording else str(item.get("participant_id") or "")
            cond_id = str(item.get("section_condition_id") or item.get("condition_id") or item.get("epoch_label_id") or "")
            aoi_id = str(item.get("aoi_id") or "")
            existing.add((rec_id, cond_id, aoi_id))
            status = str(item.get("cell_status") or "").strip().lower()
            if status == "observed" and (rec_id, cond_id) not in observed_conditions:
                observed_conditions[(rec_id, cond_id)] = item

        for (rec_id, cond_id), proto in observed_conditions.items():
            for aoi in target_aois:
                if (rec_id, cond_id, aoi) not in existing:
                    # Start from the condition-level facts only. AOI-scoped
                    # fields of the proto belong to a DIFFERENT AOI and must
                    # not leak into this zero cell.
                    zero_cell = {
                        key: value
                        for key, value in proto.items()
                        if not cls._is_aoi_scoped_zero_hit_field(key)
                    }
                    zero_cell["aoi_id"] = aoi
                    zero_cell["aoi_assignment_status"] = "ASSIGNED"
                    zero_cell["aoi_missing_reason"] = None
                    zero_cell["cell_id"] = f"{cond_id}|{aoi}"
                    zero_cell["cell_status"] = "observed"
                    zero_cell["n_fixations"] = 0
                    zero_cell["aoi_transition_edges"] = []
                    # Counts: real zeros for this AOI.
                    cls._set_zero_hit_metric(zero_cell, "fixation_count", 0, "OBSERVED", numerator=0, sample_count=0)
                    cls._set_zero_hit_metric(zero_cell, "aoi_dwell_time_ms", 0.0, "OBSERVED", numerator=0.0, sample_count=0)
                    cls._set_zero_hit_metric(zero_cell, "aoi_entry_count", 0, "OBSERVED", numerator=0, sample_count=0)
                    cls._set_zero_hit_metric(zero_cell, "aoi_transition_count", 0, "OBSERVED", numerator=0, sample_count=0)
                    # Dwell proportion is only a real 0 when the condition has
                    # mapped fixation dwell to take a share of.
                    dwell_denominator = cls._positive_number_or_none(
                        proto.get("aoi_dwell_proportion_denominator_value")
                    )
                    if dwell_denominator is not None:
                        cls._set_zero_hit_metric(
                            zero_cell, "aoi_dwell_proportion", 0.0, "OBSERVED",
                            numerator=0.0, denominator=dwell_denominator, sample_count=0,
                        )
                    else:
                        cls._set_zero_hit_metric(
                            zero_cell, "aoi_dwell_proportion", None, "NOT_APPLICABLE",
                            reason="NO_MAPPED_FIXATION_DWELL",
                        )
                    # Fixation rate is a real 0 over the condition's represented
                    # seconds when that denominator is known.
                    rate_denominator = cls._positive_number_or_none(
                        proto.get("fixation_rate_hz_denominator_value")
                    )
                    if rate_denominator is not None:
                        cls._set_zero_hit_metric(
                            zero_cell, "fixation_rate_hz", 0.0, "OBSERVED",
                            numerator=0, denominator=rate_denominator, sample_count=0,
                        )
                    else:
                        cls._set_zero_hit_metric(
                            zero_cell, "fixation_rate_hz", None, "MISSING",
                            reason="ZERO_EPOCH_DURATION",
                        )
                    # Latency and duration statistics have no fixation to
                    # describe, so they are not applicable rather than zero.
                    cls._set_zero_hit_metric(
                        zero_cell, "first_fixation_latency_ms", None, "NOT_APPLICABLE",
                        reason="NO_POST_ONSET_FIXATION",
                    )
                    for duration_metric in (
                        "fixation_duration_mean_ms",
                        "fixation_duration_median_ms",
                        "fixation_duration_sd_ms",
                    ):
                        cls._set_zero_hit_metric(
                            zero_cell, duration_metric, None, "NOT_APPLICABLE",
                            reason="NO_FIXATION",
                        )
                    cls._set_zero_hit_metric(
                        zero_cell, "aoi_transition_probability", None, "NOT_APPLICABLE",
                        reason="NO_OUTGOING_TRANSITION",
                    )
                    output.append(zero_cell)
                    existing.add((rec_id, cond_id, aoi))
        return output

    @classmethod
    def _ensure_v2_condition_cells(
        cls,
        summaries: Iterable[Mapping[str, Any]],
        *,
        recipe: StatisticsDatasetRecipe,
        snapshots: Iterable[RecordingSourceSnapshot],
        v2_memberships: Mapping[str, Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Add explicit missing cells for V2 conditions without inventing zeros.

        ``aggregate_condition_sections`` naturally emits observed sections. A
        recording can still be valid while having no section for one of the
        project design's conditions. The full Factor-Level pair catalog is required
        for a stable CSV schema, so add a structural row with ``no_section``
        status and null metric values.  This keeps the condition/factor/level
        visible while preserving the distinction between missing data and a
        measured zero.

        An explicit ``ALL_DESIGN_COMBINATIONS`` request is filled from the
        recipe's pinned design, so a Factor-Level pair a recording never annotated
        still gets its structural cell (marked ``NOT_ANNOTATED``) instead of
        silently shrinking the column set.
        """

        output = [dict(item) for item in tuple(summaries or ())]
        if not v2_memberships:
            return output
        include_recording = cls._recipe_includes_recording(recipe)
        include_aoi = cls._recipe_has_aoi_scope(recipe)
        full_design_scope = (
            str(getattr(recipe, "condition_scope", "") or "").strip().upper()
            == "ALL_DESIGN_COMBINATIONS"
        )
        design_combinations = (
            cls._design_condition_combinations(recipe)
            if full_design_scope
            else ()
        )
        existing: set[tuple[str, str]] = set()
        for item in output:
            condition_id = str(
                item.get("section_condition_id")
                or item.get("condition_id")
                or item.get("epoch_label_id")
                or ""
            ).strip()
            if not condition_id:
                continue
            identity = (
                str(item.get("recording_id") or "").strip()
                if include_recording
                else str(item.get("participant_id") or "").strip()
            )
            existing.add((identity, condition_id))

        selected_condition_ids = (
            set()
            if full_design_scope
            else {
                str(item).strip()
                for item in tuple(getattr(recipe, "epoch_condition_ids", ()) or ())
                if str(item).strip()
            }
        )
        snapshot_by_recording = {
            str(snapshot.recording_id): snapshot
            for snapshot in tuple(snapshots or ())
        }
        for recording_id, membership in dict(v2_memberships).items():
            snapshot = snapshot_by_recording.get(str(recording_id))
            if snapshot is None:
                continue
            assignments_by_condition = {
                str(condition_id): tuple(assignments or ())
                for condition_id, assignments in dict(
                    membership.get("condition_assignments") or {}
                ).items()
            }
            legacy_condition_ids = tuple(
                condition_id
                for condition_id, assignments in assignments_by_condition.items()
                if len(assignments) != 1
            )
            if legacy_condition_ids:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_RECIPE_INVALID,
                    "EPOCH_RESELECTION_REQUIRED: condition catalog contains legacy assignments that are not a single Factor-Level pair.",
                )
            section_counts = {
                str(condition_id): int(count or 0)
                for condition_id, count in dict(
                    membership.get("condition_section_counts") or {}
                ).items()
            }
            condition_names = {
                str(condition_id): str(name or condition_id)
                for condition_id, name in dict(
                    membership.get("condition_names") or {}
                ).items()
            }
            persisted_identities = {
                frozenset((str(factor), str(level)) for factor, level in tuple(assignments or ()))
                for assignments in assignments_by_condition.values()
            }
            identity = (
                str(snapshot.recording_id)
                if include_recording
                else str(snapshot.participant_id or "")
            )
            for condition_id, assignments in assignments_by_condition.items():
                if selected_condition_ids and condition_id not in selected_condition_ids:
                    continue
                if (identity, condition_id) in existing:
                    continue
                section_count = section_counts.get(condition_id, 0)
                missing_reason = "NO_SECTION" if section_count == 0 else "NO_VALID_OBSERVATIONS"
                row: dict[str, Any] = {
                    "participant_id": str(snapshot.participant_id or ""),
                    "recording_id": str(snapshot.recording_id) if include_recording else None,
                    "session_id": None,
                    "epoch_label_id": condition_id,
                    "condition_id": condition_id,
                    "epoch_identity_kind": "v2_condition",
                    "aoi_id": "UNMAPPED" if include_aoi else None,
                    "cell_id": (
                        f"{condition_id}|UNMAPPED" if include_aoi else f"{condition_id}|"
                    ),
                    "section_count": section_count,
                    "condition_display_name": condition_names.get(condition_id, condition_id),
                    "cell_status": "no_section" if section_count == 0 else "missing",
                    "cell_status_reason": missing_reason,
                    "missing_reason": missing_reason,
                    "excluded_count": 0,
                }
                for factor_id, level_id in assignments:
                    row[f"factor_{str(factor_id)}"] = str(level_id)
                output.append(row)
                existing.add((identity, condition_id))

            # Factor-Level cells the recording never annotated. They remain
            # explicit structural rows, each with exactly one factor column.
            if selected_condition_ids:
                # An explicit condition selection can only name persisted
                # conditions, so un-annotated design cells are out of scope.
                continue
            for combination in design_combinations:
                combo_identity = frozenset(combination["assignments"])
                if combo_identity in persisted_identities:
                    continue
                condition_id = str(combination["key"])
                if (identity, condition_id) in existing:
                    continue
                row = {
                    "participant_id": str(snapshot.participant_id or ""),
                    "recording_id": str(snapshot.recording_id) if include_recording else None,
                    "session_id": None,
                    "epoch_label_id": condition_id,
                    "condition_id": condition_id,
                    "epoch_identity_kind": "v2_design_condition",
                    "aoi_id": "UNMAPPED" if include_aoi else None,
                    "cell_id": (
                        f"{condition_id}|UNMAPPED" if include_aoi else f"{condition_id}|"
                    ),
                    "section_count": 0,
                    "condition_display_name": str(combination["display_name"]),
                    "cell_status": "no_section",
                    "cell_status_reason": "NOT_ANNOTATED",
                    "missing_reason": "NOT_ANNOTATED",
                    "excluded_count": 0,
                }
                for factor_id, level_id in combination["assignments"]:
                    row[f"factor_{str(factor_id)}"] = str(level_id)
                output.append(row)
                existing.add((identity, condition_id))
        return output

    #: Upper bound for the design grid emitted with one dataset.  Larger
    #: designs stay paginated in the catalog module and report the truncation.
    DESIGN_GRID_LIMIT = 2000

    @staticmethod
    def _design_condition_combinations(
        recipe: StatisticsDatasetRecipe,
    ) -> tuple[dict[str, Any], ...]:
        """Complete active Factor-Level pair catalog of the pinned EPOCH design.

        The design is the immutable factor/level identity the recipe pinned, so
        the catalog does not depend on which recording happens to have sections.
        """

        factors = tuple(
            factor
            for factor in tuple(getattr(recipe, "factor_definitions", ()) or ())
            if str(getattr(factor, "source_kind", "") or "").strip().upper() == "EPOCH"
            and tuple(getattr(factor, "levels", ()) or ())
        )
        if not factors:
            return ()
        page = build_condition_catalog_preview(
            factors,
            (),
            offset=0,
            limit=StatisticsService.DESIGN_GRID_LIMIT,
            max_combinations=StatisticsService.DESIGN_GRID_LIMIT,
        )
        return tuple(
            {
                "key": row.combination_key,
                "assignments": row.assignments,
                "display_name": row.display_name,
            }
            for row in page.rows
        )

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
                "pupil_change_mean_mm": "PUPIL_VALIDITY_UNAVAILABLE",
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
                persisted = dict(row)
                for key in (
                    "event_intervals_us",
                    "fixation_section_pairs",
                    "event_section_pairs",
                ):
                    value = persisted.get(key)
                    if value not in (None, (), []):
                        persisted[key] = json.dumps(
                            value,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                persisted_rows.append(persisted)
            table = pa.Table.from_pylist(persisted_rows)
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
