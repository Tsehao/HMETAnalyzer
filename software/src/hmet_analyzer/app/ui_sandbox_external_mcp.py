"""Stand-in for the external MCP controller in the UI sandbox: no port is opened.

Same surface as ``app.controllers.external_mcp_controller.ExternalMcpController``; switching
on shows a demo address and two demo clients so the Settings card can be laid out.
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QObject, Signal

_DEMO_KEY = "sandbox-demo-key-not-real-0000"


class SandboxExternalMcp(QObject):
    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._ai_on = False
        self._enabled = False
        self._port = 47615
        self._key = ""

    def state(self) -> dict[str, Any]:
        running = self._ai_on and self._enabled
        now = time.time()
        return {
            "enabled": self._enabled,
            "aiOn": self._ai_on,
            "running": running,
            "port": self._port,
            "url": f"http://127.0.0.1:{self._port}/mcp" if running else "",
            "hasKey": bool(self._key),
            "keyTail": self._key[-4:],
            "error": "",
            "movedFrom": 0,
            "clients": [
                {"name": "claude-code", "version": "2.1.4", "lastSeen": now - 60, "calls": 12},
                {"name": "codex-mcp-client", "version": "0.62.0", "lastSeen": now - 900, "calls": 3},
            ]
            if running
            else [],
        }

    def set_ai_enabled(self, enabled: bool) -> None:
        self._ai_on = bool(enabled)
        self.changed.emit()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if self._enabled and not self._key:
            self._key = _DEMO_KEY
        self.changed.emit()

    def set_port(self, port: int) -> bool:
        if not 1024 <= int(port) <= 65535:
            return False
        self._port = int(port)
        self.changed.emit()
        return True

    def regenerate_key(self) -> None:
        self._key = _DEMO_KEY[:-4] + time.strftime("%M%S")
        self.changed.emit()

    def config_text(self, kind: str) -> str:
        state = self.state()
        if not state["running"]:
            return ""
        return f"[sandbox] {kind}: {state['url']}"
