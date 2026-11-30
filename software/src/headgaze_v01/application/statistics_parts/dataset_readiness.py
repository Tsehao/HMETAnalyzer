"""Dataset summaries and readiness validation.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from pathlib import Path
from collections import defaultdict
from typing import Any
import pyarrow.parquet as pq
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.dataset_compiler import DatasetCompiler
from headgaze_v01.application.statistics_models import DatasetExportProfile, StatisticsDatasetSummary, StatisticsDatasetReadiness, ValidationFinding, ValidationSeverity


class DatasetReadinessMixin:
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
