"""epochs_list: the current Epoch design (factors and levels)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01 import HeadGazeError
from headgaze_v01.api.contracts import GetEpochDesignRequest, ProjectEpochDesignDTO

from ..context import ToolContext
from ..errors import ToolError, is_not_found
from ..registry import ToolSpec
from ..schemas import ToolResult


def load_epoch_design(ctx: ToolContext) -> Optional[ProjectEpochDesignDTO]:
    """Return the saved Epoch design, or None when the project has none yet."""
    try:
        return ctx.engine.get_epoch_design(GetEpochDesignRequest(project_id=ctx.project_id))
    except HeadGazeError as exc:
        if is_not_found(exc):
            return None
        raise


class EpochsListInput(BaseModel):
    """No parameters: the project is fixed by the session."""

    model_config = ConfigDict(extra="forbid")


class EpochLevelItem(BaseModel):
    """One level of an Epoch factor."""

    model_config = ConfigDict(extra="forbid")

    level_id: str = Field(..., description="Level identifier.")
    display_name: str = Field(..., description="Level name shown to the user.")
    active: bool = Field(..., description="True when the level is in use.")


class EpochFactorItem(BaseModel):
    """One Epoch factor and its levels, sorted by the design order."""

    model_config = ConfigDict(extra="forbid")

    factor_id: str = Field(..., description="Factor identifier.")
    display_name: str = Field(..., description="Factor name shown to the user.")
    active: bool = Field(..., description="True when the factor is in use.")
    levels: list[EpochLevelItem] = Field(..., description="Levels of this factor, in design order.")


class EpochsListOutput(ToolResult):
    design_revision_id: str = Field(..., description="Revision identifier of the Epoch design that was read.")
    factors: list[EpochFactorItem] = Field(..., description="Factors of the design, in design order.")


def _epochs_list(ctx: ToolContext, params: EpochsListInput) -> EpochsListOutput:
    design = load_epoch_design(ctx)
    if design is None:
        raise ToolError("not_ready", "No Epoch design has been saved for this project yet.")
    factors = [
        EpochFactorItem(
            factor_id=factor.factor_id,
            display_name=factor.display_name,
            active=factor.active,
            levels=[
                EpochLevelItem(level_id=level.level_id, display_name=level.display_name, active=level.active)
                for level in sorted(factor.levels, key=lambda item: item.order)
            ],
        )
        for factor in sorted(design.factors, key=lambda item: item.order)
    ]
    return EpochsListOutput(design_revision_id=design.design_revision_id, factors=factors)


EPOCHS_LIST = ToolSpec(
    name="epochs_list",
    description=(
        "Return the current Epoch design of the project: its factors and levels, with IDs, display names "
        "and whether each one is active. Use it to answer questions about the experimental conditions defined "
        "in the project. It returns not_ready when no design has been saved yet."
    ),
    risk="read",
    input_model=EpochsListInput,
    output_model=EpochsListOutput,
    handler=_epochs_list,
)
