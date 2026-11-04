"""Common DTO definitions shared across all GUI application ports.

This module defines the task lifecycle enums, progress reporting types,
and capability indicators that every controller and worker uses.

Design notes
------------
- ``TaskState`` tracks the lifecycle of a single long-running operation
  as seen by the GUI.  It is intentionally separate from V01's ``JobStatus``
  to avoid coupling the UI state machine to backend internals.
- ``CapabilityState`` distinguishes real V01 backends from fakes and
  unavailable backends, so pages can show appropriate banners.
- ``ProgressView`` is the only progress type that crosses the
  worker → controller → widget boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Callable


# ---------------------------------------------------------------------------
# Task lifecycle
# ---------------------------------------------------------------------------

class TaskState(StrEnum):
    """Observable lifecycle states for a GUI-managed task."""

    IDLE = "idle"
    VALIDATING = "validating"
    READY = "ready"
    RUNNING = "running"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# Capability indicator
# ---------------------------------------------------------------------------

class CapabilityState(StrEnum):
    """Whether a backend capability is backed by a real implementation."""

    REAL = "real"
    FAKE = "fake"
    UNAVAILABLE = "unavailable"


# ---------------------------------------------------------------------------
# Progress reporting
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ProgressView:
    """Snapshot of progress for a running task.

    Attributes:
        task_id: Unique identifier of the task (matches ``TaskHandle.task_id``).
        stage: Human-readable stage name (e.g. ``"converting gaze"``)
        completed: Number of completed work units.
        total: Total work units if known; ``None`` for indeterminate progress.
        percent: Completion percentage in ``[0.0, 100.0]``.
        message: Short status message shown in the global task indicator.
    """

    task_id: str
    stage: str
    completed: int
    total: int | None
    percent: float
    message: str


ProgressSink = Callable[[ProgressView], None]
"""Callback type that receives progress snapshots from a running task."""
