"""Canonical metric and preset definitions for the dataset-only Statistics API.

The registry is deliberately kept in the V01 application layer.  Adapters and
GUI DTOs project these definitions; they do not maintain a second list of
metric IDs or source-field aliases.  A definition can be unavailable even
when its name is known, which lets the UI explain a missing producer instead
of presenting a fake zero-valued result.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import math
from typing import Any


CAPABILITY_ALIASES: dict[str, tuple[str, ...]] = {
    # Event detection emits one interval table; subtype-specific producers
    # are therefore satisfied by the pinned event artifact itself.
    "fixations": ("fixations", "events"),
    "saccades": ("saccades", "saccade", "events"),
    "saccade": ("saccade", "saccades", "events"),
    "blinks": ("blinks", "blink", "events"),
    "blink": ("blink", "blinks", "events"),
}


def missing_capabilities(
    required: Iterable[str],
    available: Iterable[str],
) -> tuple[str, ...]:
    """Return required capabilities not satisfied by the source snapshot."""

    available_set = {str(item) for item in available}
    missing: list[str] = []
    for item in required:
        name = str(item)
        aliases = CAPABILITY_ALIASES.get(name, (name,))
        if not any(alias in available_set for alias in aliases):
            missing.append(name)
    return tuple(dict.fromkeys(missing))


# --------------------------------------------------------------------------
# Reserved output hooks & Calculation script interface (Q8-Q10 / forward-compatible seam)
#
# Some measures cannot be computed from the pinned artifacts yet: their
# producer is a separate feature/output pass or calculation script that will be
# written later.  Those metrics are *not* faked with placeholder values.
# Instead the registry names the hook that a future pass must register, and any
# attempt to consume the metric before that registration fails loudly.  This
# keeps the metric identity, unit and semantics frozen now while the
# computation arrives independently.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class MetricCalculationContext:
    """Canonical cell context passed to a registered metric calculation script."""

    metric_id: str
    source_field: str
    unit: str
    cell_summary: Mapping[str, Any]
    project_id: str = ""
    recording_id: str = ""
    condition_key: str = ""
    aoi_id: str = ""


@dataclass(frozen=True)
class MetricCalculationResult:
    """Normalized value + status returned by a metric calculation script."""

    value: float | int | None
    status: str = "OBSERVED"
    reason: str | None = None


MetricOutputProvider = Callable[[MetricCalculationContext], MetricCalculationResult | Mapping[str, Any] | float | int | None]

#: name -> provider callable.  A provider receives the canonical cell context
#: the future output pass defines and returns the metric value(s).
_METRIC_OUTPUT_HOOKS: dict[str, object] = {}


def metric_output_hook(name: str) -> object | None:
    """Return the registered provider for ``name`` (or ``None``)."""

    return _METRIC_OUTPUT_HOOKS.get(str(name or "").strip())


def require_metric_output_hook(name: str) -> object:
    """Return the provider for ``name`` or fail with a precise reason.

    Consuming a reserved metric before its output pass exists must be an
    explicit error: silently returning zero/None would look like a measurement.
    """

    token = str(name or "").strip()
    provider = _METRIC_OUTPUT_HOOKS.get(token)
    if provider is None:
        raise MetricOutputUnavailable(
            f"Metric output hook '{token}' has no provider yet; the producing "
            "output pass has not been implemented."
        )
    return provider


def evaluate_metric_output_hook(
    name: str,
    context: MetricCalculationContext,
) -> MetricCalculationResult:
    """Invoke the registered calculation script provider for ``name`` and normalize its return value."""

    provider = require_metric_output_hook(name)
    if not callable(provider):
        raise MetricOutputUnavailable(
            f"Metric output hook '{name}' is not callable."
        )
    try:
        raw = provider(context)
    except TypeError:
        raw = provider(context.cell_summary)
    if isinstance(raw, MetricCalculationResult):
        result = raw
    elif isinstance(raw, Mapping):
        result = MetricCalculationResult(
            value=raw.get("value"),
            status=str(raw.get("status") or ("OBSERVED" if raw.get("value") is not None else "MISSING")).upper(),
            reason=str(raw.get("reason") or "").strip() or None,
        )
    else:
        is_nan = isinstance(raw, float) and not math.isfinite(raw)
        if raw is None or is_nan:
            result = MetricCalculationResult(
                value=None,
                status="MISSING",
                reason="HOOK_RETURNED_NONE",
            )
        else:
            result = MetricCalculationResult(
                value=raw,
                status="OBSERVED",
                reason=None,
            )
    normalized_status = str(result.status or "OBSERVED").strip().upper()
    if normalized_status != "OBSERVED":
        return MetricCalculationResult(
            value=None,
            status=normalized_status,
            reason=result.reason or normalized_status,
        )
    return MetricCalculationResult(
        value=result.value,
        status="OBSERVED",
        reason=result.reason,
    )


class MetricOutputUnavailable(RuntimeError):
    """Raised when a reserved metric is consumed before its provider exists."""


@dataclass(frozen=True)
class MetricDefinition:
    metric_id: str
    display_name: str
    category: str
    unit: str
    value_type: str
    source_field: str
    required_features: tuple[str, ...] = ()
    supported_analysis_units: tuple[str, ...] = ()
    definition: str = ""
    denominator_semantics: str = ""
    availability: bool = True
    unavailable_reason: str | None = None
    version: str = "1"
    producer_version: str = "1"
    zero_semantics: str = "A measured zero is preserved as 0."
    missing_semantics: str = "No valid source observations is represented as MISSING."
    not_applicable_semantics: str = "A cell without the required source is represented as NOT_APPLICABLE."
    #: Name of the reserved output hook that will compute this metric's values.
    #: Empty means the built-in summary producer computes it today.  A metric
    #: with a hook may still be ``availability=False`` (producer absent), and
    #: consuming it must then fail via ``require_metric_output_hook`` instead of
    #: returning a fabricated value.
    output_hook: str = ""
    # Page9-facing semantic metadata.  Defaults are derived once from the
    #: registry identity so existing constructor call sites remain compatible.
    analysis_role: str | None = None
    dimension_scope: str | None = None
    supported_representations: tuple[str, ...] = (
        "analysis_ready", "psychology_wide", "fully_long"
    )
    default_aggregation: str | None = None
    measure_level: str | None = None
    output_kind: str = "scalar"

    def is_available(self) -> bool:
        """Return True if the built-in producer is available or its calculation script hook is registered."""

        if self.availability:
            return True
        if self.output_hook and metric_output_hook(self.output_hook) is not None:
            return True
        return False

    def __post_init__(self) -> None:
        if self.analysis_role is None:
            object.__setattr__(self, "analysis_role", "dependent")
        if self.dimension_scope is None:
            object.__setattr__(
                self,
                "dimension_scope",
                "aoi" if "aoi_membership" in self.required_features else "global",
            )
        if self.default_aggregation is None:
            explicit = {
                "fixation_duration_median_ms": "median",
                "fixation_duration_sd_ms": "standard_deviation",
                "aoi_dwell_time_ms": "sum",
            }
            aggregate = explicit.get(self.metric_id)
            if self.output_kind == "figure":
                aggregate = "none"
            elif aggregate is None:
                aggregate = "count" if self.value_type == "count" else "mean"
            object.__setattr__(self, "default_aggregation", aggregate)
        if self.measure_level is None:
            object.__setattr__(
                self,
                "measure_level",
                "nominal" if self.value_type in {"count", "figure"} else "scale",
            )


@dataclass(frozen=True)
class PresetDefinition:
    preset_id: str
    display_name: str
    description: str
    metric_ids: tuple[str, ...] = ()
    recommended_analysis_unit: str = "CELL_SUMMARY"
    figure_type: str = "table"
    required_features: tuple[str, ...] = ()
    scope: str = "INDIVIDUAL"
    version: str = "1"


class MetricRegistry:
    """Immutable lookup table used by validation, summaries and adapters."""

    def __init__(self, definitions: Iterable[MetricDefinition]) -> None:
        values = tuple(definitions)
        ids = [item.metric_id for item in values]
        if len(ids) != len(set(ids)):
            raise ValueError("metric IDs must be unique")
        self._definitions = values
        self._by_id = {item.metric_id: item for item in values}

    @property
    def definitions(self) -> tuple[MetricDefinition, ...]:
        return self._definitions

    def get(self, metric_id: str) -> MetricDefinition | None:
        return self._by_id.get(str(metric_id))

    def require(self, metric_id: str) -> MetricDefinition:
        item = self.get(metric_id)
        if item is None:
            raise KeyError(metric_id)
        return item

    def source_fields(self) -> dict[str, str]:
        return {item.metric_id: item.source_field for item in self._definitions}

    def units(self) -> dict[str, str]:
        return {item.metric_id: item.unit for item in self._definitions}

class PresetRegistry:
    """Versioned recipe templates projected by the adapter."""

    def __init__(self, definitions: Iterable[PresetDefinition], metrics: MetricRegistry) -> None:
        values = tuple(definitions)
        ids = [item.preset_id for item in values]
        if len(ids) != len(set(ids)):
            raise ValueError("preset IDs must be unique")
        for preset in values:
            for metric_id in preset.metric_ids:
                if metrics.get(metric_id) is None:
                    raise ValueError(f"preset '{preset.preset_id}' references unknown metric '{metric_id}'")
        self._definitions = values
        self._metrics = metrics

    @property
    def definitions(self) -> tuple[PresetDefinition, ...]:
        return self._definitions

    def availability(
        self,
        preset: PresetDefinition,
        capabilities: Iterable[str] | None = None,
    ) -> tuple[bool, str | None]:
        """Evaluate preset capability without touching project artifacts."""

        unavailable = [
            self._metrics.require(metric_id)
            for metric_id in preset.metric_ids
            if not self._metrics.require(metric_id).is_available()
        ]
        if unavailable:
            return False, unavailable[0].unavailable_reason or "A required metric is unavailable."
        if capabilities is not None:
            available_features = {str(item) for item in capabilities}
            missing = sorted(missing_capabilities(preset.required_features, available_features))
            if missing:
                return False, "Missing source capabilities: " + ", ".join(missing)
        return True, None


def build_metric_registry() -> MetricRegistry:
    """Return the V01 R1 metric registry.

    The values mirror the current cell-summary producer.  Metrics whose
    producer or denominator is not yet authoritative remain listed but
    unavailable; they must not be removed or represented by placeholder data.
    """

    return MetricRegistry(
        (
            MetricDefinition("fixation_count", "Fixation count", "Fixation", "events", "count", "fixation_count", ("events",), ("EVENT", "CELL_SUMMARY"), "Number of fixation events.", "selected events"),
            MetricDefinition("fixation_duration_mean_ms", "Mean fixation duration", "Fixation", "ms", "continuous", "fixation_duration_mean_ms", ("fixations",), ("EVENT", "CELL_SUMMARY"), "Arithmetic mean of fixation duration.", "valid fixations"),
            MetricDefinition("fixation_duration_median_ms", "Median fixation duration", "Fixation", "ms", "continuous", "fixation_duration_median_ms", ("fixations",), ("EVENT", "CELL_SUMMARY"), "Median fixation duration.", "valid fixations"),
            MetricDefinition("fixation_duration_sd_ms", "Fixation duration variability", "Fixation", "ms", "continuous", "fixation_duration_sd_ms", ("fixations",), ("EVENT", "CELL_SUMMARY"), "Standard deviation of fixation durations.", "valid fixations"),
            MetricDefinition("first_fixation_latency_ms", "Time to first fixation (TTFF)", "Fixation", "ms", "continuous", "first_fixation_latency_ms", ("fixations", "aoi_membership"), ("EVENT", "CELL_SUMMARY"), "Time to first fixation (TTFF): latency from stimulus onset or saved Epoch start to the start of the first fixation initiated at or after onset (excluding pre-onset carryover fixations; Holmqvist et al., 2011 §13.1.6).", "cells with a post-onset fixation", version="2", producer_version="2", zero_semantics="A zero is observed only when a fixation starts exactly at onset.", missing_semantics="Missing source timing is MISSING; a complete cell with no post-onset fixation is NOT_APPLICABLE."),
            MetricDefinition("saccade_count", "Saccade count", "Saccade", "events", "count", "n_saccades", ("saccades",), ("EVENT", "CELL_SUMMARY"), "Number of saccade events.", "selected events"),
            MetricDefinition("saccade_duration_mean_ms", "Mean saccade duration", "Saccade", "ms", "continuous", "saccade_duration_mean_ms", ("saccades",), ("EVENT", "CELL_SUMMARY"), "Arithmetic mean of saccade duration.", "valid saccades"),
            MetricDefinition("saccade_amplitude_mean_deg", "Mean saccade amplitude", "Saccade", "degrees", "continuous", "saccade_amplitude_mean_deg", ("saccades",), ("EVENT", "CELL_SUMMARY"), "Mean event start-to-end angular distance (Holmqvist et al., 2011 §10.2.1 Op. 1) in verified degrees, gaze-ray angular distance, or camera-intrinsic calibrated scene pixels.", "saccades with valid angular amplitude", version="2", producer_version="2", missing_semantics="Missing when no verified angular amplitude, gaze ray, or pinned camera intrinsics are available.", not_applicable_semantics="A cell with no saccade events is represented as NOT_APPLICABLE."),
            MetricDefinition("saccade_peak_velocity_mean_deg_s", "Mean peak saccade velocity", "Saccade", "deg/s", "continuous", "saccade_peak_velocity_mean_deg_s", ("saccades", "gaze"), ("EVENT", "CELL_SUMMARY"), "Mean per-event peak velocity after a 3-point median filter over contiguous gaze-ray samples.", "saccades with at least three contiguous angular velocity samples", version="2", producer_version="2", missing_semantics="Missing when gaze rays or sufficient contiguous timestamped samples are unavailable.", not_applicable_semantics="A cell with no saccade events is represented as NOT_APPLICABLE."),
            MetricDefinition("blink_count", "Blink count", "Blink", "events", "count", "n_blinks", ("events",), ("EVENT", "CELL_SUMMARY"), "Number of blink events.", "selected events"),
            MetricDefinition("blink_rate_hz", "Blink rate", "Blink", "Hz", "continuous", "blink_rate_hz", ("events",), ("CELL_SUMMARY",), "Blinks per second of represented duration.", "represented duration"),
            MetricDefinition("aoi_dwell_time_ms", "AOI total dwell time", "AOI engagement", "ms", "continuous", "aoi_dwell_time_ms", ("aoi_membership", "fixations"), ("CELL_SUMMARY",), "Total fixation-based dwell time: sum of full durations of unique valid fixations assigned to this AOI (excluding within-AOI saccades; Holmqvist et al., 2011 §11.4.7).", "mapped fixation duration", version="2", producer_version="2", default_aggregation="sum", dimension_scope="aoi", missing_semantics="Missing when source-pinned effective fixation AOI or fixation duration is unavailable."),
            MetricDefinition("aoi_radial_transition_graph", "Radial Transition Graph (RTGCT)", "AOI engagement", "figure", "figure", "aoi_radial_transition_graph", ("events", "fixations", "aoi_membership", "effective_fixation_assignment"), ("CELL_SUMMARY",), "Directed AOI transition graph with dwell-weighted node sectors, unique fixation counts, and source-normalized transition probabilities. Values are projected from immutable AOI condition summaries.", "per-source, per-condition mapped fixation transitions", version="1.0.0", producer_version="1.0.0", dimension_scope="aoi", default_aggregation="none", measure_level="nominal", supported_representations=(), missing_semantics="Unavailable unless the selected source has a verified pinned effective fixation-to-AOI assignment.", output_kind="figure"),
            MetricDefinition("aoi_dwell_proportion", "AOI dwell proportion", "AOI engagement", "ratio", "continuous", "aoi_dwell_proportion", ("aoi_membership", "fixations"), ("CELL_SUMMARY",), "Total fixation-based dwell time for this AOI divided by total valid fixation dwell across all AOIs including Outside_AOI (excluding only UNMAPPED invalid fixations).", "all mapped fixation dwell", version="2", producer_version="2", default_aggregation="mean", dimension_scope="aoi", not_applicable_semantics="No mapped fixation dwell yields NOT_APPLICABLE."),
            MetricDefinition("aoi_entry_count", "AOI entry count", "AOI engagement", "entries", "count", "aoi_entry_count", ("aoi_membership", "fixations"), ("CELL_SUMMARY",), "Count entries into this AOI in the ordered unique fixation AOI sequence; UNMAPPED breaks the sequence.", "selected AOI sequence", version="2", producer_version="2", dimension_scope="aoi"),
            MetricDefinition("aoi_transition_probability", "AOI transition probability", "Transitions", "probability", "continuous", "aoi_transition_probability", ("aoi_membership", "fixations"), ("CELL_SUMMARY",), "Directed from_AOI to_AOI transition probability; denominator is all outgoing transitions from the source AOI.", "outgoing transitions from from_aoi", version="2", producer_version="2", dimension_scope="aoi", supported_representations=("fully_long",)),
            MetricDefinition("aoi_transition_count", "AOI transition count", "Transitions", "transitions", "count", "aoi_transition_count", ("aoi_membership", "fixations"), ("CELL_SUMMARY",), "Directed from_AOI to_AOI transition count between adjacent mapped fixation AOI runs.", "observed directed transition edges", version="2", producer_version="2", dimension_scope="aoi", supported_representations=("fully_long",)),
            MetricDefinition("scanpath_length_px", "Scanpath length", "Gaze geometry", "px", "continuous", "scanpath_length_px", ("gaze", "fixations"), ("FRAME", "CELL_SUMMARY"), "Ordered fixation-centroid path length in scene-frame pixels; UNMAPPED fixations remain in the path.", "unique fixations with valid centroids", version="2", producer_version="2"),
            MetricDefinition("gaze_dispersion_px", "Gaze dispersion", "Gaze geometry", "px", "continuous", "gaze_dispersion_px", ("gaze",), ("FRAME", "CELL_SUMMARY"), "Epoch-wide population RMS radial dispersion of valid scene-frame gaze samples.", "valid scene-frame gaze samples", version="2", producer_version="2"),
            MetricDefinition("pupil_mean_mm", "Mean pupil diameter", "Pupil", "mm", "continuous", "pupil_mean_mm", ("pupil",), ("FRAME", "CELL_SUMMARY"), "Mean of combined left/right pupil diameters in millimeters after validity and blink/occlusion filtering (±20 ms blink-edge margin).", "valid pupil samples", version="3", producer_version="3", missing_semantics="Missing when per-eye validity or occlusion status is unavailable."),
            MetricDefinition("pupil_sd_mm", "Pupil diameter variability", "Pupil", "mm", "continuous", "pupil_sd_mm", ("pupil",), ("FRAME", "CELL_SUMMARY"), "Sample standard deviation of combined valid pupil samples outside blinks (±20 ms blink-edge margin).", "valid pupil samples", version="3", producer_version="3", missing_semantics="Missing when per-eye validity or occlusion status is unavailable."),
            MetricDefinition("pupil_change_rate_mean_mm_s", "Mean pupil change rate", "Pupil", "mm/s", "continuous", "pupil_change_rate_mean_mm_s", ("pupil",), ("FRAME", "CELL_SUMMARY"), "Mean absolute pupil diameter change rate (|Δp|/Δt) across contiguous valid same-eye-mode sample pairs outside blinks (±20 ms margin) without gaps over 2.5× median sampling interval.", "contiguous valid same-eye-mode pupil pairs", version="3", producer_version="3", missing_semantics="Missing when pupil validity or contiguous same-eye-mode sample timestamps are unavailable."),
        )
    )


def build_preset_registry(metrics: MetricRegistry | None = None) -> PresetRegistry:
    metrics = metrics or build_metric_registry()
    return PresetRegistry(
        (
            PresetDefinition("fixation_descriptives", "Fixation descriptives", "Fixation count and duration summaries.", ("fixation_count", "fixation_duration_mean_ms", "fixation_duration_median_ms", "fixation_duration_sd_ms"), required_features=("events", "fixations")),
            PresetDefinition("aoi_engagement_by_epoch", "AOI engagement by Epoch", "AOI dwell and transition summaries by pinned Epoch labels.", ("aoi_dwell_time_ms", "aoi_entry_count", "aoi_transition_count", "aoi_transition_probability"), required_features=("aoi_membership", "epochs")),
            PresetDefinition("custom_recipe", "Custom recipe", "Choose any available metric and source policy."),
        ),
        metrics,
    )
