"""Statistics review loaders and the Statistics Analysis dataset/result API."""
from __future__ import annotations

from typing import Optional
from headgaze_v01.api.contracts import (
    SaveAnalysisDatasetRecipeRequest,
    ValidateAnalysisDatasetRecipeRequest,
    MaterializeAnalysisDatasetRequest,
    GetAnalysisDatasetSummaryRequest,
    GetAnalysisDatasetReadinessRequest,
    GetAnalysisDatasetRecipeRequest,
    ListAnalysisDatasetRecipesRequest,
    ListAnalysisDatasetSummariesRequest,
    GetAnalysisDatasetExportReceiptRequest,
    ListAnalysisDatasetExportReceiptsRequest,
    GetAnalysisDatasetPreviewRequest,
    ExportAnalysisDatasetRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.statistics_models import (
    RecipeValidationView,
    StatisticsComputationSpec,
    StatisticsDataset,
    StatisticsDatasetPreviewPage,
    StatisticsDatasetSummary,
    StatisticsDatasetExportOptions,
    StatisticsDatasetExportReceipt,
    StatisticsDatasetRecipe,
    StatisticsResultBundle,
)
from headgaze_v01.application.statistics_review_sources import StatisticsReviewSources


class StatisticsFacade:
    """Mixin for ``HeadGazeEngine``: Statistics review loaders and the Statistics Analysis dataset/result API. Methods use the engine's ``self.<service>`` attributes."""

    # Statistics Review sources
    def install_statistics_review_loaders(self) -> Optional[StatisticsReviewSources]:
        """Build a Review source resolver and install it on the statistics service.

        Each call creates a new resolver (with its own ``ReviewRevisionService``)
        and replaces any previously installed loaders.  Returns ``None`` when the
        engine has no mapping-version service.
        """
        mapping_versions = getattr(self, "mapping_version_service", None)
        if mapping_versions is None or not hasattr(self, "store"):
            return None
        sources = StatisticsReviewSources(
            self.store,
            mapping_versions,
            getattr(self, "analysis_source_service", None),
        )
        statistics_service = getattr(self, "statistics_service", None)
        setter = getattr(statistics_service, "set_effective_mapping_loader", None)
        if callable(setter):
            setter(sources.load_effective_mapping)
        fixation_setter = getattr(
            statistics_service, "set_effective_fixation_aoi_loader", None
        )
        if callable(fixation_setter):
            fixation_setter(sources.load_effective_fixation_aoi_assignments)
        return sources

    # Statistics Analysis
    @staticmethod
    def _recipe_from_dataset_request(request) -> StatisticsDatasetRecipe:
        """Decode a versioned dataset request without weakening the domain model."""

        if isinstance(request, StatisticsDatasetRecipe):
            return request
        schema_version = getattr(request, "schema_version", None)
        if schema_version not in (None, "analysis-dataset/v2", "analysis-dataset/v3"):
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                f"Unsupported analysis dataset schema: {schema_version}",
            )
        payload = request.recipe if hasattr(request, "recipe") else request
        return StatisticsDatasetRecipe.model_validate(payload)

    def save_analysis_dataset_recipe(
        self,
        request: SaveAnalysisDatasetRecipeRequest | StatisticsDatasetRecipe,
    ) -> StatisticsDatasetRecipe:
        """Save one immutable V2 dataset recipe revision."""

        return self.save_statistics_dataset_recipe(self._recipe_from_dataset_request(request))

    def validate_analysis_dataset_recipe(
        self,
        request: ValidateAnalysisDatasetRecipeRequest | StatisticsDatasetRecipe,
    ) -> RecipeValidationView:
        """Validate one V2 dataset recipe revision against pinned sources."""

        return self.validate_statistics_dataset_recipe(self._recipe_from_dataset_request(request))

    def materialize_analysis_dataset(
        self,
        request: MaterializeAnalysisDatasetRequest | StatisticsDatasetRecipe,
        validation_id: str | None = None,
        cancellation=None,
    ) -> StatisticsDataset:
        """Materialize one V2 recipe; no computation or inference is performed."""

        recipe = self._recipe_from_dataset_request(request)
        request_validation_id = getattr(request, "validation_id", None)
        return self.materialize_statistics_dataset(
            recipe,
            validation_id or request_validation_id or "",
            cancellation,
        )

    def get_analysis_dataset_summary(
        self,
        request: GetAnalysisDatasetSummaryRequest | tuple[str, str],
    ) -> StatisticsDatasetSummary:
        """Return a path-free summary for a committed dataset."""

        if isinstance(request, tuple):
            project_id, dataset_id = request
        else:
            project_id, dataset_id = request.project_id, request.dataset_id
        return self.statistics_service.get_dataset_summary(project_id, dataset_id)

    def get_analysis_dataset_readiness(
        self,
        request: GetAnalysisDatasetReadinessRequest | tuple[str, str],
    ):
        """Return Page9 shape/QC findings without running computation."""

        if isinstance(request, tuple):
            project_id, dataset_id = request
        else:
            project_id, dataset_id = request.project_id, request.dataset_id
        return self.statistics_service.validate_dataset_readiness(project_id, dataset_id)

    def get_analysis_dataset_recipe(
        self,
        request: GetAnalysisDatasetRecipeRequest | tuple[str, str, str],
    ) -> StatisticsDatasetRecipe:
        """Reload one immutable recipe revision for Page9 reopen/inspection."""

        if isinstance(request, tuple):
            project_id, recipe_id, revision_id = request
        else:
            project_id = request.project_id
            recipe_id = request.recipe_id
            revision_id = request.revision_id
        return self.statistics_service.store.load_recipe_for_project(
            project_id,
            recipe_id,
            revision_id,
        )

    def list_analysis_dataset_recipes(
        self,
        request: ListAnalysisDatasetRecipesRequest | str,
    ) -> tuple[StatisticsDatasetRecipe, ...]:
        """List saved recipe revisions without exposing storage paths."""

        if isinstance(request, str):
            project_id, offset, limit = request, 0, 50
        else:
            project_id, offset, limit = request.project_id, request.offset, request.limit
        return self.statistics_service.store.list_recipes_for_project(
            project_id,
            offset=offset,
            limit=limit,
        )

    def list_analysis_dataset_summaries(
        self,
        request: ListAnalysisDatasetSummariesRequest | str,
    ) -> tuple[StatisticsDatasetSummary, ...]:
        """List immutable dataset summaries without exposing artifact paths."""

        if isinstance(request, str):
            project_id, offset, limit = request, 0, 50
        else:
            project_id, offset, limit = request.project_id, request.offset, request.limit
        return self.statistics_service.list_dataset_summaries(
            project_id,
            offset=offset,
            limit=limit,
        )

    def get_analysis_dataset_export_receipt(
        self,
        request: GetAnalysisDatasetExportReceiptRequest | tuple[str, str],
    ) -> StatisticsDatasetExportReceipt:
        """Load one persisted dataset-export receipt."""

        if isinstance(request, tuple):
            project_id, export_id = request
        else:
            project_id, export_id = request.project_id, request.export_id
        return self.statistics_service.store.load_dataset_export_receipt(
            project_id,
            export_id,
        )

    def list_analysis_dataset_export_receipts(
        self,
        request: ListAnalysisDatasetExportReceiptsRequest | str,
    ) -> tuple[StatisticsDatasetExportReceipt, ...]:
        """List persisted dataset-export receipts newest first."""

        if isinstance(request, str):
            project_id, dataset_id, offset, limit = request, None, 0, 50
        else:
            project_id = request.project_id
            dataset_id = request.dataset_id
            offset, limit = request.offset, request.limit
        return self.statistics_service.store.list_dataset_export_receipts(
            project_id,
            dataset_id=dataset_id,
            offset=offset,
            limit=limit,
        )

    def get_analysis_dataset_preview(
        self,
        request: GetAnalysisDatasetPreviewRequest,
    ) -> StatisticsDatasetPreviewPage:
        """Return a bounded preview page through the V01 boundary."""

        return self.statistics_service.get_dataset_preview(
            request.project_id,
            request.dataset_id,
            offset=request.offset,
            limit=request.limit,
            columns=tuple(request.columns) if request.columns is not None else None,
            representation=str(getattr(request, "representation", "") or ""),
        )

    def export_analysis_dataset(
        self,
        request: ExportAnalysisDatasetRequest,
        cancellation=None,
    ) -> StatisticsDatasetExportReceipt:
        """Export an already materialized dataset; no result bundle is needed."""

        # Preserve whether a representation/profile was explicitly supplied;
        # this lets the service keep the historical v2 default as a truthful
        # Fully Long compatibility export while gating explicit v2 upgrades.
        export_kwargs = {
            "output_directory": request.output_directory,
            "include_long": request.include_long,
            "include_wide": request.include_wide,
            "include_dictionary": request.include_dictionary,
            "include_exclusions": request.include_exclusions,
            "include_readme": request.include_readme,
            "include_manifest": request.include_manifest,
            "include_rtgct_bundle": request.include_rtgct_bundle,
        }
        # Do not turn Pydantic defaults into explicit overrides of a supplied
        # profile.  In particular, a profile's missing-value encoding and
        # statistical-use label must survive the Engine boundary, while an
        # entirely omitted representation remains the v2 Fully Long
        # compatibility request handled by the service.
        for field_name in (
            "missing_encoding",
            "target_software",
            "target",
            "representation",
            "file_format",
            "statistical_use",
            "include_optional_script",
            "project_name",
        ):
            if field_name in request.model_fields_set:
                export_kwargs[field_name] = getattr(request, field_name)
        if "profile" in request.model_fields_set:
            export_kwargs["profile"] = request.profile
        if "layout" in request.model_fields_set:
            export_kwargs["layout"] = request.layout
        return self.statistics_service.export_dataset(
            request.project_id,
            request.dataset_id,
            StatisticsDatasetExportOptions(**export_kwargs),
            cancellation,
        )

    def save_statistics_dataset_recipe(
        self, recipe: StatisticsDatasetRecipe
    ) -> StatisticsDatasetRecipe:
        # A recipe ID can have multiple immutable revisions.  When a caller
        # creates a follow-up revision without explicitly supplying a parent,
        # link it to the latest persisted revision before hashing/committing.
        # The first revision remains byte-for-byte compatible with older
        # clients.
        if recipe.parent_revision_id is None:
            recipe_dir = (
                self.statistics_service.store.root(recipe.project_id)
                / "recipes"
                / recipe.recipe_id
            )
            existing = sorted(path.stem for path in recipe_dir.glob("*.json"))
            if existing:
                payload = recipe.model_dump(mode="json")
                payload["parent_revision_id"] = existing[-1]
                payload["analysis_schema_hash"] = ""
                payload["recipe_sha256"] = ""
                recipe = StatisticsDatasetRecipe.model_validate(payload)
        return self.statistics_service.store.commit_recipe(recipe)

    def validate_statistics_dataset_recipe(
        self, recipe: StatisticsDatasetRecipe
    ) -> RecipeValidationView:
        return self.statistics_service.validate_dataset_recipe(recipe)

    def materialize_statistics_dataset(
        self,
        recipe: StatisticsDatasetRecipe,
        validation_id: str,
        cancellation=None,
    ) -> StatisticsDataset:
        return self.statistics_service.materialize_dataset(recipe, validation_id, cancellation)

    def compute_statistics_results(
        self,
        request: StatisticsComputationSpec,
        cancellation=None,
    ) -> StatisticsResultBundle:
        return self.statistics_service.compute_results(request, cancellation)

    def compute_statistics_group_results(
        self,
        request,
        cancellation=None,
    ) -> StatisticsResultBundle:
        return self.statistics_service.compute_group_results(request, cancellation)

    def export_statistics_result_bundle(
        self,
        project_id: str,
        dataset_id: str,
        result_bundle_id: str,
        output_directory: str = "",
        cancellation=None,
    ) -> dict[str, str]:
        return self.statistics_service.export_result_bundle(
            project_id,
            dataset_id,
            result_bundle_id,
            output_directory,
            cancellation,
        )

    def load_statistics_dataset(self, project_id: str, dataset_id: str):
        """Load one persisted statistics dataset from the project's statistics store."""
        return self.statistics_service.store.load_dataset(project_id, dataset_id)
