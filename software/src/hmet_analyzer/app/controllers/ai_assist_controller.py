"""Qt face of the AI assist switch (``hmet_analyzer.agent.assist.AiAssistGate``).

The shell, the Settings page and the New Project form read ``enabled`` and listen to
``enabledChanged``; none of them touch the AI services directly. The switch takes effect at
once: turning it off stops the local model and embedding servers and clears the conversation.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Optional

from PySide6.QtCore import Property, QObject, Signal

from hmet_analyzer.agent.assist import AiAssistGate, AiAssistServices
from hmet_analyzer.app.viewmodels.ask_vm import AskViewModel


class AiAssistController(QObject):
    enabledChanged = Signal(bool)

    def __init__(
        self,
        factory: Callable[[], AiAssistServices],
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.gate = AiAssistGate(factory)
        self.ask_vm = AskViewModel(self)

    @Property(bool, notify=enabledChanged)
    def enabled(self) -> bool:
        return self.gate.enabled

    @property
    def services(self) -> Optional[AiAssistServices]:
        return self.gate.services

    def running_work(self) -> list[str]:
        return self.gate.running_work()

    def set_enabled(self, enabled: bool) -> bool:
        """Switch on or off; returns True when the state changed."""
        enabled = bool(enabled)
        if enabled == self.gate.enabled:
            return False
        if not enabled:
            self.ask_vm.set_backend(None)
        self.gate.set_enabled(enabled)
        services = self.gate.services
        self.ask_vm.set_backend(services.chat if services is not None else None)
        self.enabledChanged.emit(self.gate.enabled)
        return True

    def shutdown(self) -> None:
        """App exit: stop everything the switch owns."""
        self.ask_vm.set_backend(None)
        self.gate.disable()


def service(controller: Any, name: str) -> Any:
    """``controller.services.<name>`` or ``None`` when AI assist is off or absent."""
    services = getattr(controller, "services", None)
    return getattr(services, name, None) if services is not None else None
