"""AI assist master switch: the one place that decides whether AI services exist.

When the switch is off nothing AI-related is created: no local model manager (so no
llama-server, no embedding server, no GPU workload hook), no docs search, no custom
import flow and no saved custom devices in the Core adapter list. Turning it on builds
the services through a factory the app supplies; turning it off stops and drops them.

Anything that exposes AI to the outside (the MCP server of M2, the tool registry) must
take its services from :attr:`AiAssistGate.services` and refuse to start when it is
``None``; see :func:`require_services`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional

from hmet_analyzer.infrastructure.logging.logger import log_event


class AiAssistDisabledError(RuntimeError):
    """Raised when AI services are asked for while the switch is off."""


@dataclass
class AiAssistServices:
    """Everything the AI features use. Built together, stopped together."""

    local_models: Any
    knowledge: Any
    custom_import: Any
    chat: Any


class AiAssistGate:
    """Holds the switch and the services it owns.

    ``factory`` builds a fresh :class:`AiAssistServices`. It is called on ``enable``
    only, so with the switch off the app never constructs any of them.
    """

    def __init__(
        self,
        factory: Callable[[], AiAssistServices],
        *,
        on_change: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self._factory = factory
        self._on_change = on_change
        self._services: Optional[AiAssistServices] = None
        self._lock = threading.RLock()

    @property
    def enabled(self) -> bool:
        return self._services is not None

    @property
    def services(self) -> Optional[AiAssistServices]:
        return self._services

    def set_enabled(self, enabled: bool) -> bool:
        """Switch on or off; returns True when the state changed."""
        return self.enable() if enabled else self.disable()

    def enable(self) -> bool:
        with self._lock:
            if self._services is not None:
                return False
            services = self._factory()
            _call(getattr(services.local_models, "install_gpu_hook", None), "install_gpu_hook")
            _call(getattr(services.custom_import, "register_saved", None), "register_saved")
            self._services = services
        log_event("agent.assist_enabled", "AI assist switched on")
        self._notify(True)
        return True

    def disable(self) -> bool:
        with self._lock:
            services = self._services
            if services is None:
                return False
            self._services = None
            _call(getattr(services.chat, "cancel", None), "chat.cancel")
            _call(getattr(services.custom_import, "unregister_saved", None), "unregister_saved")
            # shutdown stops the chat and embedding servers and removes the GPU hook.
            _call(getattr(services.local_models, "shutdown", None), "local_models.shutdown")
        log_event("agent.assist_disabled", "AI assist switched off")
        self._notify(False)
        return True

    def running_work(self) -> list[str]:
        """Kinds of AI work that switching off would stop: "chat_model", "embedding_model"."""
        services = self._services
        if services is None:
            return []
        # try_status does not wait for a model that is loading (that counts as a running model).
        status_fn = getattr(services.local_models, "try_status", None) or getattr(
            services.local_models, "status", None
        )
        if status_fn is None:
            return []
        try:
            status = status_fn()
        except Exception:  # noqa: BLE001 - status is advisory
            return []
        if status is None:
            return ["chat_model"]
        work: list[str] = []
        if status.get("running"):
            work.append("chat_model")
        if (status.get("embedding") or {}).get("running"):
            work.append("embedding_model")
        return work

    def _notify(self, enabled: bool) -> None:
        if self._on_change is not None:
            self._on_change(enabled)


def require_services(gate: Optional[AiAssistGate]) -> AiAssistServices:
    """Services for an AI entry point (MCP server, tool registry); raises when switched off."""
    services = gate.services if gate is not None else None
    if services is None:
        raise AiAssistDisabledError("AI assist is switched off in Settings.")
    return services


def _call(fn: Optional[Callable[[], Any]], what: str) -> None:
    if fn is None:
        return
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - one failing service must not block the switch
        log_event("agent.assist_step_failed", "AI assist switch step failed", level="WARNING", step=what, error=str(exc))


__all__ = [
    "AiAssistDisabledError",
    "AiAssistGate",
    "AiAssistServices",
    "require_services",
]
