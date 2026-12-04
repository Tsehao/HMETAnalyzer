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
from headgaze_v01.domain.manifests import ProjectManifest
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.infrastructure.statistics_store import StatisticsStore
from headgaze_v01.application.statistics_parts.recipe_validation import RecipeValidationMixin
from headgaze_v01.application.statistics_parts.source_validation import SourceValidationMixin
from headgaze_v01.application.statistics_parts.materialization import DatasetMaterializationMixin
from headgaze_v01.application.statistics_parts.dataset_readiness import DatasetReadinessMixin
from headgaze_v01.application.statistics_parts.dataset_preview import DatasetPreviewMixin
from headgaze_v01.application.statistics_parts.rtgct_output import RtgctOutputMixin
from headgaze_v01.application.statistics_parts.export_dataset import DatasetExportMixin
from headgaze_v01.application.statistics_parts.export_shaping import ExportShapingMixin
from headgaze_v01.application.statistics_parts.export_tables import ExportTablesMixin
from headgaze_v01.application.statistics_parts.result_bundles import ResultBundleMixin
from headgaze_v01.application.statistics_parts.group_result_rows import GroupResultRowsMixin
from headgaze_v01.application.statistics_parts.source_rows import SourceRowsMixin
from headgaze_v01.application.statistics_parts.artifact_membership import ArtifactMembershipMixin
from headgaze_v01.application.statistics_parts.recipe_rules import RecipeRulesMixin
from headgaze_v01.application.statistics_parts.cell_build import CellBuildMixin
from headgaze_v01.application.statistics_parts.cell_summaries import CellSummariesMixin
from headgaze_v01.application.statistics_parts._shared import (
    ArtifactLoader,
    EXCLUSION_REPORT_FIELDS,
    EffectiveFixationAoiLoader,
    EffectiveMappingLoader,
    METRIC_REGISTRY,
    METRIC_SOURCE_FIELDS,
    METRIC_UNITS,
    QUALITY_REPORT_FIELDS,
    UNMAPPED_OBSERVATION_FIELDS,
    _attach_events_by_time,
    _cohens_d,
    _cohens_d_one_sample,
    _correct_p_values,
    _rank_biserial,
    apply_assignment_policy,
)


class StatisticsService(
    RecipeValidationMixin,
    SourceValidationMixin,
    DatasetMaterializationMixin,
    DatasetReadinessMixin,
    DatasetPreviewMixin,
    RtgctOutputMixin,
    DatasetExportMixin,
    ExportShapingMixin,
    ExportTablesMixin,
    ResultBundleMixin,
    GroupResultRowsMixin,
    SourceRowsMixin,
    ArtifactMembershipMixin,
    RecipeRulesMixin,
    CellBuildMixin,
    CellSummariesMixin,
):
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

    #: One preview read advances row-group batches of at most this many rows, so
    #: a page never materialises the whole artifact.
    PREVIEW_BATCH_ROWS = 2048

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
        recipe_has_aoi_dimension = StatisticsService._recipe_has_aoi_dimension(recipe)
        for raw in source_rows:
            if raw.get("epoch_factor_copy"):
                # Same source row tagged for another Epoch factor.
                continue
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
                                if recipe_has_aoi_dimension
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
