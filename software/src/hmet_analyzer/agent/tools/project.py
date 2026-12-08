"""project_info: name, description and size counts of the active project."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.api.contracts import GetProjectRequest

from ..context import ToolContext
from ..registry import ToolSpec
from ..schemas import ToolResult, iso_utc
from .aoi import list_aoi_definitions
from .epochs import load_epoch_design
from .statistics import count_dataset_summaries


class ProjectInfoInput(BaseModel):
    """No parameters: the project is fixed by the session."""

    model_config = ConfigDict(extra="forbid")


class ProjectInfoOutput(ToolResult):
    project_id: str = Field(..., description="Project identifier.")
    name: str = Field(..., description="Project name.")
    description: Optional[str] = Field(None, description="Project description, or null when none was entered.")
    created_at_utc: str = Field(..., description="Time the project was created, ISO 8601 UTC.")
    recording_count: int = Field(..., ge=0, description="Number of recordings in the project.")
    epoch_factor_count: int = Field(..., ge=0, description="Number of factors in the saved Epoch design; 0 when none is saved.")
    aoi_count: int = Field(..., ge=0, description="Number of AOI definitions in the project library.")
    statistics_dataset_count: int = Field(..., ge=0, description="Number of analysis datasets in the project.")


def _project_info(ctx: ToolContext, params: ProjectInfoInput) -> ProjectInfoOutput:
    summary = ctx.engine.get_project(GetProjectRequest(project_id=ctx.project_id))
    design = load_epoch_design(ctx)
    return ProjectInfoOutput(
        project_id=summary.project_id,
        name=summary.name,
        description=summary.description,
        created_at_utc=iso_utc(summary.created_at_utc),
        recording_count=summary.recording_count,
        epoch_factor_count=len(design.factors) if design is not None else 0,
        aoi_count=len(list_aoi_definitions(ctx)),
        statistics_dataset_count=count_dataset_summaries(ctx),
    )


PROJECT_INFO = ToolSpec(
    name="project_info",
    description=(
        "Return the active project's name, description and creation time, with counts of recordings, Epoch "
        "factors, AOI definitions and analysis datasets. Call it first to orient yourself in a project or to "
        "answer questions about the overall size of the project. Times are ISO 8601 UTC and no file paths are returned."
    ),
    risk="read",
    input_model=ProjectInfoInput,
    output_model=ProjectInfoOutput,
    handler=_project_info,
)
