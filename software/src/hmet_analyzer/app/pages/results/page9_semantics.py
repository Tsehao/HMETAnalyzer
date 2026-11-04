"""Page9-local semantic definitions for the incremental Statistics builder.

The current Statistics backend still consumes ``StatisticsDatasetRecipe`` and
``StatisticsComputationSpec``.  This module deliberately sits beside the
Page9 workspace as a compatibility layer: it gives the UI one stable semantic
view (measure, factor structure and dataset intent) without changing the
shared shell, other pages, or the V01 recipe contracts.  The dataset-oriented
spec is intentionally separate from inferential statistics; Page9 prepares
data for SPSS/JASP/R/Python and does not select or run a statistical model.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


MeasureValueType = Literal["count", "continuous", "duration", "proportion", "binary", "figure", "unknown"]
FactorType = Literal["within", "between", "inconsistent", "unknown"]
IdentifierKind = Literal["subject", "recording", "session"]
DimensionKind = Literal["factor", "aoi", "epoch", "condition", "task"]
# ``long``/``wide`` are retained as wire-compatible aliases for saved v2
# recipes.  New Page9 drafts use the explicit researcher-facing names so the
# selected export shape is not confused with the internal legacy table.
DatasetLayout = Literal[
    "long",
    "wide",
    "analysis_ready",
    "psychology_wide",
    "fully_long",
    "per_metric_long",
]
DatasetExportTarget = Literal[
    "general_csv",
    "xlsx",
    "spss",
    "jasp",
    "jamovi",
    "r",
    "python",
]


@dataclass(frozen=True)
class MeasureDefinition:
    """UI-facing metadata for one registry metric.

    ``MetricDescriptorView`` remains the transport DTO.  The Page9 registry
    translates it into this semantic shape so widgets do not need to infer an
    aggregation from a database field name.
    """

    measure_id: str
    name: str
    category: str
    source: str
    value_type: str
    unit: str
    default_aggregation: str
    allowed_dimensions: tuple[str, ...]
    distribution_hint: str = "unknown"
    zero_policy: str = "preserve_zero"
    missing_policy: str = "null_if_unavailable"
    version: str = "1"
    available: bool = True
    unavailable_reason: str | None = None
    output_kind: str = "scalar"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.measure_id,
            "name": self.name,
            "category": self.category,
            "source": self.source,
            "valueType": self.value_type,
            "unit": self.unit,
            "defaultAggregation": self.default_aggregation,
            "allowedDimensions": list(self.allowed_dimensions),
            "distributionHint": self.distribution_hint,
            "zeroPolicy": self.zero_policy,
            "missingPolicy": self.missing_policy,
            "version": self.version,
            "availability": self.available,
            "unavailableReason": self.unavailable_reason,
            "outputKind": self.output_kind,
        }


def _default_aggregation(metric_id: str, value_type: str) -> str:
    """Return a conservative event-to-cell aggregation for a registry item."""

    if value_type == "figure":
        return "none"
    explicit = {
        "fixation_duration_median_ms": "median",
        "fixation_duration_sd_ms": "standard_deviation",
        "aoi_transition_probability": "mean",
    }
    return explicit.get(metric_id, {
        "count": "count",
        "duration": "mean",
        "proportion": "mean",
        "binary": "mean",
        "continuous": "mean",
    }.get(value_type, "mean"))


def _distribution_hint(value_type: str) -> str:
    return {
        "count": "count",
        "duration": "positive-continuous",
        "proportion": "proportion",
        "binary": "binary",
        "continuous": "normal-ish",
    }.get(value_type, "unknown")


def _allowed_dimensions(required_features: Iterable[str]) -> tuple[str, ...]:
    dimensions = ["subject", "recording", "factor", "epoch"]
    if "aoi_membership" in set(required_features):
        dimensions.append("aoi")
    return tuple(dimensions)


def _semantic_category(category: object) -> str:
    value = str(category or "other").strip().casefold()
    return {
        "fixation": "fixation",
        "saccade": "saccade",
        "pupil": "pupil",
        "aoi engagement": "aoi",
        "aoi": "aoi",
    }.get(value, "other")


def build_measure_registry(metrics: Iterable[object]) -> dict[str, MeasureDefinition]:
    """Build the Page9 registry from the existing catalog DTOs.

    The adapter can add richer metadata later without changing this API.  The
    fallback rules below are intentionally deterministic and only operate on
    the already loaded catalog; no raw project data is inspected here.
    """

    registry: dict[str, MeasureDefinition] = {}
    for descriptor in tuple(metrics):
        measure_id = str(getattr(descriptor, "metric_id", "")).strip()
        if not measure_id:
            continue
        value_type = str(getattr(descriptor, "value_type", "unknown") or "unknown")
        output_kind = str(getattr(descriptor, "output_kind", "scalar") or "scalar")
        required_features = tuple(str(item) for item in (getattr(descriptor, "required_features", ()) or ()))
        registry[measure_id] = MeasureDefinition(
            measure_id=measure_id,
            name=str(getattr(descriptor, "display_name", measure_id) or measure_id),
            category=_semantic_category(getattr(descriptor, "category", "Other")),
            source=", ".join(required_features) or str(getattr(descriptor, "category", "other") or "other"),
            value_type=value_type,
            unit=str(getattr(descriptor, "unit", "") or "—"),
            default_aggregation=_default_aggregation(measure_id, value_type),
            allowed_dimensions=_allowed_dimensions(required_features),
            distribution_hint=_distribution_hint(value_type),
            zero_policy="zero_if_available" if value_type == "count" else "preserve_zero",
            missing_policy="null_if_invalid",
            version=str(getattr(descriptor, "version", "1") or "1"),
            available=bool(getattr(descriptor, "availability", True)),
            unavailable_reason=getattr(descriptor, "unavailable_reason", None),
            output_kind=output_kind,
        )
    return registry


@dataclass(frozen=True)
class FactorAssignment:
    """One subject's observed factor level in the selected Page9 scope."""

    subject_id: str
    factor_id: str
    level_id: str


