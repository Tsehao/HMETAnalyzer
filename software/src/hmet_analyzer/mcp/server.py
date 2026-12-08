"""MCP server over stdio for outside harnesses (roadmap B1).

A harness (Claude Code, Codex, Antigravity, …) starts this process and talks JSON-RPC 2.0
over stdin/stdout, one message per line, as the Model Context Protocol's stdio transport
describes. The server opens one project and offers the read-only tools of the agent tool
registry (``build_default_registry``). It has no window and loads no model; ``docs_search``
uses keyword search over the documents shipped with the software.

The protocol is small enough to implement here (``initialize``, ``ping``, ``tools/list``,
``tools/call``), which keeps the official SDK and its web-server dependencies out of the
installer. stdout carries protocol messages only: everything else that writes to
``sys.stdout`` is sent to stderr while the server runs.

Start it with ``python -m hmet_analyzer.mcp --project <folder>`` or, in the installed
software, ``HMETAnalyzer.exe --mcp --project <folder>``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO, Optional

from hmet_analyzer.version import APP_VERSION

logger = logging.getLogger(__name__)

SERVER_NAME = "hmet-analyzer"
# Newest first; a client asking for one of these gets it back, any other gets the first.
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "HMET Analyzer: head-mounted eye-tracking analysis. This server has one project open "
    "and offers read-only tools. Start with project_info, then recordings_list; "
    "recording ids from there go into recording_detail and events_summary. "
    "docs_search finds passages in the software documentation. Values use the units in "
    "their field names (ms, deg/s, px)."
)
APP_INSTRUCTIONS = (
    "HMET Analyzer: head-mounted eye-tracking analysis. This server runs inside the open "
    "app and reads the project the user has open there (read-only); when the user opens "
    "another project, the tools read that one. Start with project_info, then recordings_list; "
    "recording ids from there go into recording_detail and events_summary. "
    "docs_search finds passages in the software documentation. Values use the units in "
    "their field names (ms, deg/s, px)."
)
NO_PROJECT_ERROR = {
    "code": "no_project",
    "message": "No project is open in HMET Analyzer. Ask the user to open one in the app.",
}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class McpServer:
    """Handles one JSON-RPC message at a time; transport-free so tests can drive it."""

    def __init__(
        self,
        registry: Any,
        context_factory: Callable[[], Any],
        *,
        max_risk: str = "read",
        reuse_context: bool = True,
        instructions: str = "",
    ) -> None:
        """``reuse_context``: the stdio server opens its project once; the in-app server asks
        for the app's current project on every call (``context_factory`` returns None when
        no project is open)."""
        self._registry = registry
        self._context_factory = context_factory
        self._context: Any = None
        self._max_risk = max_risk
        self._reuse_context = reuse_context
        self._instructions = instructions or INSTRUCTIONS
        self._lock = threading.Lock()

    # -- dispatch ------------------------------------------------------------------
    def handle(self, message: Any) -> Optional[dict[str, Any]]:
        """Answer one request; notifications (no ``id``) return None."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or "method" not in message:
            return _error(message.get("id") if isinstance(message, dict) else None, INVALID_REQUEST, "Invalid request")
        method = str(message.get("method"))
        params = message.get("params") or {}
        is_notification = "id" not in message
        if is_notification:
            return None  # notifications/initialized, notifications/cancelled, …
        request_id = message.get("id")
        if not isinstance(params, dict):
            return _error(request_id, INVALID_PARAMS, "params must be an object")
        try:
            if method == "initialize":
                return _result(request_id, self._initialize(params))
            if method == "ping":
                return _result(request_id, {})
            if method == "tools/list":
                return _result(request_id, {"tools": self._tools()})
            if method == "tools/call":
                return self._call(request_id, params)
            if method in ("resources/list", "resources/templates/list"):
                return _result(request_id, {"resources": []} if method == "resources/list" else {"resourceTemplates": []})
            if method == "prompts/list":
                return _result(request_id, {"prompts": []})
        except Exception as exc:  # noqa: BLE001 - reported to the client, the server keeps running
            logger.exception("MCP request %s failed", method)
            return _error(request_id, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
        return _error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        asked = str(params.get("protocolVersion") or "")
        version = asked if asked in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "HMET Analyzer", "version": APP_VERSION},
            "instructions": self._instructions,
        }

    def _tools(self) -> list[dict[str, Any]]:
        tools = []
        for item in self._registry.describe(max_risk=self._max_risk):
            tools.append(
                {
                    "name": item["name"],
                    "description": item["description"],
                    "inputSchema": item["input_schema"],
                    "annotations": {
                        "readOnlyHint": item.get("risk") == "read",
                        "destructiveHint": False,
                        "openWorldHint": False,
                    },
                }
            )
        return tools

    def _call(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _error(request_id, INVALID_PARAMS, "tools/call needs a tool name")
        if name not in self._registry.names():
            return _error(request_id, INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        with self._lock:
            if self._reuse_context:
                if self._context is None:
                    self._context = self._context_factory()
                context = self._context
            else:
                context = self._context_factory()
            if context is None:
                outcome = {"ok": False, "error": NO_PROJECT_ERROR}
            else:
                outcome = self._registry.call(name, arguments, context, max_risk=self._max_risk)
        if outcome.get("ok"):
            payload = outcome.get("result")
            return _result(
                request_id,
                {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "structuredContent": payload if isinstance(payload, dict) else {"result": payload},
                    "isError": False,
                },
            )
        error = outcome.get("error") or {}
        text = f"{error.get('code', 'error')}: {error.get('message', '')}"
        return _result(request_id, {"content": [{"type": "text", "text": text}], "isError": True})


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


# --- transport ------------------------------------------------------------------------


def serve(server: McpServer, reader: BinaryIO, writer: BinaryIO) -> None:
    """Read newline-delimited JSON-RPC from ``reader`` until EOF; write answers to ``writer``."""
    for raw in reader:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _write(writer, _error(None, PARSE_ERROR, "Parse error"))
            continue
        if isinstance(message, list):  # JSON-RPC batch (older protocol versions)
            answers = [a for a in (server.handle(m) for m in message) if a is not None]
            if answers:
                _write(writer, answers)
            continue
        answer = server.handle(message)
        if answer is not None:
            _write(writer, answer)


def _write(writer: BinaryIO, payload: Any) -> None:
    writer.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    writer.flush()


def open_std_streams() -> tuple[BinaryIO, BinaryIO]:
    """Binary stdin/stdout, also in a windowed (no console) Windows build.

    A windowed PyInstaller process starts with ``sys.stdin``/``sys.stdout`` set to None even
    when the harness gave it pipes; the pipe handles are still in the process's standard
    handles, so they are opened from there.
    """
    if sys.stdin is not None and sys.stdout is not None and hasattr(sys.stdin, "buffer"):
        return sys.stdin.buffer, sys.stdout.buffer
    if sys.platform != "win32":
        raise RuntimeError("No standard input/output to talk MCP over.")
    import ctypes
    import msvcrt

    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    streams = []
    for std_id, mode in ((-10, "rb"), (-11, "wb")):  # STD_INPUT_HANDLE, STD_OUTPUT_HANDLE
        handle = kernel32.GetStdHandle(std_id)
        if not handle or handle == ctypes.c_void_p(-1).value:
            raise RuntimeError("No standard input/output to talk MCP over.")
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDONLY if mode == "rb" else os.O_WRONLY))
        streams.append(os.fdopen(fd, mode, buffering=0 if mode == "wb" else -1))
    return streams[0], streams[1]


