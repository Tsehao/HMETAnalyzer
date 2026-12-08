"""statistics_datasets_list and statistics_table: analysis datasets and their rows."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.api.contracts import GetAnalysisDatasetPreviewRequest, ListAnalysisDatasetSummariesRequest

from ..context import ToolContext
from ..registry import ToolSpec
from ..schemas import PageInput, ToolResult, json_safe, next_cursor_for, parse_cursor

_SCAN_PAGE = 500


def count_dataset_summaries(ctx: ToolContext) -> int:
    """Count every analysis dataset of the project by paging through the summaries."""
    total = 0
    offset = 0
    while True:
        page = ctx.engine.list_analysis_dataset_summaries(
            ListAnalysisDatasetSummariesRequest(project_id=ctx.project_id, limit=_SCAN_PAGE, offset=offset)
        )
        total += len(page)
        if len(page) < _SCAN_PAGE:
            return total
        offset += _SCAN_PAGE


class StatisticsDatasetsListInput(PageInput):
    """Paging only; the project is fixed by the session."""


class DatasetItem(BaseModel):
    """Summary of one analysis dataset."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: str = Field(..., description="Dataset identifier; pass it to statistics_table to read rows.")
    participant_id: str = Field(..., description="Participant identifier of the dataset.")
    recording_count: Optional[int] = Field(None, ge=0, description="Number of recordings in the dataset, or null if unknown.")
    row_count: Optional[int] = Field(None, ge=0, description="Number of rows in the dataset, or null if unknown.")
    excluded_row_count: Optional[int] = Field(None, ge=0, description="Number of rows excluded by validity rules, or null.")
    missing_ratio: Optional[float] = Field(None, ge=0.0, le=1.0, description="Share of missing values, from 0 to 1; null if unknown.")
    status: str = Field(..., description="Build status of the dataset.")
    quality_status: str = Field(..., description="Quality status of the dataset.")
    metric_ids: list[str] = Field(..., description="Identifiers of the metrics in the dataset.")


class StatisticsDatasetsListOutput(ToolResult):
    items: list[DatasetItem] = Field(..., description="Dataset summaries in this page.")
    total: Optional[int] = Field(
        None,
        ge=0,
        description="Total number of datasets, or null because the engine does not report it for summaries.",
    )
    next_cursor: Optional[str] = Field(
        None,
        description="Cursor for the next page, or null. Set when this page was full; the next page may still be empty.",
    )


def _statistics_datasets_list(ctx: ToolContext, params: StatisticsDatasetsListInput) -> StatisticsDatasetsListOutput:
    offset = parse_cursor(params.cursor)
    page = ctx.engine.list_analysis_dataset_summaries(
        ListAnalysisDatasetSummariesRequest(project_id=ctx.project_id, limit=params.limit, offset=offset)
    )
    items = [
        DatasetItem(
            dataset_id=summary.dataset_id,
            participant_id=summary.participant_id,
            recording_count=summary.recording_count,
            row_count=summary.row_count,
            excluded_row_count=summary.excluded_row_count,
            missing_ratio=summary.missing_ratio,
            status=summary.status,
            quality_status=summary.quality_status,
            metric_ids=list(summary.metric_ids),
        )
        for summary in page
    ]
    next_offset = offset + len(items)
    return StatisticsDatasetsListOutput(
        items=items,
        total=None,
        next_cursor=next_cursor_for(next_offset, len(items) == params.limit),
    )


STATISTICS_DATASETS_LIST = ToolSpec(
    name="statistics_datasets_list",
    description=(
        "List the analysis datasets (statistics tables) of the project, one page at a time. Each item gives the "
        "participant, recording and row counts, missing ratio from 0 to 1, status and metric IDs. Use it to find "
        "a dataset_id before calling statistics_table. Pass next_cursor back as cursor to read the next page."
    ),
    risk="read",
    input_model=StatisticsDatasetsListInput,
    output_model=StatisticsDatasetsListOutput,
    handler=_statistics_datasets_list,
)


class StatisticsTableInput(PageInput):
    """One page of rows from one analysis dataset."""

    dataset_id: str = Field(..., description="Dataset identifier from statistics_datasets_list.")
    columns: Optional[list[str]] = Field(
        None,
        max_length=50,
        description="Column names to return, at most 50. Omit to return all columns.",
    )


class StatisticsTableOutput(ToolResult):
    columns: list[str] = Field(..., description="Column names of the returned rows, in table order.")
    rows: list[dict[str, Any]] = Field(
        ...,
        description="Rows of this page keyed by column name. NaN and infinite numbers are returned as null.",
    )
    total_rows: int = Field(..., ge=0, description="Total number of rows in the dataset.")
    next_cursor: Optional[str] = Field(None, description="Cursor for the next page, or null when no rows remain.")


def _statistics_table(ctx: ToolContext, params: StatisticsTableInput) -> StatisticsTableOutput:
    offset = parse_cursor(params.cursor)
    page = ctx.engine.get_analysis_dataset_preview(
        GetAnalysisDatasetPreviewRequest(
            project_id=ctx.project_id,
            dataset_id=params.dataset_id,
            offset=offset,
            limit=params.limit,
            columns=params.columns,
        )
    )
    rows = [{str(key): json_safe(value) for key, value in row.items()} for row in page.rows]
    next_offset = offset + len(rows)
    more = bool(rows) and (bool(page.has_more) or next_offset < page.total_rows)
    return StatisticsTableOutput(
        columns=list(page.columns),
        rows=rows,
        total_rows=page.total_rows,
        next_cursor=next_cursor_for(next_offset, more),
    )


STATISTICS_TABLE = ToolSpec(
    name="statistics_table",
    description=(
        "Read one page of rows from an analysis dataset. Use columns to request only the fields you need, and "
        "keep limit at or below 200 rows per page. Missing or undefined numbers are returned as null. Keep "
        "passing next_cursor as cursor until it is null."
    ),
    risk="read",
    input_model=StatisticsTableInput,
    output_model=StatisticsTableOutput,
    handler=_statistics_table,
)
