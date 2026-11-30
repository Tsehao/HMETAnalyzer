"""Recipe predicates (which dimensions/metrics a recipe selects) and per-row unmapped/structural rules.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Mapping
from typing import Any
from headgaze_v01.application.dataset_compiler import DatasetCompiler
from headgaze_v01.application.statistics_models import RecordingSourceSnapshot, StatisticsDatasetRecipe
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_REGISTRY,
)


class RecipeRulesMixin:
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
