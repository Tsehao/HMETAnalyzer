"""events_summary: one event detection run of a recording."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.api.contracts import GetEventRunQASummaryRequest, ListEventRunsRequest

from ..context import ToolContext
from ..errors import ToolError
from ..registry import ToolSpec
from ..schemas import NumberSummary, ToolResult, summarize, to_utc


class EventsSummaryInput(BaseModel):
    """Recording to summarise and, optionally, which of its event runs."""

    model_config = ConfigDict(extra="forbid")

    recording_id: str = Field(..., description="Recording identifier from recordings_list.")
    event_run_id: Optional[str] = Field(
        None,
        description="Event run identifier from recording_detail. Omit to use the most recent run.",
    )


class EventMetricItem(BaseModel):
    """One quality metric of an event run."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Metric identifier.")
    display_name: str = Field(..., description="Metric name shown to the user.")
    value: Optional[float] = Field(None, description="Metric value in the unit given by unit, or null.")
    unit: Optional[str] = Field(None, description="Unit of value, or null when the metric is unitless.")
    available: bool = Field(..., description="False when the metric could not be computed for this run.")


class EventsSummaryOutput(ToolResult):
    event_run_id: str = Field(..., description="Event run that was summarised.")
    algorithm_id: str = Field(..., description="Event detection algorithm identifier.")
    algorithm_version: str = Field(..., description="Algorithm version that produced the run.")
    input_data_kind: str = Field(..., description="Kind of input data the run used, for example canonical_raw.")
    input_preprocess_run_id: Optional[str] = Field(None, description="Preprocessing run used as input, or null.")
    total_events: int = Field(..., ge=0, description="Total number of detected events.")
    event_counts: dict[str, int] = Field(..., description="Number of events for each event type.")
    duration_summary_ms: dict[str, float] = Field(..., description="Event duration statistics in milliseconds, keyed by name.")
    fixation_duration_ms: NumberSummary = Field(..., description="Summary of fixation durations in milliseconds.")
    saccade_amplitude: NumberSummary = Field(..., description="Summary of saccade amplitudes, in the unit given by saccade_amplitude_unit.")
    saccade_amplitude_unit: Optional[str] = Field(None, description="Unit of saccade_amplitude: normally deg; px when angles are unavailable; null if there are no saccades.")
    saccade_peak_velocity: NumberSummary = Field(..., description="Summary of saccade peak velocities, in the unit given by saccade_peak_velocity_unit.")
    saccade_peak_velocity_unit: Optional[str] = Field(None, description="Unit of saccade_peak_velocity: normally deg/s; px/s when angles are unavailable; null if there are no saccades.")
    quality_metrics: list[EventMetricItem] = Field(..., description="Quality metrics reported for this run.")


def _kinematics(qa, values_field: str, unit_field: str, deg_field: str, deg_unit: str):
    """Return saccade values in degrees when Core has them, else in the detector's own unit.

    Core fills the ``*_deg`` lists for angular detectors and, for spatial (pixel)
    detectors, with angles converted through the device camera model.  Only when
    no angles exist (no camera model) do the pixel values come back, with their unit.
    """
    in_degrees = list(getattr(qa, deg_field, None) or [])
    if in_degrees:
        return in_degrees, deg_unit
    values = list(getattr(qa, values_field, None) or [])
    return values, (getattr(qa, unit_field, None) if values else None)


def _events_summary(ctx: ToolContext, params: EventsSummaryInput) -> EventsSummaryOutput:
    runs = list(
        ctx.engine.list_event_runs(
            ListEventRunsRequest(project_id=ctx.project_id, recording_id=params.recording_id)
        ).event_runs
    )
    if not runs:
        raise ToolError("not_ready", "Recording has no event runs yet; run event detection first.")
    if params.event_run_id is None:
        run = max(runs, key=lambda item: to_utc(item.created_at_utc))
    else:
        matches = [item for item in runs if item.event_run_id == params.event_run_id]
        if not matches:
            raise ToolError(
                "not_found",
                f"Event run '{params.event_run_id}' was not found for recording '{params.recording_id}'.",
            )
        run = matches[0]

    qa = ctx.engine.get_event_run_qa_summary(
        GetEventRunQASummaryRequest(
            project_id=ctx.project_id,
            recording_id=params.recording_id,
            event_run_id=run.event_run_id,
        )
    )
    amplitudes, amplitude_unit = _kinematics(
        qa, "saccade_amplitudes", "saccade_amplitude_unit", "saccade_amplitudes_deg", "deg"
    )
    velocities, velocity_unit = _kinematics(
        qa, "saccade_peak_velocities", "saccade_peak_velocity_unit", "saccade_peak_velocities_deg_s", "deg/s"
    )
    return EventsSummaryOutput(
        event_run_id=run.event_run_id,
        algorithm_id=qa.algorithm_id,
        algorithm_version=qa.algorithm_version,
        input_data_kind=qa.input_data_kind,
        input_preprocess_run_id=qa.input_preprocess_run_id,
        total_events=qa.total_events,
        event_counts=dict(qa.event_counts),
        duration_summary_ms=dict(qa.duration_summary_ms),
        fixation_duration_ms=summarize(qa.fixation_durations_ms),
        saccade_amplitude=summarize(amplitudes),
        saccade_amplitude_unit=amplitude_unit,
        saccade_peak_velocity=summarize(velocities),
        saccade_peak_velocity_unit=velocity_unit,
        quality_metrics=[
            EventMetricItem(
                name=metric.metric_name,
                display_name=metric.display_name,
                value=metric.value,
                unit=metric.unit,
                available=metric.available,
            )
            for metric in qa.quality_metrics
        ],
    )


EVENTS_SUMMARY = ToolSpec(
    name="events_summary",
    description=(
        "Summarise one event detection run of a recording: the algorithm and version, event counts by type, "
        "event duration statistics in milliseconds, fixation durations in milliseconds, saccade amplitudes and "
        "peak velocities with their unit (normally deg and deg/s; px and px/s only when the device has no camera "
        "model), and quality metrics. Always read the unit fields before comparing saccade values. If event_run_id is omitted "
        "the most recent run is used. Call recording_detail first to see which runs exist."
    ),
    risk="read",
    input_model=EventsSummaryInput,
    output_model=EventsSummaryOutput,
    handler=_events_summary,
)