@dataclass(frozen=True)
class FactorCompleteness:
    subjects_total: int
    subjects_complete: int
    subjects_incomplete: int
    missing_by_level: tuple[tuple[str, int], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "subjectsTotal": self.subjects_total,
            "subjectsComplete": self.subjects_complete,
            "subjectsIncomplete": self.subjects_incomplete,
            "missingByLevel": dict(self.missing_by_level),
        }


@dataclass(frozen=True)
class FactorInference:
    factor_id: str
    factor_type: FactorType
    level_ids: tuple[str, ...]
    completeness: FactorCompleteness

    def to_dict(self) -> dict[str, Any]:
        return {
            "factorId": self.factor_id,
            "type": self.factor_type,
            "levels": list(self.level_ids),
            "completeness": self.completeness.to_dict(),
        }


def infer_factor_structure(
    factor_id: str,
    level_ids: Iterable[str],
    assignments: Iterable[FactorAssignment],
) -> FactorInference:
    """Infer within/between/inconsistent structure from subject coverage.

    The function works on deduplicated subject-level observations, not event
    rows.  A complete subject covering every level is ``within``; subjects
    restricted to one level with at least two represented levels are
    ``between``; all other non-empty structures are ``inconsistent``.  Empty
    data remains ``unknown`` so the UI can report a readiness issue instead of
    guessing.
    """

    levels = tuple(dict.fromkeys(str(level) for level in level_ids if str(level)))
    level_set = set(levels)
    subject_levels: dict[str, set[str]] = defaultdict(set)
    for assignment in tuple(assignments):
        if assignment.factor_id != factor_id:
            continue
        subject_id = str(assignment.subject_id).strip()
        level_id = str(assignment.level_id).strip()
        if subject_id and level_id in level_set:
            subject_levels[subject_id].add(level_id)

    subjects_total = len(subject_levels)
    missing_by_level = tuple(
        (level_id, sum(level_id not in values for values in subject_levels.values()))
        for level_id in levels
    )
    subjects_complete = sum(level_set.issubset(values) for values in subject_levels.values())
    completeness = FactorCompleteness(
        subjects_total=subjects_total,
        subjects_complete=subjects_complete,
        subjects_incomplete=subjects_total - subjects_complete,
        missing_by_level=missing_by_level,
    )
    if not subjects_total or not levels:
        factor_type: FactorType = "unknown"
    elif subjects_complete == subjects_total:
        factor_type = "within"
    elif all(len(values) <= 1 for values in subject_levels.values()) and len({
        next(iter(values)) for values in subject_levels.values() if values
    }) > 1:
        factor_type = "between"
    else:
        factor_type = "inconsistent"
    return FactorInference(factor_id, factor_type, levels, completeness)


