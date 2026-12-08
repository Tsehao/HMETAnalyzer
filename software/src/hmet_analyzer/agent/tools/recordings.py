"""recordings_list and recording_detail: recording metadata, event runs and preprocessing runs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.api.contracts import GetRecordingRequest, ListEventRunsRequest, ListRecordingsRequest, RecordingDetail

from ..context import ToolContext
from ..registry import ToolSpec
from ..schemas import PageInput, ToolResult, iso_utc, next_cursor_for, parse_cursor, size_mb

PREPROCESSING_KEYS = ("run_id", "preprocess_run_id", "method_id", "method", "status", "created_at_utc")


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


class RecordingSummary(BaseModel):
    """Metadata of one recording, shared by the list and the detail tool."""

    model_config = ConfigDict(extra="forbid")

    recording_id: str = Field(..., description="Recording identifier; pass it to recording_detail or events_summary.")
    participant_id: Optional[str] = Field(None, description="Participant identifier, or null when none is set.")
    status: str = Field(..., description="Processing status of the recording package, for example ready or blocked.")
    adapter_id: str = Field(..., description="Identifier of the device adapter that imported the recording.")
    created_at_utc: str = Field(..., description="Import time of the recording, ISO 8601 UTC.")
    gaze_samples: int = Field(..., ge=0, description="Number of gaze samples in the recording.")
    scene_frames: Optional[int] = Field(None, ge=0, description="Number of scene camera frames, or null when there is no scene video.")
    size_mb: float = Field(..., ge=0, description="Size of the recording package including derived files, in megabytes.")


def recording_summary(detail: RecordingDetail) -> RecordingSummary:
    return RecordingSummary(
        recording_id=detail.recording_id,
        participant_id=detail.participant_id,
        status=_enum_value(detail.status),
        adapter_id=detail.adapter_id,
        created_at_utc=iso_utc(detail.created_at_utc),
        gaze_samples=detail.gaze_rows_total,
        scene_frames=detail.scene_frames_total,
        size_mb=size_mb(detail.size_bytes),
    )


class RecordingsListInput(PageInput):
    """Paging only; the project is fixed by the session."""


class RecordingsListOutput(ToolResult):
    items: list[RecordingSummary] = Field(..., description="Recordings in this page.")
    total: int = Field(..., ge=0, description="Total number of recordings in the project.")
    next_cursor: Optional[str] = Field(None, description="Cursor for the next page, or null when this is the last page.")


def _recordings_list(ctx: ToolContext, params: RecordingsListInput) -> RecordingsListOutput:
    offset = parse_cursor(params.cursor)
    response = ctx.engine.list_recordings(
        ListRecordingsRequest(project_id=ctx.project_id, limit=params.limit, offset=offset)
    )
    items = [recording_summary(detail) for detail in response.recordings]
    next_offset = offset + len(items)
    more = bool(items) and next_offset < response.total_count
    return RecordingsListOutput(
        items=items,
        total=response.total_count,
        next_cursor=next_cursor_for(next_offset, more),
    )


RECORDINGS_LIST = ToolSpec(
    name="recordings_list",
    description=(
        "List the recordings of the active project, one page at a time. Each item gives the participant, adapter, "
        "processing status, gaze sample count, scene frame count and package size in megabytes. Use "
        "recording_detail for the event and preprocessing runs of one recording. Pass next_cursor back as cursor "
        "to read the next page."
    ),
    risk="read",
    input_model=RecordingsListInput,
    output_model=RecordingsListOutput,
    handler=_recordings_list,
)


def preprocessing_runs(ctx: ToolContext, recording_id: str) -> list[dict[str, Optional[str]]]:
    """Preprocessing runs of a recording, keeping only the known keys with string values."""
    rows = ctx.engine.list_preprocessing_runs(ctx.project_id, recording_id) or []
    result: list[dict[str, Optional[str]]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        result.append(
            {
                key: (None if row[key] is None else str(row[key]))
                for key in PREPROCESSING_KEYS
                if key in row
            }
        )
    return result


class RecordingDetailInput(BaseModel):
    """Recording to describe."""

    model_config = ConfigDict(extra="forbid")

    recording_id: str = Field(..., description="Recording identifier from recordings_list.")


class EventRunItem(BaseModel):
    """One event detection run of a recording."""

    model_config = ConfigDict(extra="forbid")

    event_run_id: str = Field(..., description="Event run identifier; pass it to events_summary.")
    algorithm_id: str = Field(..., description="Event detection algorithm identifier.")
    algorithm_version: str = Field(..., description="Algorithm version that produced the run.")
    created_at_utc: str = Field(..., description="Time the run was created, ISO 8601 UTC.")
    total_events: int = Field(..., ge=0, description="Number of events the run detected.")
    input_data_kind: str = Field(..., description="Kind of input data the run used, for example canonical_raw.")
    status: str = Field(..., description="Status of the run, for example completed.")


class RecordingDetailOutput(ToolResult, RecordingSummary):
    data_version: Optional[str] = Field(None, description="Data version of the recording, or null when not recorded.")
    event_runs: list[EventRunItem] = Field(..., description="Event detection runs of this recording.")
    preprocessing_runs: list[dict[str, Optional[str]]] = Field(
        ...,
        description="Preprocessing runs of this recording. Keys are run_id, method_id, status and created_at_utc where available.",
    )


def _recording_detail(ctx: ToolContext, params: RecordingDetailInput) -> RecordingDetailOutput:
    detail = ctx.engine.get_recording_detail(
        GetRecordingRequest(project_id=ctx.project_id, recording_id=params.recording_id)
    )
    runs = ctx.engine.list_event_runs(
        ListEventRunsRequest(project_id=ctx.project_id, recording_id=params.recording_id)
    ).event_runs
    summary = recording_summary(detail)
    return RecordingDetailOutput(
        **summary.model_dump(),
        data_version=detail.data_version,
        event_runs=[
            EventRunItem(
                event_run_id=run.event_run_id,
                algorithm_id=run.algorithm_id,
                algorithm_version=run.algorithm_version,
                created_at_utc=iso_utc(run.created_at_utc),
                total_events=run.total_events,
                input_data_kind=run.input_data_kind,
                status=run.status,
            )
            for run in runs
        ],
        preprocessing_runs=preprocessing_runs(ctx, params.recording_id),
    )


RECORDING_DETAIL = ToolSpec(
    name="recording_detail",
    description=(
        "Return the metadata of one recording together with its event detection runs and preprocessing runs. "
        "Use it to check which analysis results exist before answering questions about events or preprocessing. "
        "Sample counts are counts, and the package size is in megabytes."
    ),
    risk="read",
    input_model=RecordingDetailInput,
    output_model=RecordingDetailOutput,
    handler=_recording_detail,
)
