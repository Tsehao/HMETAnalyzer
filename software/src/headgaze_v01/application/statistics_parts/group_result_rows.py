"""Result row construction: descriptive and inference rows, figure spec and row normalisation.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Iterable, Mapping
import math
from collections import defaultdict
from typing import Any
from headgaze_v01.application.statistics_models import Assignment, RecordingSourceSnapshot, StatisticsDatasetRecipe, StatisticsComputationSpec
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_SOURCE_FIELDS,
    METRIC_UNITS,
    _cohens_d,
    _cohens_d_one_sample,
    _correct_p_values,
    _rank_biserial,
    apply_assignment_policy,
)


class GroupResultRowsMixin:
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
        # Recipe-level predicates are invariant across rows; evaluate them once.
        recipe_has_aoi_scope = self._recipe_has_aoi_scope(recipe)
        recipe_has_aoi_dimension = self._recipe_has_aoi_dimension(recipe)
        effective_fixation_aoi_scope = (
            str(getattr(recipe, "aoi_scope", "") or "").strip().upper()
            == "EFFECTIVE_FIXATION_AOI"
        )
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
                if recipe_has_aoi_scope
                else ()
            )
            event_ids = self._ids(raw, "event_ids", "event_id")
            event_types = tuple(raw.get("event_types") or ())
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
                if recipe_has_aoi_dimension:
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