class AnalysisScopeSpec(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )

    recording_ids: tuple[str, ...] = Field(default=(), alias="recordingIds")
    subject_ids: tuple[str, ...] = Field(default=(), alias="subjectIds")

    @field_validator("recording_ids", "subject_ids", mode="before")
    @classmethod
    def _normalise_ids(cls, value):
        if isinstance(value, str):
            value = (value,)
        return tuple(str(item).strip() for item in (value or ()) if str(item).strip())

    @model_validator(mode="after")
    def _unique_ids(self) -> "AnalysisScopeSpec":
        if len(self.recording_ids) != len(set(self.recording_ids)):
            raise ValueError("scope.recording_ids must be unique")
        if len(self.subject_ids) != len(set(self.subject_ids)):
            raise ValueError("scope.subject_ids must be unique")
        return self


class AnalysisMeasureSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str

    @field_validator("id")
    @classmethod
    def _measure_id_required(cls, value: str) -> str:
        value = str(value).strip()
        if not value:
            raise ValueError("measure.id is required")
        return value


class AnalysisFactorSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    within: tuple[str, ...] = ()
    between: tuple[str, ...] = ()
    inconsistent: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()

    @field_validator("within", "between", "inconsistent", "unknown", mode="before")
    @classmethod
    def _normalise_factor_ids(cls, value):
        if isinstance(value, str):
            value = (value,)
        return tuple(dict.fromkeys(str(item).strip() for item in (value or ()) if str(item).strip()))

    @model_validator(mode="after")
    def _disjoint_factor_ids(self) -> "AnalysisFactorSpec":
        groups = (self.within, self.between, self.inconsistent, self.unknown)
        flattened = tuple(item for group in groups for item in group)
        if len(flattened) != len(set(flattened)):
            raise ValueError("factors must not classify one factor more than once")
        return self


class AnalysisAggregationSpec(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )

    event_to_unit: str = Field(default="mean", alias="eventToUnit")
    unit_to_group: str = Field(default="mean", alias="unitToGroup")

    @field_validator("event_to_unit", "unit_to_group")
    @classmethod
    def _aggregation_required(cls, value: str) -> str:
        value = str(value).strip()
        if not value:
            raise ValueError("aggregation values must not be empty")
        return value


class AnalysisStatisticsSpec(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )

    method: str | None = None
    alternative: str = "two_sided"
    confidence_level: float = Field(default=0.95, alias="confidenceLevel")
    effect_size: bool = Field(default=True, alias="effectSize")

    @field_validator("confidence_level")
    @classmethod
    def _confidence_level_valid(cls, value: float) -> float:
        value = float(value)
        if not 0 < value < 1:
            raise ValueError("statistics.confidence_level must be between 0 and 1")
        return value


class AnalysisMissingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy: str = "complete_pairs"


class AnalysisDatasetValiditySpec(BaseModel):
    """Domain semantics used when materialising an analysis-ready dataset."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    zero_policy: str = "domain_default"
    missing_policy: str = "domain_default"
    not_applicable_policy: str = "preserve_na"

    @field_validator("zero_policy", "missing_policy", "not_applicable_policy")
    @classmethod
    def _policy_required(cls, value: str) -> str:
        value = str(value).strip()
        if not value:
            raise ValueError("dataset validity policies must not be empty")
        return value


class AnalysisDatasetExportSpec(BaseModel):
    """Export intent; no result bundle or inferential output is referenced."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )

    target: DatasetExportTarget = "general_csv"
    layout: DatasetLayout = "long"
    # Explicit names mirror the backend export profile.  ``target``/``layout``
    # remain compatibility spellings for the v2 payload.
    representation: DatasetLayout | None = None
    file_format: Literal["csv", "sav", "parquet"] = "csv"
    statistical_use: str = "descriptive"
    missing_encoding: Literal["blank", "NA", "NaN"] = "blank"
    include_long: bool = True
    include_wide: bool = False
    include_dictionary: bool = True
    include_exclusions: bool = True
    include_readme: bool = True
    include_manifest: bool = True
    include_scripts: bool = False


