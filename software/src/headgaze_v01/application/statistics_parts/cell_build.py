"""Cell construction: zero-hit AOI cells and Epoch V2 condition cells.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Iterable, Mapping
import math
from typing import Any, Sequence
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.statistics_models import RecordingSourceSnapshot, StatisticsDatasetRecipe
from headgaze_v01.application.statistics_aggregation import aggregate_condition_sections


class CellBuildMixin:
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
