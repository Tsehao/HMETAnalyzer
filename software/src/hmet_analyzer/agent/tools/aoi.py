"""aoi_list: AOI definitions in the project library."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..context import ToolContext
from ..registry import ToolSpec
from ..schemas import PageInput, ToolResult, next_cursor_for, parse_cursor


def list_aoi_definitions(ctx: ToolContext) -> list[Any]:
    """Return every AOI definition of the project library."""
    return list(ctx.engine.list_aois(ctx.project_id))


def aoi_kind(aoi: Any) -> str:
    """'semantic' for a label-only taxonomy entry, otherwise 'photo' (image-based AOI)."""
    return "semantic" if aoi.semantic_label and not aoi.references else "photo"


class AoiListInput(PageInput):
    """Paging only; the project is fixed by the session."""


class AoiItem(BaseModel):
    """One AOI definition."""

    model_config = ConfigDict(extra="forbid")

    aoi_id: str = Field(..., description="AOI identifier.")
    name: str = Field(..., description="AOI name shown to the user.")
    description: str = Field(..., description="AOI description; empty string when none was entered.")
    enabled: bool = Field(..., description="True when the AOI is enabled for analysis.")
    kind: str = Field(..., description="'photo' for an image-based AOI, 'semantic' for a label-only taxonomy entry.")
    semantic_label: Optional[str] = Field(None, description="Semantic label of the AOI, or null.")
    reference_count: int = Field(..., ge=0, description="Number of reference images attached to the AOI.")
    parent_aoi_id: Optional[str] = Field(None, description="Parent AOI identifier, or null for a top-level AOI.")


class AoiListOutput(ToolResult):
    items: list[AoiItem] = Field(..., description="AOI definitions in this page.")
    total: int = Field(..., ge=0, description="Total number of AOI definitions in the project library.")
    next_cursor: Optional[str] = Field(None, description="Cursor for the next page, or null when this is the last page.")


def _aoi_list(ctx: ToolContext, params: AoiListInput) -> AoiListOutput:
    offset = parse_cursor(params.cursor)
    all_aois = list_aoi_definitions(ctx)
    page = all_aois[offset : offset + params.limit]
    items = [
        AoiItem(
            aoi_id=aoi.aoi_id,
            name=aoi.name,
            description=aoi.description or "",
            enabled=aoi.enabled,
            kind=aoi_kind(aoi),
            semantic_label=aoi.semantic_label,
            reference_count=len(aoi.references),
            parent_aoi_id=aoi.parent_aoi_id,
        )
        for aoi in page
    ]
    next_offset = offset + len(items)
    more = bool(items) and next_offset < len(all_aois)
    return AoiListOutput(items=items, total=len(all_aois), next_cursor=next_cursor_for(next_offset, more))


AOI_LIST = ToolSpec(
    name="aoi_list",
    description=(
        "List the AOI (area of interest) definitions in the project library, one page at a time. Each item gives "
        "its name, whether it is enabled, its kind ('photo' or 'semantic'), semantic label, reference image count "
        "and parent AOI. Use it to answer questions about the defined areas before reading AOI results. "
        "Pass next_cursor back as cursor to read the next page."
    ),
    risk="read",
    input_model=AoiListInput,
    output_model=AoiListOutput,
    handler=_aoi_list,
)
