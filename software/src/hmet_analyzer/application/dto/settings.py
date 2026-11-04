"""Settings workspace DTOs for system status and device adapters.

Application-level preferences live in
:mod:`hmet_analyzer.application.dto.app_preferences` (reconstruction batch A
moved them off this module's unused ``AppSettingsView`` stub).
"""

from __future__ import annotations

from dataclasses import dataclass



@dataclass(frozen=True)
class ExternalVideoProbeRowView:
    """One dry-run candidate: which stem matched, where, and the file."""

    stem: str
    location: str
    path: str


@dataclass(frozen=True)
class ExternalVideoProbeResultView:
    """Read-only external-video discovery dry run (plan §4.2).

    ``status`` is one of ``FOUND`` / ``AMBIGUOUS`` / ``NOT_FOUND`` /
    ``DISABLED`` (auto-discover off) / ``INVALID_DIRECTORY``.  A dry run
    never saves bindings, re-runs computations, or publishes sources.
    """

    status: str
    message: str = ""
    rows: tuple[ExternalVideoProbeRowView, ...] = ()
