"""Explicit bridge between the application cancellation port and V01."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from headgaze_v01.application.jobs import CancellationToken

from hmet_analyzer.application.ports.cancellation_port import CancellationPort


@runtime_checkable
class V01CancellationPort(CancellationPort, Protocol):
    """Cancellation port that can expose the token required by V01 APIs."""

    @property
    def token(self) -> CancellationToken:
        """Return the V01 token owned by this cancellation object."""
        ...


class V01CancellationBridge:
    """Concrete bridge backed by one V01 :class:`CancellationToken`.

    One bridge owns exactly one token for the lifetime of one submitted task.
    """

    def __init__(self) -> None:
        self._token = CancellationToken()

    @property
    def token(self) -> CancellationToken:
        """The underlying V01 token to pass into engine methods."""
        return self._token

    def request_cancel(self) -> None:
        """Request cancellation via the underlying V01 token."""
        self._token.cancel()

    def is_cancel_requested(self) -> bool:
        """Return True if cancellation has been requested (canonical CancellationPort method)."""
        return self._token.is_cancelled()


def to_v01_cancellation_token(
    cancellation: CancellationPort | None,
) -> CancellationToken | None:
    """Validate and unwrap the cancellation object accepted by a V01 adapter.

    Rejecting incompatible application ports is intentional: silently passing
    ``None`` to V01 would make the GUI report that cancellation was requested
    while the backend job continued running.
    """
    if cancellation is None:
        return None
    if not isinstance(cancellation, V01CancellationPort):
        raise TypeError(
            "V01 cancellation requires an object implementing "
            "V01CancellationPort (use V01CancellationBridge)"
        )
    return cancellation.token