class AnalysisDatasetSpecV2(BaseModel):
    """Dataset-first Page9 contract (V2).

    It deliberately contains dimensions, measures, filters, validity and
    export metadata only.  Model/family/formula/p-value settings are absent so
    callers cannot accidentally turn this contract into an inferential runner.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )

    version: Literal[2] = 2
    scope: AnalysisScopeSpec
    dimensions: tuple[str, ...]
    measures: tuple[AnalysisMeasureSpec, ...]
    filters: dict[str, Any] = Field(default_factory=dict)
    aggregation: dict[str, str] = Field(default_factory=dict)
    validity: AnalysisDatasetValiditySpec = Field(default_factory=AnalysisDatasetValiditySpec)
    export: AnalysisDatasetExportSpec = Field(default_factory=AnalysisDatasetExportSpec)

    @field_validator("dimensions", mode="before")
    @classmethod
    def _normalise_dataset_dimensions(cls, value):
        if isinstance(value, str):
            value = (value,)
        return tuple(dict.fromkeys(str(item).strip() for item in (value or ()) if str(item).strip()))

    @field_validator("measures", mode="before")
    @classmethod
    def _normalise_dataset_measures(cls, value):
        if isinstance(value, (str, Mapping, AnalysisMeasureSpec)):
            value = (value,)
        normalised: list[AnalysisMeasureSpec] = []
        for item in value or ():
            if isinstance(item, AnalysisMeasureSpec):
                normalised.append(item)
            elif isinstance(item, Mapping):
                normalised.append(AnalysisMeasureSpec.model_validate(item))
            else:
                normalised.append(AnalysisMeasureSpec(id=str(item)))
        return tuple(normalised)

    @field_validator("aggregation", mode="before")
    @classmethod
    def _normalise_aggregation(cls, value):
        return {
            str(key).strip(): str(item).strip()
            for key, item in dict(value or {}).items()
            if str(key).strip() and str(item).strip()
        }

    @model_validator(mode="after")
    def _validate_dataset_shape(self) -> "AnalysisDatasetSpecV2":
        if not self.dimensions:
            raise ValueError("dataset dimensions must contain at least one identity dimension")
        identity_dimensions = {item.split(":", 1)[0] for item in self.dimensions}
        if not identity_dimensions.intersection({"subject", "recording", "session"}):
            raise ValueError(
                "dataset dimensions must contain an identity dimension: subject, recording or session"
            )
        if not self.measures:
            raise ValueError("dataset spec requires at least one measure")
        measure_ids = {measure.id for measure in self.measures}
        unknown_aggregations = set(self.aggregation) - measure_ids
        if unknown_aggregations:
            raise ValueError(
                "aggregation contains measures that are not selected: "
                + ", ".join(sorted(unknown_aggregations))
            )
        return self

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


class AnalysisSpecV1(BaseModel):
    """Serializable Page9 analysis intent, kept independent from recipe I/O."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )

    version: Literal[1] = 1
    scope: AnalysisScopeSpec
    measure: AnalysisMeasureSpec
    unit: tuple[str, ...] = ()
    factors: AnalysisFactorSpec = Field(default_factory=AnalysisFactorSpec)
    group_by: tuple[str, ...] = Field(default=(), alias="groupBy")
    filters: dict[str, Any] = Field(default_factory=dict)
    aggregation: AnalysisAggregationSpec = Field(default_factory=AnalysisAggregationSpec)
    statistics: AnalysisStatisticsSpec = Field(default_factory=AnalysisStatisticsSpec)
    missing: AnalysisMissingSpec = Field(default_factory=AnalysisMissingSpec)

    @field_validator("unit", "group_by", mode="before")
    @classmethod
    def _normalise_dimensions(cls, value):
        if isinstance(value, str):
            value = (value,)
        return tuple(dict.fromkeys(str(item).strip() for item in (value or ()) if str(item).strip()))

    @model_validator(mode="after")
    def _validate_dimensions(self) -> "AnalysisSpecV1":
        if not self.unit:
            raise ValueError("analysis unit must contain at least one dimension")
        if not set(self.group_by).issubset(set(self.unit) | {"aoi", "epoch", "factor"}):
            raise ValueError("groupBy contains an unsupported analysis dimension")
        return self

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


