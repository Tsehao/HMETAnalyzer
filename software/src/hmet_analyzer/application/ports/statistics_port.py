"""Application boundary for versioned Statistics Analysis."""

from __future__ import annotations

from typing import Protocol, Sequence

from hmet_analyzer.application.dto.common import ProgressSink
from hmet_analyzer.application.dto.statistics import (
    GroupCompatibilityView,
    MetricDescriptorView,
    ParticipantChoiceView,
    RecordingStatisticsSourceView,
    StatisticsPresetView,
    StatisticsDatasetView,
    AnalysisDatasetExportReceiptView,
    StatisticsExportReceiptView,
    StatisticsExportRequestView,
    StatisticsRecipeView,
)
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from headgaze_v01.application.statistics_models import (
    GroupStatisticsComputationRequest,
    RecipeValidationView,
    StatisticsDatasetPreviewPage,
    StatisticsDatasetSummary,
    StatisticsDatasetExportOptions,
    StatisticsDatasetExportReceipt,
    StatisticsComputationSpec,
    StatisticsDatasetRecipe,
    StatisticsDatasetReadiness,
    StatisticsResultBundle,
)


class StatisticsPort(Protocol):
    def list_participants(self, project_id: str) -> tuple[ParticipantChoiceView, ...]:
        ...

    def list_project_recording_sources(
        self, project_id: str
    ) -> tuple[RecordingStatisticsSourceView, ...]:
        """List every project recording's statistics sources without a
        participant filter.

        The multi-recording Page9 workflow selects recordings directly;
        ``participant_id`` stays an optional provenance attribute carried by
        each snapshot rather than a required entry filter.
        """
        ...

    def list_recording_sources(
        self, project_id: str, participant_id: str
    ) -> tuple[RecordingStatisticsSourceView, ...]:
        ...

    def list_metric_catalog(
        self,
        capabilities: Sequence[str] | None = None,
    ) -> tuple[MetricDescriptorView, ...]:
        ...

    def list_presets(
        self,
        capabilities: Sequence[str] | None = None,
    ) -> tuple[StatisticsPresetView, ...]:
        ...

    def save_dataset_recipe(self, recipe: StatisticsDatasetRecipe) -> StatisticsRecipeView:
        ...

    def validate_dataset_recipe(
        self,
        recipe: StatisticsDatasetRecipe,
        progress: ProgressSink | None = None,
        cancellation: CancellationPort | None = None,
    ) -> RecipeValidationView:
        ...

    def materialize_dataset(
        self,
        recipe: StatisticsDatasetRecipe,
        validation_id: str,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> StatisticsDatasetView:
        ...

    def get_dataset_summary(
        self,
        project_id: str,
        dataset_id: str,
    ) -> StatisticsDatasetSummary:
        """Return a path-free summary for a committed dataset."""
        ...

    def get_dataset_readiness(
        self,
        project_id: str,
        dataset_id: str,
    ) -> StatisticsDatasetReadiness:
        """Return shape/QC findings without running inferential statistics."""
        ...

    def load_dataset_recipe(
        self,
        project_id: str,
        recipe_id: str,
        revision_id: str,
    ) -> StatisticsRecipeView:
        """Reload one immutable recipe revision for project reopen."""
        ...

    def list_dataset_recipes(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[StatisticsRecipeView, ...]:
        """List saved recipe revisions for project reopen."""
        ...

    def list_dataset_summaries(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[StatisticsDatasetSummary, ...]:
        """List persisted, path-free dataset summaries for Page9 reopen."""
        ...

    def get_dataset_export_receipt(
        self,
        project_id: str,
        export_id: str,
    ) -> AnalysisDatasetExportReceiptView:
        """Load one persisted receipt for an external dataset bundle."""
        ...

    def list_dataset_export_receipts(
        self,
        project_id: str,
        *,
        dataset_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[AnalysisDatasetExportReceiptView, ...]:
        """List persisted export receipts for Page9 project reopen."""
        ...

    def get_dataset_preview(
        self,
        project_id: str,
        dataset_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        columns: tuple[str, ...] | None = None,
        representation: str = "",
    ) -> StatisticsDatasetPreviewPage:
        """Return a bounded page without exposing backend file access to GUI."""
        ...

    def export_dataset(
        self,
        project_id: str,
        dataset_id: str,
        options: StatisticsDatasetExportOptions,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> StatisticsDatasetExportReceipt:
        """Export an immutable dataset without creating a result bundle."""
        ...

    def compute_results(
        self,
        request: StatisticsComputationSpec,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> StatisticsResultBundle:
        ...

    def validate_group_membership(self, dataset_ids: Sequence[str]) -> GroupCompatibilityView:
        ...

    def compute_group_results(
        self,
        request: GroupStatisticsComputationRequest,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> StatisticsResultBundle:
        ...

    def export_result_bundle(
        self,
        request: StatisticsExportRequestView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> StatisticsExportReceiptView:
        ...
