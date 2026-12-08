"""Settings > AI assistant > External connection: the in-app MCP server (roadmap B2).

Runs :class:`hmet_analyzer.mcp.http_server.McpHttpServer` while both the AI assist switch
and the external connection switch are on. The port and the access key are saved, so a
client configured once keeps working after the app restarts.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any, Optional

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.mcp.http_server import McpHttpServer, new_access_key

logger = logging.getLogger(__name__)

DEFAULT_PORT = 47615
SERVER_KEY = "hmet-analyzer"
CONFIG_KINDS = ("claude", "codex", "json")


class ExternalMcpController(QObject):
    """``changed`` is emitted on any state or client change, possibly from a request
    thread; Qt delivers it to receivers in their own thread."""

    changed = Signal()

    def __init__(
        self,
        *,
        settings_loader: Callable[[], dict[str, Any]],
        settings_saver: Callable[..., Any],
        mcp_factory: Callable[[], Any],
        server_factory: Callable[..., McpHttpServer] = McpHttpServer,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._load = settings_loader
        self._save = settings_saver
        self._mcp_factory = mcp_factory
        self._server_factory = server_factory
        self._server: Optional[McpHttpServer] = None
        self._ai_on = False
        self._error = ""
        self._moved_from = 0

    # -- state -----------------------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        saved = dict(self._load() or {})
        return {
            "enabled": bool(saved.get("enabled")),
            "port": int(saved.get("port") or 0),
            "key": str(saved.get("key") or ""),
        }

    def state(self) -> dict[str, Any]:
        saved = self.settings()
        server = self._server
        port = server.port if server is not None else (saved["port"] or DEFAULT_PORT)
        return {
            "enabled": saved["enabled"],
            "aiOn": self._ai_on,
            "running": server is not None,
            "port": port,
            "url": server.url if server is not None else "",
            "hasKey": bool(saved["key"]),
            "keyTail": saved["key"][-4:] if saved["key"] else "",
            "error": self._error,
            "movedFrom": self._moved_from,
            "clients": server.clients() if server is not None else [],
        }

    # -- changes ---------------------------------------------------------------------
    def set_ai_enabled(self, enabled: bool) -> None:
        """The AI assist switch: the server never runs without it."""
        self._ai_on = bool(enabled)
        self._apply()

    def set_enabled(self, enabled: bool) -> None:
        self._save(enabled=bool(enabled))
        if not enabled:
            self._error = ""
            self._moved_from = 0
        self._apply()

    def set_port(self, port: int) -> bool:
        """Use ``port`` from now on (restarts a running server). False when out of range."""
        port = int(port)
        if not 1024 <= port <= 65535:
            return False
        self._save(port=port)
        self._moved_from = 0
        self._restart()
        return True

    def regenerate_key(self) -> None:
        """New access key; connected clients are dropped and need the new configuration."""
        self._save(key=new_access_key())
        self._restart()

    def config_text(self, kind: str) -> str:
        """Configuration for one client kind, with the real address and key."""
        saved = self.settings()
        url = self._server.url if self._server is not None else ""
        key = saved["key"]
        if not url or not key:
            return ""
        if kind == "claude":
            return (
                f'claude mcp add --transport http {SERVER_KEY} {url} '
                f'--header "Authorization: Bearer {key}"'
            )
        if kind == "codex":
            return (
                f"[mcp_servers.{SERVER_KEY}]\n"
                f'url = "{url}"\n'
                f'http_headers = {{ "Authorization" = "Bearer {key}" }}\n'
            )
        return json.dumps(
            {
                "mcpServers": {
                    SERVER_KEY: {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {key}"}}
                }
            },
            indent=2,
        )

    def shutdown(self) -> None:
        self._stop()

    # -- internals -------------------------------------------------------------------
    def _restart(self) -> None:
        if self._server is not None:
            self._stop()
        self._apply()

    def _apply(self) -> None:
        want = self._ai_on and self.settings()["enabled"]
        if want and self._server is None:
            self._start()
        elif not want and self._server is not None:
            self._stop()
        self.changed.emit()

    def _start(self) -> None:
        mcp = self._mcp_factory()
        if mcp is None:
            return
        saved = self.settings()
        key = saved["key"]
        if not key:
            key = new_access_key()
            self._save(key=key)
        wanted = saved["port"] or DEFAULT_PORT
        server = self._server_factory(mcp, key, on_clients_changed=self.changed.emit)
        self._error = ""
        self._moved_from = 0
        try:
            server.start(wanted)
        except OSError:
            # Taken by another program: take a free port and keep it, and tell the user
            # that clients configured with the old port need the new configuration.
            try:
                server.start(0)
            except OSError as exc:
                logger.warning("External MCP server could not start: %s", exc)
                self._error = "start_failed"
                return
            if saved["port"]:
                self._moved_from = wanted
        self._server = server
        if server.port != saved["port"]:
            self._save(port=server.port)

    def _stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.stop()


__all__ = ["CONFIG_KINDS", "DEFAULT_PORT", "ExternalMcpController"]