# --- entry ----------------------------------------------------------------------------


def _context_factory(project: Path) -> Callable[[], Any]:
    def build() -> Any:
        from hmet_analyzer.agent.context import ToolContext, open_project_context
        from hmet_analyzer.agent.knowledge import (
            EMBEDDING_MODEL_KEY,
            KnowledgeService,
            default_doc_dir,
            default_knowledge_dir,
            default_notes_dir,
        )

        context = open_project_context(project)
        # Keyword-only docs index (no model in this process), kept in the temp folder.
        knowledge = KnowledgeService(
            index_dir=Path(tempfile.gettempdir()) / "hmet-mcp-knowledge-index",
            doc_dir_provider=default_doc_dir,
            notes_dir=default_notes_dir(),
            knowledge_dir=default_knowledge_dir(),
            embed_model_provider=lambda: None,
            cap_provider=lambda: 0,
            manager=None,
            embed_model_id_provider=lambda: EMBEDDING_MODEL_KEY,
        )
        return ToolContext(engine=context.engine, project_id=context.project_id, knowledge=knowledge)

    return build


def main(
    argv: Optional[list[str]] = None, *, streams: Optional[tuple[BinaryIO, BinaryIO]] = None
) -> int:
    """Run the server until stdin closes. ``streams`` lets the frozen launcher pass the
    pipes it opened before it pointed a missing ``sys.stdout`` at devnull."""
    parser = argparse.ArgumentParser(prog="hmet-mcp", description="HMET Analyzer MCP server (stdio).")
    parser.add_argument("--project", required=True, type=Path, help="project folder, workspace root or projects folder")
    args = parser.parse_args(argv)

    reader, writer = streams if streams is not None else open_std_streams()
    # Protocol messages only on stdout: anything printed by the engine goes to stderr.
    sys.stdout = sys.stderr
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)

    from hmet_analyzer.agent.tools import build_default_registry

    project = args.project.expanduser()
    if not project.exists():
        print(f"Project folder not found: {project}", file=sys.stderr)
        return 2
    server = McpServer(build_default_registry(), _context_factory(project))
    serve(server, reader, writer)
    return 0


__all__ = ["McpServer", "SUPPORTED_PROTOCOL_VERSIONS", "main", "open_std_streams", "serve"]
