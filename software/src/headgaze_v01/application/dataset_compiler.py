"""Pure dataset-only transformations used by the StatisticsService.

The compiler consumes normalized/cell rows already resolved from pinned V01
artifacts.  It does not open files or run inferential models.  Keeping the
Long conversion here makes the external dataset schema testable without
constructing a project or a Qt application.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
import re
from typing import Any

from headgaze_v01.application.statistics_registry import (
    MetricCalculationContext,
    MetricDefinition,
    MetricRegistry,
    evaluate_metric_output_hook,
    metric_output_hook,
)


LEGACY_FEATURE_METRICS: dict[str, tuple[str, ...]] = {
    "fixation": ("fixation_count",),
    "fixations": ("fixation_count",),
    "saccade": ("saccade_count",),
    "aoi_membership": ("aoi_dwell_time_ms",),
    "pupil": ("pupil_mean_mm",),
}


class DatasetCompiler:
    """Convert cell summaries to the stable R1 analysis-long representation."""

    artifact_schema_version = "analysis-dataset/v2"
    # ``analysis_long`` remains available as the immutable v2 compatibility
    # artifact.  Page9's canonical analysis unit is a cell (one row per
    # participant/condition/AOI cell, with measures as columns), so new
    # recipes with explicit dimensions also receive this v3 artifact.
    canonical_artifact_schema_version = "analysis-dataset/v3"

    def __init__(self, registry: MetricRegistry) -> None:
        self.registry = registry

    def selected_metrics(self, feature_ids: Iterable[str]) -> tuple[MetricDefinition, ...]:
        selected: list[MetricDefinition] = []
        seen: set[str] = set()
        for raw_id in feature_ids:
            identifier = str(raw_id).strip()
            ids = (identifier,)
            if self.registry.get(identifier) is None:
                ids = LEGACY_FEATURE_METRICS.get(identifier, ())
            for metric_id in ids:
                if metric_id in seen:
                    continue
                descriptor = self.registry.get(metric_id)
                if (
                    descriptor is None
                    or not descriptor.is_available()
                    or str(getattr(descriptor, "output_kind", "scalar")) != "scalar"
                ):
                    continue
                seen.add(metric_id)
                selected.append(descriptor)
        return tuple(selected)

    def build_analysis_long_rows(
        self,
        *,
        dataset_id: str,
        recipe_id: str,
        recipe_revision_id: str,
        analysis_schema_hash: str,
        feature_ids: Iterable[str],
        cell_summaries: Iterable[Mapping[str, Any]],
        factor_definitions: Iterable[Any] = (),
        source_snapshots: Iterable[Any] = (),
        validity_policy_id: str = "default",
        project_id: str = "",
    ) -> list[dict[str, Any]]:
        metrics = self.selected_metrics(feature_ids)
        rows: list[dict[str, Any]] = []
        # The input can be a generator; materialize once so every output row
        # has the same dynamically discovered factor columns.
        summaries = list(cell_summaries)
        factor_names = sorted({
            key
            for summary in summaries
            for key in summary
            if str(key).startswith("factor_")
        })
        factor_definitions = tuple(factor_definitions)
        snapshots_by_recording = {
            str(getattr(snapshot, "recording_id", "")): snapshot
            for snapshot in source_snapshots
        }
        for summary in summaries:
            recording_id = str(summary.get("recording_id") or "")
            snapshot = snapshots_by_recording.get(recording_id)
            factor_entries = []
            for factor in factor_definitions:
                factor_id = str(getattr(factor, "factor_id", "") or "")
                level_id = summary.get(f"factor_{factor_id}")
                if not factor_id or level_id in (None, ""):
                    continue
                level = next(
                    (
                        item
                        for item in getattr(factor, "levels", ())
                        if str(getattr(item, "level_id", "")) == str(level_id)
                    ),
                    None,
                )
                factor_entries.append(
                    (
                        factor_id,
                        str(level_id),
                        str(getattr(level, "display_name", level_id) or level_id),
                    )
                )
            condition_key = "|".join(
                f"{factor_id}={level_id}" for factor_id, level_id, _name in factor_entries
            ) or "UNMAPPED"
            source_fields = {
                "project_id": summary.get("project_id") or project_id or None,
                "event_run_id": summary.get("event_run_id"),
                "mapping_effective_snapshot_hash": summary.get(
                    "mapping_effective_snapshot_hash"
                ),
                "epoch_revision_id": summary.get("epoch_revision_id"),
                "video_sha256": summary.get("video_sha256"),
            }
            if snapshot is not None:
                source_fields.update(
                    {
                        "event_run_id": snapshot.event_run_id,
                        "mapping_effective_snapshot_hash": snapshot.mapping_effective_snapshot_hash,
                        "epoch_revision_id": snapshot.epoch_revision_id,
                        "video_sha256": snapshot.video_sha256,
                    }
                )
            for descriptor in metrics:
                value = summary.get(descriptor.source_field)
                excluded_count = int(summary.get("excluded_count", 0) or 0)
                hook_status: str | None = None
                hook_reason: str | None = None
                if (
                    str(summary.get("aoi_assignment_status") or "").upper() == "UNMAPPED"
                    and int(summary.get("n_fixations", 0) or 0) == 0
                    and descriptor.metric_id == "fixation_count"
                ):
                    # An UNMAPPED placeholder without a fixation is not an
                    # observed AOI-level zero; retain it as an explicit
                    # missing cell with its assignment reason.
                    value = None
                    hook_status = "MISSING"
                    hook_reason = summary.get("aoi_missing_reason") or "NO_UNMAPPED_FIXATION_EVENT"
                if (
                    not excluded_count
                    and value is None
                    and descriptor.output_hook
                    and metric_output_hook(descriptor.output_hook) is not None
                ):
                    hook_result = evaluate_metric_output_hook(
                        descriptor.output_hook,
                        MetricCalculationContext(
                            metric_id=descriptor.metric_id,
                            source_field=descriptor.source_field,
                            unit=descriptor.unit,
                            cell_summary=summary,
                            project_id=str(source_fields.get("project_id") or ""),
                            recording_id=recording_id,
                            condition_key=condition_key,
                            aoi_id=str(summary.get("aoi_id") or ""),
                        ),
                    )
                    value = hook_result.value
                    hook_status = hook_result.status
                    hook_reason = hook_result.reason
                is_numeric_nan = isinstance(value, float) and not math.isfinite(value)
                explicit_cell_status = str(summary.get("cell_status") or "").strip().lower()
                explicit_metric_status = str(
                    summary.get(f"{descriptor.metric_id}_status") or ""
                ).strip().upper()
                explicit_missing_reason = (
                    hook_reason
                    or str(
                        summary.get(f"{descriptor.metric_id}_missing_reason")
                        or summary.get("missing_reason")
                        or summary.get("cell_status_reason")
                        or ""
                    ).strip()
                    or None
                )
                # The cell summary producer keeps an explicit UNMAPPED cell
                # for frames without an AOI.  AOI metrics are undefined for
                # that cell; retain the row for audit instead of exporting a
                # misleading observed zero.
                aoi_id = str(summary.get("aoi_id") or "").strip().upper()
                not_applicable = (
                    (
                        "aoi_membership" in descriptor.required_features
                        and aoi_id in {"", "UNMAPPED", "N/A", "NA"}
                        and explicit_metric_status != "MISSING"
                    )
                    or explicit_cell_status == "not_applicable"
                    or explicit_metric_status == "NOT_APPLICABLE"
                    or hook_status == "NOT_APPLICABLE"
                )
                if not_applicable:
                    value = None
                    value_status = "NOT_APPLICABLE"
                    missing_reason = explicit_missing_reason or "AOI_NOT_APPLICABLE"
                elif excluded_count and descriptor.analysis_role != "quality":
                    # Validity policy exclusions describe the whole cell and
                    # take precedence over a derived missing-event label.
                    # Keep the cell visible as excluded instead of counting it
                    # as an ordinary missing observation.
                    value = None
                    value_status = "EXCLUDED"
                    missing_reason = "CELL_EXCLUDED"
                elif explicit_metric_status == "MISSING":
                    value = None
                    value_status = "MISSING"
                    missing_reason = explicit_missing_reason or "SOURCE_INPUT_UNAVAILABLE"
                elif hook_status and hook_status != "OBSERVED":
                    value = None
                    value_status = hook_status
                    missing_reason = explicit_missing_reason or hook_status
                elif value is None or is_numeric_nan:
                    value_status = "EXCLUDED" if excluded_count else "MISSING"
                    missing_reason = (
                        "CELL_EXCLUDED"
                        if excluded_count
                        else explicit_missing_reason or "NO_VALID_OBSERVATIONS"
                    )
                else:
                    value_status = "OBSERVED"
                    missing_reason = None
                row: dict[str, Any] = {
                    "dataset_id": dataset_id,
                    "recipe_id": recipe_id,
                    "recipe_revision_id": recipe_revision_id,
                    "analysis_schema_hash": analysis_schema_hash,
                    "participant_id": summary.get("participant_id"),
                "recording_name": (
                    getattr(snapshot, "recording_name", "")
                    if snapshot is not None
                    else summary.get("recording_name")
                ),
                    "recording_id": recording_id or summary.get("recording_id"),
                    "session_id": summary.get("session_id"),
                    **source_fields,
                    "epoch_label_id": summary.get("epoch_label_id"),
                    "aoi_id": summary.get("aoi_id"),
                    "aoi_assignment_status": summary.get("aoi_assignment_status"),
                    "aoi_missing_reason": summary.get("aoi_missing_reason"),
                    "cell_id": summary.get("cell_id"),
                    "condition_key": condition_key,
                    "factor_id": "|".join(item[0] for item in factor_entries) or None,
                    "factor_level_id": "|".join(item[1] for item in factor_entries) or None,
                    "factor_level_name": " | ".join(
                        f"{item[0]}={item[2]}" for item in factor_entries
                    ) or None,
                    "metric_id": descriptor.metric_id,
                    "metric_version": descriptor.version,
                    "calculation_version": (
                        summary.get("metric_calculation_version")
                        or descriptor.producer_version
                    ),
                    "value": value,
                    "unit": descriptor.unit,
                    "value_type": descriptor.value_type,
                    "value_status": value_status,
                    "missing_reason": missing_reason,
                    "denominator_value": self._denominator_value(descriptor, summary),
                    "denominator_unit": descriptor.denominator_semantics,
                    "validity_policy_id": validity_policy_id,
                    "excluded_count": excluded_count,
                    "excluded_reason": summary.get("exclusion_reason")
                    if value_status == "EXCLUDED"
                    else None,
                    "n_frames": summary.get("n_frames"),
                    "n_valid_samples": summary.get("n_valid_samples"),
                    # Keep source QC fields available to the canonical cell
                    # projection even when the user did not select the
                    # corresponding quality metric.
                    "valid_sample_count": summary.get("valid_sample_count"),
                    "coverage_ratio": summary.get("coverage_ratio"),
                    "valid_gaze_duration_ms": summary.get("valid_gaze_duration_ms"),
                    # These aliases are explicit companion QC/context fields
                    # in the canonical cell table.  The historical names are
                    # retained above for v2 readers and audit tooling.
                    "valid_viewing_time_ms": summary.get("valid_viewing_time_ms"),
                    "epoch_duration_ms": summary.get("epoch_duration_ms"),
                    "n_events": summary.get("n_events"),
                    "n_fixations": summary.get("n_fixations"),
                    "n_saccades": summary.get("n_saccades"),
                    "n_blinks": summary.get("n_blinks"),
                }
                for factor_name in factor_names:
                    row[factor_name] = summary.get(factor_name)
                if descriptor.metric_id in {
                    "aoi_transition_count",
                    "aoi_transition_probability",
                }:
                    edges = summary.get("aoi_transition_edges") or ()
                    value_key = (
                        "transition_count"
                        if descriptor.metric_id == "aoi_transition_count"
                        else "transition_probability"
                    )
                    for edge in edges:
                        edge_status = str(
                            edge.get(f"{value_key}_status") or "MISSING"
                        ).upper()
                        edge_row = dict(row)
                        edge_row.update({
                            "aoi_id": None,
                            "from_aoi": edge.get("from_aoi"),
                            "to_aoi": edge.get("to_aoi"),
                            "value": edge.get(value_key) if edge_status == "OBSERVED" else None,
                            "value_status": edge_status,
                            "missing_reason": (
                                None
                                if edge_status == "OBSERVED"
                                else edge.get(f"{value_key}_reason") or edge_status
                            ),
                            "denominator_value": (
                                edge.get("outgoing_transition_count")
                                if descriptor.metric_id == "aoi_transition_probability"
                                else None
                            ),
                        })
                        rows.append(edge_row)
                else:
                    rows.append(row)
        # AOI-grain aggregation repeats the condition-wide edge table once per
        # AOI cell. Keep one directed edge row per condition and factor tuple.
        unique_rows: list[dict[str, Any]] = []
        seen_edges: set[tuple[Any, ...]] = set()
        for row in rows:
            if row.get("metric_id") not in {
                "aoi_transition_count",
                "aoi_transition_probability",
            }:
                unique_rows.append(row)
                continue
            edge_key = (
                row.get("metric_id"), row.get("participant_id"), row.get("session_id"),
                row.get("recording_id"), row.get("epoch_label_id"),
                tuple((name, row.get(name)) for name in factor_names),
                row.get("from_aoi"), row.get("to_aoi"),
            )
            if edge_key in seen_edges:
                continue
            seen_edges.add(edge_key)
            unique_rows.append(row)
        return unique_rows

    def build_analysis_cell_rows(
        self,
        *,
        dataset_id: str,
        recipe_id: str,
        recipe_revision_id: str,
        analysis_schema_hash: str,
        feature_ids: Iterable[str],
        cell_summaries: Iterable[Mapping[str, Any]],
        factor_definitions: Iterable[Any] = (),
        source_snapshots: Iterable[Any] = (),
        validity_policy_id: str = "default",
        project_id: str = "",
        dimensions: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        """Build the canonical one-row-per-analysis-cell representation.

        The v2 Long artifact is intentionally kept as a compatibility view,
        but it is not a safe primary table for external analysis: every
        selected metric repeats the identity columns and a naive join can
        multiply rows.  This method pivots the compiler's *already resolved*
        cell/metric rows without touching source files or changing any metric
        calculations.  A cell therefore has one stable identity and one
        column per selected metric, plus explicit per-metric status columns
        and quality/QC fields.
        """

        summaries = list(cell_summaries)
        factor_definitions = tuple(factor_definitions)
        long_rows = self.build_analysis_long_rows(
            dataset_id=dataset_id,
            recipe_id=recipe_id,
            recipe_revision_id=recipe_revision_id,
            analysis_schema_hash=analysis_schema_hash,
            feature_ids=feature_ids,
            cell_summaries=summaries,
            factor_definitions=factor_definitions,
            source_snapshots=source_snapshots,
            validity_policy_id=validity_policy_id,
            project_id=project_id,
        )
        metrics = self.selected_metrics(feature_ids)
        if not long_rows:
            return []

        dimension_names = {
            str(item).split(":", 1)[0].strip().casefold()
            for item in dimensions
            if str(item).strip()
        }
        include_session = "session" in dimension_names
        include_recording = "recording" in dimension_names

        # ``build_analysis_long_rows`` emits one row per metric for each
        # summary.  Grouping on the analysis-unit identity is deliberately
        # independent of metric_id, preventing a many-to-many join when a
        # consumer reads the canonical table.
        identity_fields = ["participant_id"]
        if include_session:
            identity_fields.append("session_id")
        if include_recording:
            identity_fields.append("recording_id")
            identity_fields.append("recording_name")
        identity_fields.extend(("epoch_label_id", "aoi_id", "cell_id"))
        factor_raw_fields = tuple(
            f"factor_{str(getattr(factor, 'factor_id', '') or '').strip()}"
            for factor in factor_definitions
            if str(getattr(factor, "factor_id", "") or "").strip()
        )
        if not factor_raw_fields:
            factor_raw_fields = tuple(
                sorted(
                    key
                    for row in long_rows
                    for key in row
                    if str(key).startswith("factor_")
                    and str(key) not in {"factor_id", "factor_level_id", "factor_level_name"}
                )
            )
        group_fields = tuple(identity_fields) + tuple(factor_raw_fields)

        grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        # Directed-edge rows carry no AOI of their own (aoi_id is None).  Put
        # them in the cell they came from (same cell_id) instead of letting
        # them form an empty pseudo-cell with a blank AOI; transition
        # measures stay in the long table (see below).
        def is_edge(row: Mapping[str, Any]) -> bool:
            return row.get("from_aoi") is not None or row.get("to_aoi") is not None

        key_by_cell: dict[Any, tuple[Any, ...]] = {}
        for row in long_rows:
            if is_edge(row):
                continue
            key = tuple(row.get(field) for field in group_fields)
            grouped.setdefault(key, []).append(row)
            key_by_cell.setdefault((row.get("participant_id"), row.get("recording_id"), row.get("cell_id")), key)
        for row in long_rows:
            if not is_edge(row):
                continue
            key = key_by_cell.get(
                (row.get("participant_id"), row.get("recording_id"), row.get("cell_id"))
            ) or tuple(row.get(field) for field in group_fields)
            grouped.setdefault(key, []).append(row)

        factor_column_specs = self._factor_column_specs(
            factor_definitions,
            factor_raw_fields,
        )
        metric_ids = tuple(item.metric_id for item in metrics)
        output: list[dict[str, Any]] = []
        aoi_metric_selected = any(
            "aoi_membership" in descriptor.required_features
            for descriptor in metrics
        )
        aoi_dimension_requested = "aoi" in dimension_names
        for key, rows in grouped.items():
            first = rows[0]
            row: dict[str, Any] = {
                field: first.get(field)
                for field in identity_fields
            }
            # These fields remain auditable in the canonical Parquet/CSV
            # artifact, while the factor values below are the independent
            # analysis columns expected by SPSS/JASP/jamovi/R/Python.
            row.update({
                "dataset_id": first.get("dataset_id"),
                "recipe_id": first.get("recipe_id"),
                "recipe_revision_id": first.get("recipe_revision_id"),
                "analysis_schema_hash": first.get("analysis_schema_hash"),
                "project_id": first.get("project_id"),
                "condition_key": first.get("condition_key"),
                "factor_id": first.get("factor_id"),
                "factor_level_id": first.get("factor_level_id"),
                "factor_level_name": first.get("factor_level_name"),
            })
            for raw_field, column_name, factor in factor_column_specs:
                level_id = first.get(raw_field)
                row[column_name] = self._factor_level_value(factor, level_id)

            statuses: list[str] = []
            reasons: list[str] = []
            metric_values: list[Any] = []
            by_metric = {
                str(item.get("metric_id") or ""): item
                for item in rows
                if str(item.get("metric_id") or "")
            }
            for metric_id in metric_ids:
                if metric_id in {
                    "aoi_transition_count",
                    "aoi_transition_probability",
                }:
                    # Directed transitions are a table with from/to columns,
                    # not one scalar per cell. Keep the canonical cell honest;
                    # the full edge rows remain in analysis_long and the
                    # compatible per-metric export.
                    row[metric_id] = None
                    row[f"{metric_id}_status"] = "NOT_APPLICABLE"
                    row[f"{metric_id}_missing_reason"] = "DIRECTED_EDGE_TABLE_USE_FULLY_LONG"
                    statuses.append("NOT_APPLICABLE")
                    reasons.append("DIRECTED_EDGE_TABLE_USE_FULLY_LONG")
                    metric_values.append(None)
                    continue
                metric_row = by_metric.get(metric_id)
                if metric_row is None:
                    row[metric_id] = None
                    row[f"{metric_id}_status"] = "MISSING"
                    row[f"{metric_id}_missing_reason"] = "NO_VALID_OBSERVATIONS"
                    statuses.append("MISSING")
                    reasons.append("NO_VALID_OBSERVATIONS")
                    continue
                status = str(metric_row.get("value_status") or "MISSING")
                row[metric_id] = (
                    metric_row.get("value")
                    if status == "OBSERVED"
                    else None
                )
                row[f"{metric_id}_status"] = status
                row[f"{metric_id}_missing_reason"] = metric_row.get("missing_reason")
                statuses.append(status)
                metric_values.append(row[metric_id])
                reason = metric_row.get("missing_reason")
                if reason:
                    reasons.append(str(reason))

            excluded_count = max(
                int(item.get("excluded_count", 0) or 0)
                for item in rows
            )
            excluded_reasons = tuple(
                dict.fromkeys(
                    str(item.get("excluded_reason") or "")
                    for item in rows
                    if str(item.get("excluded_reason") or "")
                )
            )

            # Quality variables are intentionally separate from selected
            # analysis measures.  They are copied from the resolved cell
            # summary and keep the internal 0..1 ratio semantics.
            row.update({
                "valid_sample_count": (
                    first.get("n_valid_samples")
                    if first.get("n_valid_samples") is not None
                    else first.get("valid_sample_count")
                ),
                "valid_gaze_duration_ms": first.get("valid_gaze_duration_ms"),
                "valid_viewing_time_ms": first.get("valid_viewing_time_ms"),
                "epoch_duration_ms": first.get("epoch_duration_ms"),
                "valid_gaze_ratio": first.get("coverage_ratio"),
                "n_frames": first.get("n_frames"),
                "n_valid_samples": first.get("n_valid_samples"),
                "n_events": first.get("n_events"),
                "n_fixations": first.get("n_fixations"),
                "n_saccades": first.get("n_saccades"),
                "n_blinks": first.get("n_blinks"),
                "excluded_count": excluded_count,
                "excluded_reason": "|".join(excluded_reasons) or None,
                "validity_policy_id": validity_policy_id,
            })
            raw_aoi_id = str(first.get("aoi_id") or "").strip().upper()
            if (
                raw_aoi_id in {"UNMAPPED", "N/A", "NA"}
                and not aoi_metric_selected
                and not aoi_dimension_requested
            ):
                # Overall quality/event measures do not have an AOI level;
                # do not expose the audit sentinel as if it were a normal
                # analysis category.
                row["aoi_id"] = None
            explicit_cell_status = str(first.get("cell_status") or "").strip().casefold()
            row["cell_status"] = (
                explicit_cell_status
                if explicit_cell_status in {"no_section", "missing", "excluded", "not_applicable"}
                else self._cell_status(
                statuses,
                metric_values,
                valid_ratio=first.get("coverage_ratio"),
                excluded_reasons=excluded_reasons,
                    mapping_missing=(
                        raw_aoi_id in {"UNMAPPED", "N/A", "NA"}
                        and aoi_metric_selected
                    ),
                )
            )
            if row["cell_status"] == "mapping_missing":
                reasons.append("AOI_MAPPING_MISSING")
            if explicit_cell_status == "no_section":
                reasons.append("NO_SECTION")
            row["cell_status_reason"] = "|".join(dict.fromkeys(reasons)) or None
            row["aoi_assignment_status"] = first.get("aoi_assignment_status")
            row["aoi_missing_reason"] = first.get("aoi_missing_reason")
            output.append(row)
        return output

    @staticmethod
    def factor_column_name(factor: Any, used: set[str] | None = None) -> str:
        """Return a stable, analysis-friendly column for a factor display name."""

        used = used if used is not None else set()
        display_name = str(getattr(factor, "display_name", "") or "").strip()
        factor_id = str(getattr(factor, "factor_id", "") or "").strip()
        raw = display_name or factor_id or "factor"
        name = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_")
        if not name and factor_id:
            name = re.sub(r"[^A-Za-z0-9_]+", "_", factor_id).strip("_")
        name = name or "factor"
        if name[0].isdigit():
            name = f"factor_{name}"
        candidate = name
        suffix = 2
        while candidate in used:
            candidate = f"{name}_{suffix}"
            suffix += 1
        used.add(candidate)
        return candidate

    @classmethod
    def _factor_column_specs(
        cls,
        factor_definitions: tuple[Any, ...],
        raw_fields: tuple[str, ...],
    ) -> tuple[tuple[str, str, Any], ...]:
        used: set[str] = set()
        specs: list[tuple[str, str, Any]] = []
        by_id = {
            str(getattr(factor, "factor_id", "") or "").strip(): factor
            for factor in factor_definitions
            if str(getattr(factor, "factor_id", "") or "").strip()
        }
        for raw_field in raw_fields:
            factor_id = str(raw_field).removeprefix("factor_")
            factor = by_id.get(factor_id)
            if factor is None:
                # Legacy callers can provide dynamic factor columns without
                # a FactorDefinition; preserve the independent column using
                # the suffix as its readable name.
                factor = type("FactorProjection", (), {
                    "factor_id": factor_id,
                    "display_name": factor_id or "factor",
                    "levels": (),
                })()
            specs.append((raw_field, cls.factor_column_name(factor, used), factor))
        return tuple(specs)

    @staticmethod
    def _factor_level_value(factor: Any, level_id: Any) -> str | None:
        if level_id in (None, ""):
            return None
        level_text = str(level_id)
        level = next(
            (
                item
                for item in tuple(getattr(factor, "levels", ()) or ())
                if level_text in {
                    str(getattr(item, "level_id", "") or ""),
                    str(getattr(item, "display_name", "") or ""),
                }
            ),
            None,
        )
        level_name = str(getattr(level, "display_name", level_text) or level_text).strip()
        return level_name or None

    @staticmethod
    def _cell_status(
        statuses: Iterable[str],
        values: Iterable[Any] = (),
        *,
        valid_ratio: Any = None,
        excluded_reasons: Iterable[str] = (),
        mapping_missing: bool = False,
    ) -> str:
        status_values = tuple(str(item or "MISSING").upper() for item in statuses)
        metric_values = tuple(values)
        if not status_values:
            return "empty"
        if mapping_missing:
            return "mapping_missing"
        reason_values = {str(item or "") for item in excluded_reasons}
        if reason_values.intersection({"VALIDITY_BELOW_THRESHOLD", "LOW_VALID_GAZE"}):
            return "missing_invalid_gaze"
        if all(item == "OBSERVED" for item in status_values):
            numeric = [
                float(item)
                for item in metric_values
                if isinstance(item, (int, float))
                and not isinstance(item, bool)
                and math.isfinite(float(item))
            ]
            if numeric and all(item == 0.0 for item in numeric):
                try:
                    if valid_ratio is None or float(valid_ratio) > 0.0:
                        return "zero_observed"
                except (TypeError, ValueError):
                    return "zero_observed"
                return "missing_invalid_gaze"
            return "observed"
        if any(item == "EXCLUDED" for item in status_values):
            return "excluded" if all(item != "OBSERVED" for item in status_values) else "partial_excluded"
        if any(item == "MISSING" for item in status_values):
            return "missing" if all(item != "OBSERVED" for item in status_values) else "partial"
        if all(item == "NOT_APPLICABLE" for item in status_values):
            return "not_applicable"
        return "partial"

    def data_dictionary_rows(
        self,
        feature_ids: Iterable[str],
        *,
        factor_definitions: Iterable[Any] = (),
        dimensions: Iterable[str] = (),
        aggregation: Mapping[str, str] | None = None,
        canonical: bool = False,
    ) -> list[dict[str, Any]]:
        """Return the variable dictionary for the selected dataset columns.

        The original v2 dictionary contained only metric descriptors.  That
        remains the default for compatibility.  A v3 canonical dataset opts
        into the richer, flattened dictionary which documents identifiers,
        factor/dimension columns, quality fields and status fields alongside
        measures.  This makes the CSV bundle self-describing for SPSS/JASP,
        R and Python without changing the metric registry itself.
        """

        selected = self.selected_metrics(feature_ids)
        aggregation = {
            str(key).strip(): str(value).strip()
            for key, value in dict(aggregation or {}).items()
            if str(key).strip() and str(value).strip()
        }

        def inferred_aggregation(item: MetricDefinition) -> str:
            if item.metric_id in aggregation:
                return aggregation[item.metric_id]
            explicit = {
                "aoi_dwell_time_ms": "sum",
                "fixation_count": "count",
                "saccade_count": "count",
                "blink_count": "count",
            }
            if item.metric_id in explicit:
                return explicit[item.metric_id]
            if item.value_type == "count":
                return "count"
            if item.value_type in {"continuous", "duration", "proportion"}:
                return "mean"
            return "identity"

        def metric_row(item: MetricDefinition) -> dict[str, Any]:
            return {
                "variable_name": item.metric_id,
                "label": item.display_name,
                "role": "measure",
                "type": item.value_type,
                "unit": item.unit,
                "source": ", ".join(item.required_features) or item.source_field,
                "aggregation": inferred_aggregation(item),
                "factor_levels": "",
                "missing_semantics": item.missing_semantics,
                # Keep the v2 metric keys so older consumers can read the
                # same dictionary without a migration shim.
                "metric_id": item.metric_id,
                "display_name": item.display_name,
                "category": item.category,
                "value_type": item.value_type,
                "source_field": item.source_field,
                "denominator_semantics": item.denominator_semantics,
                "definition": item.definition,
                "producer_version": item.producer_version,
                "zero_semantics": item.zero_semantics,
                "not_applicable_semantics": item.not_applicable_semantics,
                "metric_version": item.version,
                "wide_variable_name": item.metric_id,
                "canonical_column": item.metric_id,
                "canonical_status_column": f"{item.metric_id}_status",
                "analysis_role": item.analysis_role,
                "dimension_scope": item.dimension_scope,
                "supported_representations": " | ".join(item.supported_representations),
                "default_aggregation": item.default_aggregation,
                "measure_level": item.measure_level,
            }

        rows = [metric_row(item) for item in selected]
        if not canonical:
            return rows

        def structural_row(
            variable_name: str,
            label: str,
            role: str,
            value_type: str,
            unit: str = "",
            source: str = "",
            missing_semantics: str = "",
            factor_levels: str = "",
        ) -> dict[str, Any]:
            return {
                "variable_name": variable_name,
                "label": label,
                "role": role,
                "type": value_type,
                "unit": unit,
                "source": source,
                "aggregation": "identity",
                "factor_levels": factor_levels,
                "value_labels": factor_levels,
                "missing_semantics": missing_semantics,
                "metric_id": None,
                "display_name": label,
                "category": role,
                "value_type": value_type,
                "source_field": variable_name,
                "denominator_semantics": "",
                "definition": label,
                "producer_version": "1",
                "zero_semantics": "Not applicable.",
                "not_applicable_semantics": missing_semantics,
                "metric_version": "1",
                "wide_variable_name": variable_name,
                "canonical_column": variable_name,
                "canonical_status_column": None,
                "analysis_role": role,
                "dimension_scope": "global",
                "supported_representations": "analysis_ready | psychology_wide | fully_long",
                "default_aggregation": "identity",
                "measure_level": "nominal" if value_type in {"string", "categorical"} else "scale",
            }

        dimension_names = {
            str(item).split(":", 1)[0].strip().casefold()
            for item in dimensions
            if str(item).strip()
        }
        structural = [
            structural_row(
                "participant_id",
                "Subject identifier",
                "identifier",
                "string",
                source="selected recording participant_id",
                missing_semantics="Required analysis-unit identity.",
            )
        ]
        if "recording" in dimension_names:
            structural.append(
                structural_row(
                    "recording_id",
                    "Recording identifier",
                    "identifier",
                    "string",
                    source="pinned source snapshot",
                    missing_semantics="Required only when recording is an analysis dimension.",
                )
            )
        if "session" in dimension_names:
            structural.append(
                structural_row(
                    "session_id",
                    "Session identifier",
                    "identifier",
                    "string",
                    source="pinned source snapshot",
                    missing_semantics="Optional source metadata.",
                )
            )
        for factor in tuple(factor_definitions):
            factor_id = str(getattr(factor, "factor_id", "") or "").strip()
            if not factor_id:
                continue
            column_name = self.factor_column_name(factor)
            levels = " | ".join(
                str(getattr(level, "display_name", "") or getattr(level, "level_id", ""))
                for level in tuple(getattr(factor, "levels", ()) or ())
            )
            display_levels = " | ".join(
                f"{getattr(factor, 'display_name', '')}{str(getattr(level, 'display_name', '') or getattr(level, 'level_id', ''))}"
                for level in tuple(getattr(factor, "levels", ()) or ())
            )
            structural.append(
                structural_row(
                    column_name,
                    str(getattr(factor, "display_name", factor_id) or factor_id),
                    "factor",
                    "string",
                    source="saved Epoch labels",
                    factor_levels=levels,
                    missing_semantics="Missing when the Epoch label is not assigned to the cell.",
                )
            )
            structural[-1]["value_labels"] = display_levels
        # Epoch and AOI are dimensions even when they are not explicitly
        # listed in the recipe, because the canonical identity keeps their
        # pinned IDs for audit and stable pivoting.
        structural.extend((
            structural_row(
                "epoch_label_id",
                "Epoch label",
                "dimension",
                "string",
                source="pinned Epoch revision",
                missing_semantics="not_applicable when the cell has no Epoch label.",
            ),
            structural_row(
                "aoi_id",
                "AOI",
                "dimension",
                "string",
                source="verified AOI mapping snapshot",
                missing_semantics="null for overall measures; mapping_missing when an AOI metric lacks mapping.",
            ),
            structural_row(
                "AOI",
                "AOI display label",
                "dimension",
                "string",
                source="verified AOI mapping display catalog",
                missing_semantics="null for unmapped observations; stable AOI ID is retained in aoi_id.",
            ),
        ))
        quality_fields = (
            ("valid_gaze_ratio", "Valid gaze ratio", "proportion", "ratio", "gaze samples / selected samples"),
            ("valid_viewing_time_ms", "Valid viewing time", "duration", "ms", "valid gaze sample intervals"),
            ("epoch_duration_ms", "Epoch duration", "duration", "ms", "all represented sample intervals"),
            ("valid_sample_count", "Valid gaze samples", "count", "samples", "gaze samples"),
            ("valid_gaze_duration_ms", "Valid gaze duration", "duration", "ms", "valid gaze sample intervals"),
        )
        selected_ids = {item.metric_id for item in selected}
        structural.extend(
            structural_row(
                variable_name,
                label,
                "quality",
                value_type,
                unit,
                source=source,
                missing_semantics="null when source quality is unavailable.",
            )
            for variable_name, label, value_type, unit, source in quality_fields
            if variable_name not in selected_ids
        )
        structural.append(
            structural_row(
                "cell_status",
                "Analysis cell status",
                "status",
                "categorical",
                source="canonical cell validity policy",
                missing_semantics="observed / zero_observed / missing_invalid_gaze / not_applicable / mapping_missing / excluded.",
            )
        )
        structural.extend(
            structural_row(
                f"{item.metric_id}_status",
                f"{item.display_name} status",
                "status",
                "categorical",
                source="metric compiler",
                missing_semantics="OBSERVED / MISSING / EXCLUDED / NOT_APPLICABLE.",
            )
            for item in selected
        )
        return structural + rows

    @staticmethod
    def _denominator_value(descriptor: MetricDefinition, summary: Mapping[str, Any]) -> Any:
        calculated = summary.get(f"{descriptor.metric_id}_denominator_value")
        if calculated is not None:
            return calculated
        if descriptor.metric_id.startswith("fixation"):
            return summary.get("n_fixations")
        if descriptor.metric_id.startswith("saccade"):
            return summary.get("n_saccades")
        if descriptor.metric_id.startswith("blink"):
            return summary.get("n_blinks")
        if descriptor.metric_id.startswith("aoi_"):
            return summary.get("n_frames")
        return summary.get("n_events")
