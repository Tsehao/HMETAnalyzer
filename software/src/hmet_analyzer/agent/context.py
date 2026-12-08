"""Tool context: the engine instance and the one project a tool session works on."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Union


@dataclass(frozen=True)
class ToolContext:
    """Engine handle and project ID passed to every tool handler."""

    engine: Any
    project_id: str
    knowledge: Any = None  # KnowledgeService for docs_search; None when the docs index is not wired


def open_project_context(project_path: Union[str, Path]) -> ToolContext:
    """Build a context from a project folder, workspace root, or ``projects`` folder."""
    from hmet_analyzer.infrastructure.v01.engine_factory import create_engine
    from hmet_analyzer.infrastructure.v01.workspace_locator import locate_v01_project

    location = locate_v01_project(Path(project_path))
    engine = create_engine(location.workspace_root)
    return ToolContext(engine=engine, project_id=location.project_id)
