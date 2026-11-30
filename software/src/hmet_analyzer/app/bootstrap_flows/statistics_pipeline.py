"""Bridge pipeline for the QML Statistics page.

The page emits a plain selection spec.  This class turns it into the Core
recipe and runs save -> validate -> materialize -> preview through
``StatisticsController``.  Each step starts only after the previous one
reported success, so a stale response cannot continue the run.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from PySide6.QtWidgets import QFileDialog

from headgaze_v01.api.statistics import (
    RECIPE_SCHEMA_VERSION,
    AnalysisScope,
    FactorDefinition,
    FactorLevel,
    StatisticsDatasetExportOptions,
    StatisticsDatasetRecipe,
)
from hmet_analyzer.application.dto.statistics import (
    AnalysisDatasetExportRequestView,
    AnalysisDatasetPreviewRequestView,
)
from PySide6.QtCore import QCoreApplication

_ROW_IDENTITY = "RECORDING_FACTOR"
_EXPORT_LAYOUTS = {"long": "analysis_ready", "wide": "psychology_wide"}
_RTGCT_METRIC = "aoi_radial_transition_graph"


def _epoch_catalogs(sources: tuple[Any, ...]) -> tuple[Any, ...]:
    return tuple(
        catalog
        for source in sources
        for catalog in (getattr(source, "epoch_v2", None),)
        if catalog is not None and getattr(catalog, "revision_id", "")
    )


def _factor_definitions(catalog: Any) -> tuple[FactorDefinition, ...]:
    definitions: list[FactorDefinition] = []
    factors = sorted(
        tuple(getattr(catalog, "factors", ()) or ()),
        key=lambda item: int(getattr(item, "order", 0) or 0),
    )
    for factor in factors:
        if not bool(getattr(factor, "active", True)):
            continue
        factor_id = str(getattr(factor, "factor_id", "") or "").strip()
        levels = tuple(
            FactorLevel(
                level_id=str(level.level_id),
                display_name=str(getattr(level, "display_name", "") or level.level_id),
                order=int(getattr(level, "order", 0) or 0),
            )
            for level in sorted(
                tuple(getattr(factor, "levels", ()) or ()),
                key=lambda item: int(getattr(item, "order", 0) or 0),
            )
            if bool(getattr(level, "active", True))
            and str(getattr(level, "level_id", "") or "").strip()
        )
        if factor_id and levels:
            definitions.append(
                FactorDefinition(
                    factor_id=factor_id,
                    display_name=str(getattr(factor, "display_name", "") or factor_id),
                    source_kind="EPOCH",
                    role="WITHIN_RECORDING",
                    levels=levels,
                )
            )
    return tuple(definitions)


def _condition_ids(catalogs: tuple[Any, ...]) -> tuple[str, ...]:
    unique: dict[tuple[tuple[str, str], ...], str] = {}
    for catalog in catalogs:
        for condition in tuple(getattr(catalog, "conditions", ()) or ()):
            condition_id = str(getattr(condition, "condition_id", "") or "").strip()
            if not condition_id:
                continue
            signature = tuple(
                sorted(
                    (str(factor_id), str(level_id))
                    for factor_id, level_id in tuple(getattr(condition, "assignments", ()) or ())
                )
            )
            unique.setdefault(signature or ((condition_id, ""),), condition_id)
    return tuple(unique.values())


def build_dataset_recipe(
    project_id: str,
    sources: tuple[Any, ...],
    metric_ids: tuple[str, ...],
    aggregation: dict[str, str],
) -> StatisticsDatasetRecipe:
    """Build one project recipe from the loaded sources and selected metrics."""
    included = tuple(
        source for source in sources if getattr(source, "default_snapshot", None) is not None
    )
    if not project_id or not included:
        raise ValueError(QCoreApplication.translate("StatisticsDatasetPipeline", "Select at least one READY recording source."))
    if not metric_ids:
        raise ValueError(QCoreApplication.translate("StatisticsDatasetPipeline", "Select at least one available metric."))
    snapshots = tuple(source.default_snapshot for source in included)
    participant_ids = tuple(
        dict.fromkeys(
            str(snapshot.participant_id or "").strip()
            for snapshot in snapshots
            if str(snapshot.participant_id or "").strip()
        )
    )
    participant_id = participant_ids[0] if len(participant_ids) == 1 else ""
    catalogs = _epoch_catalogs(included)
    definitions = _factor_definitions(catalogs[0]) if catalogs else ()
    dimensions = tuple(
        dict.fromkeys(("recording", *(f"factor:{item.factor_id}" for item in definitions)))
    )
    design_revision = str(getattr(catalogs[0], "design_revision_id", "") or "") if catalogs else ""
    return StatisticsDatasetRecipe(
        recipe_id=(
            f"STATRECIPE_{participant_id}" if participant_id else f"STATRECIPE_PROJECT_{project_id}"
        ),
        revision_id=f"rev_{uuid4().hex}",
        scope=AnalysisScope.INDIVIDUAL,
        project_id=project_id,
        participant_id=participant_id,
        recording_ids=tuple(snapshot.recording_id for snapshot in snapshots),
        source_snapshots=snapshots,
        factor_definitions=definitions,
        label_bindings=(),
        epoch_assignment_policy="EXPAND",
        aoi_assignment_policy="ALL_HITS",
        exclusion_rules=(),
        feature_ids=tuple(metric_ids),
        epoch_design_revision_id=design_revision or None,
        epoch_condition_ids=_condition_ids(catalogs),
        membership_policy="MAX_OVERLAP",
        group_repeated_sections=True,
        row_identity=_ROW_IDENTITY,
        condition_scope="ALL_DESIGN_COMBINATIONS",
        aoi_scope="WHOLE_CONDITION",
        selected_aoi_ids=(),
        recipe_schema_version=RECIPE_SCHEMA_VERSION,
        dimensions=dimensions,
        filters={},
        aggregation={key: aggregation[key] for key in metric_ids if key in aggregation},
        validity_policy_id="default",
    )


def validation_allows_materialize(validation: Any, recipe_sha256: str) -> bool:
    """Require a zero-error validation of exactly this saved recipe."""
    if validation is None or int(getattr(validation, "error_count", 0) or 0) != 0:
        return False
    can_materialize = getattr(validation, "can_materialize", None)
    if can_materialize is not None and not bool(can_materialize):
        return False
    validated = str(getattr(validation, "validated_recipe_sha256", "") or "").strip()
    return bool(validated) and (not recipe_sha256 or validated == recipe_sha256)


class StatisticsDatasetPipeline:
    """Runs the staged dataset workflow for one Statistics page."""

    def __init__(self, controller: Any, page: Any) -> None:
        self._controller = controller
        self._page = page
        self._stage = ""
        self._recipe: Any = None
        controller.recipe_saved.connect(self._on_recipe_saved)
        controller.validation_updated.connect(self._on_validation)
        controller.dataset_materialized.connect(self._on_materialized)
        controller.dataset_preview_loaded.connect(self._on_preview)
        controller.export_finished.connect(self._on_exported)
        controller.task_cancelled.connect(self._on_stopped)
        controller.error_occurred.connect(self._on_stopped)

    @property
    def stage(self) -> str:
        return self._stage

    def request_preview(self, _spec: Any = None) -> None:
        if self._stage:
            return
        if self._page.active_dataset_id() and not self._page.has_draft():
            self._load_preview()
            return
        self.request_build()

    def request_build(self, _spec: Any = None) -> None:
        if self._stage:
            return
        page = self._page
        try:
            metric_ids = page.selected_metric_ids()
            recipe = build_dataset_recipe(
                page.statistics_project_id(),
                page.statistics_sources(),
                metric_ids,
                page.metric_aggregations(metric_ids),
            )
        except ValueError as error:
            page.set_validation_message(str(error))
            return
        self._recipe = recipe
        self._set_stage("saving", QCoreApplication.translate("StatisticsDatasetPipeline", "Saving the dataset recipe…"))
        self._controller.save_dataset_recipe(recipe)

    def request_export(self, spec: dict[str, Any]) -> None:
        if self._stage:
            return
        page = self._page
        dataset_id = page.active_dataset_id()
        project_id = page.statistics_project_id()
        if not dataset_id or not project_id:
            page.set_validation_message(QCoreApplication.translate("StatisticsDatasetPipeline", "Generate a dataset before exporting."))
            return
        output_directory = str(spec.get("export_dir") or "").strip()
        if not output_directory:
            output_directory = QFileDialog.getExistingDirectory(page, QCoreApplication.translate("StatisticsDatasetPipeline", "Select export directory"))
            if not output_directory:
                return
            page.setExportLocation(output_directory)
        layout = _EXPORT_LAYOUTS.get(str(spec.get("layout") or "long"), "analysis_ready")
        options = StatisticsDatasetExportOptions(
            output_directory=output_directory,
            project_name=page.statistics_project_name() or None,
            layout=layout,
            target_software="general_csv",
            representation=layout,
            file_format="csv",
            statistical_use="descriptive",
            include_long=False,
            include_wide=False,
            include_dictionary=False,
            include_exclusions=False,
            include_readme=False,
            include_manifest=False,
            include_rtgct_bundle=_RTGCT_METRIC in set(spec.get("metric_ids") or ()),
        )
        self._set_stage("exporting", QCoreApplication.translate("StatisticsDatasetPipeline", "Exporting dataset as CSV…"))
        self._controller.export_dataset_request(
            AnalysisDatasetExportRequestView(
                project_id=project_id,
                dataset_id=dataset_id,
                options=options,
            )
        )

    def _set_stage(self, stage: str, message: str = "") -> None:
        self._stage = stage
        self._page.set_busy(bool(stage))
        if message:
            self._page.set_validation_message(message)

    def _load_preview(self) -> None:
        metric_ids = set(self._page.selected_metric_ids())
        representation = "rtgct" if metric_ids == {_RTGCT_METRIC} else "analysis_ready"
        self._set_stage("previewing", QCoreApplication.translate("StatisticsDatasetPipeline", "Loading data preview…"))
        self._controller.load_dataset_preview_request(
            AnalysisDatasetPreviewRequestView(
                project_id=self._page.statistics_project_id(),
                dataset_id=self._page.active_dataset_id(),
                offset=0,
                limit=100,
                representation=representation,
            )
        )

    def _on_recipe_saved(self, saved: Any) -> None:
        if self._stage != "saving":
            return
        self._recipe = getattr(saved, "recipe", saved)
        self._set_stage("validating", QCoreApplication.translate("StatisticsDatasetPipeline", "Checking data sources…"))
        self._controller.validate_dataset_recipe(self._recipe)

    def _on_validation(self, validation: Any) -> None:
        if self._stage != "validating":
            return
        recipe_sha = str(getattr(self._recipe, "recipe_sha256", "") or "")
        if not validation_allows_materialize(validation, recipe_sha):
            errors = int(getattr(validation, "error_count", 0) or 0)
            self._set_stage("")
            self._page.set_validation_message(
                QCoreApplication.translate("StatisticsDatasetPipeline", "Validation failed: {errors} error(s). Fix the sources and try again.").format(errors=errors)
            )
            return
        self._set_stage("materializing", QCoreApplication.translate("StatisticsDatasetPipeline", "Generating analysis dataset…"))
        self._controller.materialize_dataset(self._recipe, validation.validation_id)

    def _on_materialized(self, _dataset: Any) -> None:
        if self._stage == "materializing":
            self._load_preview()

    def _on_preview(self, _preview: Any) -> None:
        if self._stage == "previewing":
            self._set_stage("", QCoreApplication.translate("StatisticsDatasetPipeline", "Preview ready"))

    def _on_exported(self, _receipt: Any) -> None:
        if self._stage == "exporting":
            self._set_stage("", QCoreApplication.translate("StatisticsDatasetPipeline", "Dataset exported"))

    def _on_stopped(self, *_args: Any) -> None:
        if self._stage:
            self._set_stage("")
