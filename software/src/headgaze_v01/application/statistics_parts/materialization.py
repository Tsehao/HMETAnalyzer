"""Dataset materialization: builds and persists the dataset from validated recipe and sources.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
import json
from collections import defaultdict
from typing import Any
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.application.statistics_models import RecipeValidationStatus, StatisticsDataset, StatisticsDatasetRecipe
from headgaze_v01.application.statistics_aggregation import aggregate_condition_sections
from headgaze_v01.application.statistics_rtgct import GRAPH_SCHEMA_VERSION as RTGCT_GRAPH_SCHEMA_VERSION, build_rtgct_graph_specs
from headgaze_v01.application.statistics_parts._shared import (
    EXCLUSION_REPORT_FIELDS,
    QUALITY_REPORT_FIELDS,
    UNMAPPED_OBSERVATION_FIELDS,
)


class DatasetMaterializationMixin:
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
                        "selected_source_observation_rows": sum(
                            1 for row in source_rows if not row.get("epoch_factor_copy")
                        ),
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
                                # >1: intervals of several factors, one membership pass each.
                                "epoch_factor_count": v2_membership.get("epoch_factor_count"),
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
                        # Every condition gets a row per AOI (0 when unseen).
                        target_aois=target_aois,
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