def build_analysis_spec(
    *,
    recording_ids: Iterable[str],
    subject_ids: Iterable[str],
    measure_id: str,
    unit: Iterable[str],
    factor_inferences: Iterable[FactorInference] = (),
    group_by: Iterable[str] = (),
    filters: Mapping[str, Any] | None = None,
    event_to_unit: str = "mean",
) -> AnalysisSpecV1:
    """Construct and validate the current Page9 intent in one place."""

    factor_groups: dict[str, list[str]] = {key: [] for key in ("within", "between", "inconsistent", "unknown")}
    for inference in tuple(factor_inferences):
        factor_groups[inference.factor_type].append(inference.factor_id)
    return AnalysisSpecV1(
        scope=AnalysisScopeSpec(
            recording_ids=tuple(recording_ids),
            subject_ids=tuple(subject_ids),
        ),
        measure=AnalysisMeasureSpec(id=measure_id),
        unit=tuple(unit),
        factors=AnalysisFactorSpec(**factor_groups),
        groupBy=tuple(group_by),
        filters=dict(filters or {}),
        aggregation=AnalysisAggregationSpec(eventToUnit=event_to_unit),
    )


def build_analysis_dataset_spec(
    *,
    recording_ids: Iterable[str],
    subject_ids: Iterable[str],
    measure_ids: Iterable[str],
    dimensions: Iterable[str],
    filters: Mapping[str, Any] | None = None,
    aggregation: Mapping[str, str] | None = None,
    export_target: DatasetExportTarget = "general_csv",
    export_layout: DatasetLayout = "long",
    file_format: Literal["csv", "sav", "parquet"] = "csv",
    statistical_use: str = "descriptive",
    missing_encoding: Literal["blank", "NA", "NaN"] = "blank",
    validity: AnalysisDatasetValiditySpec | None = None,
) -> AnalysisDatasetSpecV2:
    """Construct the dataset-first contract used by the visible Page9 UI."""

    selected_measures = tuple(
        AnalysisMeasureSpec(id=str(measure_id))
        for measure_id in dict.fromkeys(
            str(item).strip() for item in (measure_ids or ()) if str(item).strip()
        )
    )
    return AnalysisDatasetSpecV2(
        scope=AnalysisScopeSpec(
            recording_ids=tuple(recording_ids),
            subject_ids=tuple(subject_ids),
        ),
        dimensions=tuple(dimensions),
        measures=selected_measures,
        filters=dict(filters or {}),
        aggregation=dict(aggregation or {}),
        validity=validity or AnalysisDatasetValiditySpec(),
        export=AnalysisDatasetExportSpec(
            target=export_target,
            layout=export_layout,
            representation=(
                "analysis_ready" if export_layout == "long"
                else "psychology_wide" if export_layout == "wide"
                else export_layout
            ),
            file_format=file_format,
            statistical_use=statistical_use,
            missing_encoding=missing_encoding,
            include_long=export_layout in {"long", "analysis_ready", "fully_long"},
            include_wide=export_layout in {"wide", "psychology_wide"},
        ),
    )


# ---------------------------------------------------------------------------
# Page9 metric picker classification (presentation only).
#
# The registry keeps every metric.  These helpers only decide which registry
# metrics the Page9 picker offers for the current analysis row grain, and
# why a metric is disabled.  They do not change any metric definition.
# ---------------------------------------------------------------------------

PAGE9_METRIC_AVAILABLE = "available"
PAGE9_METRIC_CONDITION_ONLY = "condition_only"
PAGE9_METRIC_UNAVAILABLE = "unavailable"

