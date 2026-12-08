"""Agent tool layer (Bridge): read-only tools for local LLMs and external harnesses.

Imports only ``headgaze_v01`` public APIs. See docs/architecture/AGENT_TOOL_SPEC.md.
"""

from __future__ import annotations

from .context import ToolContext, open_project_context
from .errors import ToolError
from .registry import ToolRegistry, ToolSpec
from .tools import build_default_registry

__all__ = [
    "ToolContext",
    "ToolError",
    "ToolRegistry",
    "ToolSpec",
    "build_default_registry",
    "open_project_context",
]
