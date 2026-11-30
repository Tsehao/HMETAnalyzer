"""Module-level helpers shared by ApplicationBootstrap and its flow mixins."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hmet_analyzer.application.dto.common import TaskState
from hmet_analyzer.application.dto.project import BatchImportSummaryView
from hmet_analyzer.infrastructure.logging.logger import log_event
from PySide6.QtCore import QCoreApplication


# Page7's pending queue and its batch execution stay reserved for the legacy
# object-level edits.  The four fixation decision operations are staged by the
# L1 confirmation and are executed by the L2 publish, so they must never enter
# the queue UI or a manually launched Review batch.
PAGE7_EXECUTABLE_REVIEW_OPERATIONS = frozenset({"UNASSIGN", "REBUILD"})

def _is_page7_executable_review_draft(draft: object) -> bool:
    """Return whether a persisted draft belongs in the Page7 pending queue."""
    operation = str(getattr(draft, "operation", "") or "").strip().upper()
    return operation in PAGE7_EXECUTABLE_REVIEW_OPERATIONS

@dataclass(frozen=True)
class ProjectOpenStageEvent:
    """One staged work unit of the existing-project open flow.

    ``completed``/``total`` count *stages*, not seconds: each stage is one
    unit of real work with its own completion event, so the ratio never
    invents a time estimate.  ``kind`` is ``"progress"`` while the flow is
    running and ``"finished"`` once it ends; a finished event carries the
    outcome and is always the last event for its ``seq``.
    """

    seq: int
    kind: str  # "progress" | "finished"
    completed: int = 0
    total: int = 4
    stage_text: str = ""
    success: bool | None = None
    error_message: str = ""

def _log_analysis_overlay_event(event: str, level: str = "INFO", **details: Any) -> None:
    """Diagnostic lifecycle event for the analysis source overlay; never raises."""
    try:
        log_event(event, level=level, **details)
    except Exception:
        pass

def _overlay_count(value: Any) -> int:
    """Length of an already-materialized row sequence, or 0 when unknown."""
    try:
        return len(value)
    except Exception:
        return 0

def _format_batch_errors(summary: BatchImportSummaryView) -> str:
    """Format per-item batch import failures for the finished dialog."""
    lines: list[str] = []
    for result in summary.results:
        if result.state == TaskState.FAILED and result.error is not None:
            err = result.error
            retry = QCoreApplication.translate("ProjectOpenStageEvent", " (can retry)") if err.retryable else ""
            action = (
                QCoreApplication.translate("ProjectOpenStageEvent", "; suggestion: {suggested_action}").format(suggested_action=err.suggested_action)
                if err.suggested_action
                else ""
            )
            lines.append(
                f"• {result.group_name}: {err.title} — {err.message}{action}{retry}"
            )
    return "\n".join(lines)
