"""docs_search: keyword and vector search over HMET docs, field definitions and device mappings."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..context import ToolContext
from ..errors import ToolError
from ..registry import ToolSpec
from ..schemas import ToolResult

DocKind = Literal["doc", "changelog", "field", "mapping", "device_note"]


class DocsSearchInput(BaseModel):
    """Query text and optional filters for the knowledge index."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="What to look up, in Chinese or English. Plain words or a field name such as gaze_pos_x work.",
    )
    top_k: int = Field(
        6, ge=1, le=12, description="Number of passages to return, 1 to 12. Default 6."
    )
    kinds: Optional[list[DocKind]] = Field(
        None,
        min_length=1,
        description=(
            "Optional filter on passage kind: 'doc' (user guide and data format), 'changelog', "
            "'field' (standard field definitions), 'mapping' (device column mappings), 'device_note'."
        ),
    )
    language: Optional[Literal["zh", "en"]] = Field(
        None, description="Optional language of the documentation passages: 'zh' or 'en'."
    )


class DocsHit(BaseModel):
    """One passage from the index."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., description="Section or entry title of the passage.")
    source_id: str = Field(..., description="Source file the passage comes from, such as docs/USER_GUIDE.md.")
    kind: str = Field(..., description="Passage kind: doc, changelog, field, mapping or device_note.")
    language: str = Field(..., description="Language of the passage: zh or en.")
    text: str = Field(..., description="Passage text.")
    score: float = Field(..., description="Relevance score; higher is more relevant. Not comparable across queries.")


class DocsSearchOutput(ToolResult):
    method: Literal["hybrid", "keyword"] = Field(
        ..., description="'hybrid' when meaning and keyword search were combined, 'keyword' when only keywords were used."
    )
    hits: list[DocsHit] = Field(..., description="Matching passages, best first. Empty when nothing matches.")


def _docs_search(ctx: ToolContext, params: DocsSearchInput) -> DocsSearchOutput:
    service = ctx.knowledge
    if service is None:
        raise ToolError("unavailable", "The documentation index is not available in this session.")
    result = service.search_detailed(
        params.query,
        top_k=params.top_k,
        kinds=params.kinds,
        language=params.language,
    )
    hits = [
        DocsHit(
            title=hit.chunk.title,
            source_id=hit.chunk.source_id,
            kind=hit.chunk.kind,
            language=hit.chunk.language,
            text=hit.chunk.text,
            score=float(hit.score),
        )
        for hit in result.hits
    ]
    return DocsSearchOutput(method=result.method, hits=hits)


DOCS_SEARCH = ToolSpec(
    name="docs_search",
    description=(
        "Search HMET's documentation: the user guide, the data format reference, the changelog, the standard "
        "field definitions (what each gaze or event column means and its unit) and the existing device column "
        "mappings and device notes. Use it to answer how-to, definition or unit questions about the software and "
        "its data format. Numbers about the user's own recordings, events or statistics must come from the project "
        "data tools, not from this search. Returns passages with title, source, kind, language, text and score."
    ),
    risk="read",
    input_model=DocsSearchInput,
    output_model=DocsSearchOutput,
    handler=_docs_search,
)
