"""Default tool set for the agent layer; each domain lives in its own module."""

from __future__ import annotations

from ..registry import ToolRegistry
from . import aoi, docs, epochs, events, project, recordings, statistics


def build_default_registry() -> ToolRegistry:
    """Return a registry holding the first batch of read-only tools, in a fixed order."""
    registry = ToolRegistry()
    for spec in (
        project.PROJECT_INFO,
        recordings.RECORDINGS_LIST,
        recordings.RECORDING_DETAIL,
        events.EVENTS_SUMMARY,
        epochs.EPOCHS_LIST,
        aoi.AOI_LIST,
        statistics.STATISTICS_DATASETS_LIST,
        statistics.STATISTICS_TABLE,
        docs.DOCS_SEARCH,
    ):
        registry.register(spec)
    return registry