_PAGE9_TRANSITION_UNSUPPORTED_REASON = "仅支持完全长表，标准表与宽表无法容纳"
_PAGE9_PICKER_HIDDEN_REASONS: dict[str, str] = {
    "aoi_radial_transition_graph": "图形输出，不进入 CSV",
    "aoi_transition_probability": _PAGE9_TRANSITION_UNSUPPORTED_REASON,
    "aoi_transition_count": _PAGE9_TRANSITION_UNSUPPORTED_REASON,
}
PAGE9_CONDITION_ONLY_METRIC_IDS: frozenset[str] = frozenset({
    "saccade_count",
    "saccade_duration_mean_ms",
    "saccade_amplitude_mean_deg",
    "saccade_peak_velocity_mean_deg_s",
    "blink_count",
    "blink_rate_hz",
    "scanpath_length_px",
    "gaze_dispersion_px",
    "pupil_mean_mm",
    "pupil_sd_mm",
    "pupil_change_mean_mm",
})
PAGE9_AOI_SPLIT_ONLY_METRIC_IDS: frozenset[str] = frozenset({
    "aoi_dwell_time_ms",
    "aoi_dwell_proportion",
    "aoi_entry_count",
})
PAGE9_CONDITION_ONLY_REASON = "条件整体值，按 AOI 拆分时会在每个 AOI 行重复；请用不拆 AOI 的粒度导出"
PAGE9_AOI_SPLIT_REQUIRED_REASON = "需要按 AOI 拆分的行粒度"
PAGE9_DEPENDENCY_HINT = "依赖 3D 视线方向 / 逐眼有效性，数据缺失时该列为空"
PAGE9_DEPENDENCY_HINT_METRIC_IDS: frozenset[str] = frozenset({
    "saccade_amplitude_mean_deg",
    "saccade_peak_velocity_mean_deg_s",
    "pupil_mean_mm",
    "pupil_sd_mm",
    "pupil_change_mean_mm",
})


def page9_metric_hidden_from_picker(metric_id: str) -> bool:
    """Return True for metrics that never appear in the CSV metric picker."""

    return str(metric_id or "").strip() in _PAGE9_PICKER_HIDDEN_REASONS


def classify_page9_metric(metric_id: str, *, aoi_split: bool) -> tuple[str, str]:
    """Classify one registry metric for the Page9 row grain.

    Returns ``(state, reason)`` where ``state`` is one of
    ``"available"``, ``"condition_only"`` or ``"unavailable"``.  ``reason`` is
    an empty string for available metrics and a Chinese explanation otherwise.
    """

    key = str(metric_id or "").strip()
    if key in _PAGE9_PICKER_HIDDEN_REASONS:
        return PAGE9_METRIC_UNAVAILABLE, _PAGE9_PICKER_HIDDEN_REASONS[key]
    if aoi_split and key in PAGE9_CONDITION_ONLY_METRIC_IDS:
        return PAGE9_METRIC_CONDITION_ONLY, PAGE9_CONDITION_ONLY_REASON
    if not aoi_split and key in PAGE9_AOI_SPLIT_ONLY_METRIC_IDS:
        return PAGE9_METRIC_UNAVAILABLE, PAGE9_AOI_SPLIT_REQUIRED_REASON
    return PAGE9_METRIC_AVAILABLE, ""


def page9_metric_dependency_hint(metric_id: str) -> str:
    """Muted tooltip hint for metrics that depend on optional sensor fields."""

    key = str(metric_id or "").strip()
    return PAGE9_DEPENDENCY_HINT if key in PAGE9_DEPENDENCY_HINT_METRIC_IDS else ""


# Single source of truth for the two researcher-facing CSV layouts.  Both the
# Export Center combo and the step-2 builder combo, and the export style
# buttons, are populated from this tuple.  Backend layouts such as
# ``per_metric_long`` remain supported but are intentionally not offered.
PAGE9_EXPORT_LAYOUT_CHOICES: tuple[tuple[str, str, str], ...] = (
    (
        "psychology_wide",
        "SPSS 宽表",
        "每个被试一行，SPSS 重复测量方差分析用",
    ),
    (
        "analysis_ready",
        "长表",
        "每条记录 × 水平（× AOI）一行，混合模型或 pandas groupby 用",
    ),
)
PAGE9_DEFAULT_EXPORT_LAYOUT = "psychology_wide"

_PAGE9_LAYOUT_DISPLAY_NAMES: dict[str, str] = {
    "psychology_wide": "SPSS 宽表",
    "analysis_ready": "长表",
    "per_metric_long": "每指标长表",
    "fully_long": "完全长表（审计）",
    "long": "长表",
    "wide": "SPSS 宽表",
}


def page9_layout_display_name(layout: str) -> str:
    """Chinese display name for an export layout value."""

    key = str(layout or "").strip()
    return _PAGE9_LAYOUT_DISPLAY_NAMES.get(key, key or "未选择")


def page9_layout_description(layout: str) -> str:
    """One-line muted explanation of a researcher-facing export layout."""

    key = str(layout or "").strip()
    for value, _name, description in PAGE9_EXPORT_LAYOUT_CHOICES:
        if value == key:
            return description
    return ""
