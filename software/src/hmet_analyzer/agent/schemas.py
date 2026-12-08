"""Shared output conventions for agent tools: schema version, paging, numeric summaries."""

from __future__ import annotations

import math
import re
import statistics
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from pydantic import BaseModel, ConfigDict, Field

from .errors import ToolError

SCHEMA_VERSION = "hmet-tool/1"
DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200

_CURSOR_RE = re.compile(r"^[0-9]{1,18}$")


class ToolResult(BaseModel):
    """Base class for every tool output."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(
        SCHEMA_VERSION,
        description="Result schema version. Currently 'hmet-tool/1'.",
    )


class PageInput(BaseModel):
    """Paging fields shared by list tools."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(
        DEFAULT_PAGE_LIMIT,
        ge=1,
        le=MAX_PAGE_LIMIT,
        description="Maximum number of items to return in this page (1 to 200, default 50).",
    )
    cursor: Optional[str] = Field(
        None,
        description=(
            "Decimal offset taken from next_cursor of the previous page. "
            "Omit or pass null for the first page."
        ),
    )


class NumberSummary(BaseModel):
    """Summary of a numeric list; all statistics are null when count is 0."""

    model_config = ConfigDict(extra="forbid")

    count: int = Field(..., ge=0, description="Number of finite values that were summarised.")
    mean: Optional[float] = Field(None, description="Arithmetic mean, 3 decimals; null when count is 0.")
    median: Optional[float] = Field(None, description="Median, 3 decimals; null when count is 0.")
    p10: Optional[float] = Field(None, description="10th percentile (nearest rank), 3 decimals; null when count is 0.")
    p90: Optional[float] = Field(None, description="90th percentile (nearest rank), 3 decimals; null when count is 0.")
    min: Optional[float] = Field(None, description="Smallest value, 3 decimals; null when count is 0.")
    max: Optional[float] = Field(None, description="Largest value, 3 decimals; null when count is 0.")


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _round(value: float) -> float:
    return round(float(value), 3)


def _nearest_rank(sorted_values: list[float], percent: int) -> float:
    n = len(sorted_values)
    rank = -((-percent * n) // 100)  # ceil(percent * n / 100) in integers
    return sorted_values[min(max(rank - 1, 0), n - 1)]


def summarize(values: Iterable[Any]) -> NumberSummary:
    """Summarise numbers; NaN, infinities and non-numbers are skipped."""
    finite = sorted(float(v) for v in values if _is_finite_number(v))
    if not finite:
        return NumberSummary(count=0)
    return NumberSummary(
        count=len(finite),
        mean=_round(statistics.fmean(finite)),
        median=_round(statistics.median(finite)),
        p10=_round(_nearest_rank(finite, 10)),
        p90=_round(_nearest_rank(finite, 90)),
        min=_round(finite[0]),
        max=_round(finite[-1]),
    )


def parse_cursor(cursor: Optional[str]) -> int:
    """Turn a page cursor into an offset; None means the first page."""
    if cursor is None:
        return 0
    if not _CURSOR_RE.fullmatch(cursor):
        raise ToolError(
            "invalid_argument",
            "cursor must be a decimal offset copied from next_cursor, or omitted.",
        )
    return int(cursor)


def next_cursor_for(next_offset: int, more: bool) -> Optional[str]:
    """Return the cursor for the following page, or None when there is none."""
    return str(next_offset) if more else None


def to_utc(value: datetime) -> datetime:
    """Return a timezone-aware UTC datetime; naive values are taken as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def iso_utc(value: datetime) -> str:
    """Format a datetime as an ISO 8601 UTC string."""
    return to_utc(value).isoformat()


def size_mb(size_bytes: int) -> float:
    """Convert bytes to mebibytes, rounded to 1 decimal."""
    return round(size_bytes / 1024 / 1024, 1)


def json_safe(value: Any) -> Any:
    """Make one table cell JSON-safe: NaN and infinities become None, other objects become str."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return str(value)


def sanitize_json(value: Any) -> Any:
    """Recursively replace non-finite floats with None so the result is strict JSON."""
    if isinstance(value, dict):
        return {key: sanitize_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_json(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
