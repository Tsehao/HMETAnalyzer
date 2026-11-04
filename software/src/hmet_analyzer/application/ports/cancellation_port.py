"""Cancellation Port — Boundary protocol for job cancellation checks and requests.

The canonical interface is:
  - request_cancel() -> None
  - is_cancel_requested() -> bool

All workers and ports depend ONLY on this protocol.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class CancellationPort(Protocol):
    """Protocol for checking and requesting task cancellation."""

    def request_cancel(self) -> None:
        """Request task cancellation."""
        ...

    def is_cancel_requested(self) -> bool:
        """Return True if cancellation was requested."""
        ...
