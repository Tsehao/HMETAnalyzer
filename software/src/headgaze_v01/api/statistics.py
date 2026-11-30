"""Public statistics surface for the app bridge and tests.

Re-exports the statistics DTO models, metric/preset registry and digest helper
that the bridge needs.  Bridge code imports these names from here instead of
the Core application modules.
"""

from __future__ import annotations

from headgaze_v01.application.statistics_models import (
    RECIPE_SCHEMA_VERSION,
    AnalysisScope,
    FactorDefinition,
    FactorLevel,
    GroupStatisticsComputationRequest,
    RecipeValidationView,
    RecordingSourceSnapshot,
    StatisticsComputationSpec,
    StatisticsDataset,
    StatisticsDatasetExportOptions,
    StatisticsDatasetExportReceipt,
    StatisticsDatasetPreviewPage,
    StatisticsDatasetReadiness,
    StatisticsDatasetRecipe,
    StatisticsDatasetSummary,
    StatisticsResultBundle,
)
from headgaze_v01.application.statistics_registry import (
    MetricRegistry,
    PresetRegistry,
    build_metric_registry,
    build_preset_registry,
    missing_capabilities,
)
from headgaze_v01.application.statistics_video_identity import is_sha256_digest

__all__ = [
    "RECIPE_SCHEMA_VERSION",
    "AnalysisScope",
    "FactorDefinition",
    "FactorLevel",
    "GroupStatisticsComputationRequest",
    "MetricRegistry",
    "PresetRegistry",
    "RecipeValidationView",
    "RecordingSourceSnapshot",
    "StatisticsComputationSpec",
    "StatisticsDataset",
    "StatisticsDatasetExportOptions",
    "StatisticsDatasetExportReceipt",
    "StatisticsDatasetPreviewPage",
    "StatisticsDatasetReadiness",
    "StatisticsDatasetRecipe",
    "StatisticsDatasetSummary",
    "StatisticsResultBundle",
    "build_metric_registry",
    "build_preset_registry",
    "is_sha256_digest",
    "missing_capabilities",
]
