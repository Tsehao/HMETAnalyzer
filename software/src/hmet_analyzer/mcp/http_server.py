"""MCP over local HTTP, inside the running app (roadmap B2).

The MCP "Streamable HTTP" transport: one endpoint, ``/mcp``. A client POSTs one JSON-RPC
message (or a batch) and gets the answer back as ``application/json``. This server never
pushes messages to the client, so ``GET /mcp`` (the optional server-to-client stream)
answers 405, which the protocol allows.

Safety, because any program on the computer can reach a local port:

- the socket listens on ``127.0.0.1`` only;
- every request needs ``Authorization: Bearer <key>``; the key is compared in constant time;
- requests whose ``Host`` or ``Origin`` is not this computer are refused (a web page
  cannot reach the server through DNS rebinding);
- bodies above 1 MiB are refused.

The class has no Qt in it: the app's controller starts and stops it and reads
:meth:`McpHttpServer.clients` for the Settings page.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlsplit

from hmet_analyzer.mcp.server import PARSE_ERROR, SUPPORTED_PROTOCOL_VERSIONS, McpServer, _error

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
PATH = "/mcp"
MAX_BODY_BYTES = 1 << 20
SESSION_HEADER = "Mcp-Session-Id"
VERSION_HEADER = "MCP-Protocol-Version"
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")


def new_access_key() -> str:
    """32 random characters, URL-safe."""
    return secrets.token_urlsafe(24)


@dataclass
class ClientSession:
    """One client that called ``initialize``; shown on the Settings page."""

    session_id: str
    name: str
    version: str
    started_at: float
    last_seen: float
    calls: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessionId": self.session_id,
            "name": self.name,
            "version": self.version,
            "startedAt": self.started_at,
            "lastSeen": self.last_seen,
            "calls": self.calls,
        }


class McpHttpServer:
    """Serves one :class:`McpServer` on ``http://127.0.0.1:<port>/mcp``.

    ``on_clients_changed`` is called from a request thread whenever a client connects,
    disconnects or makes a call; the app turns it into a Qt signal.
    """

    def __init__(
        self,
        mcp: McpServer,
        access_key: str,
        *,
        on_clients_changed: Optional[Callable[[], None]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not access_key:
            raise ValueError("An access key is required.")
        self._mcp = mcp
        self._key = access_key.encode("utf-8")
        self._on_clients_changed = on_clients_changed
        self._clock = clock
        self._sessions: dict[str, ClientSession] = {}
        self._lock = threading.Lock()
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._connections: set[socket.socket] = set()

    # -- life cycle ------------------------------------------------------------------
    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1]) if self._httpd is not None else 0

    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}{PATH}" if self._httpd is not None else ""

    def start(self, port: int = 0) -> int:
        """Listen on ``port`` (0 picks a free one); returns the port. Raises ``OSError``
        when the port is taken."""
        if self._httpd is not None:
            return self.port
        httpd = _Server((HOST, int(port)), _Handler)
        httpd.owner = self
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="mcp-http", daemon=True)
        self._thread.start()
        logger.info("MCP HTTP server listening on %s", self.url)
        return self.port

    def stop(self) -> None:
        """Stop listening and forget every client; they must connect again."""
        httpd, thread = self._httpd, self._thread
        self._httpd, self._thread = None, None
        if httpd is not None:
            httpd.stopped = True
            httpd.shutdown()
            httpd.server_close()
        # Kept-alive connections would otherwise go on being served by their threads.
        with self._lock:
            open_connections = list(self._connections)
            self._connections.clear()
        for connection in open_connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if thread is not None:
            thread.join(timeout=5)
        with self._lock:
            had_clients = bool(self._sessions)
            self._sessions.clear()
        if had_clients:
            self._changed()

    def clients(self) -> list[dict[str, Any]]:
        with self._lock:
            sessions = sorted(self._sessions.values(), key=lambda s: s.last_seen, reverse=True)
            return [s.to_dict() for s in sessions]

    # -- request handling (called from _Handler threads) ------------------------------
    def track(self, connection: socket.socket, open_: bool) -> None:
        with self._lock:
            if open_:
                self._connections.add(connection)
            else:
                self._connections.discard(connection)

    def authorised(self, header: Optional[str]) -> bool:
        scheme, _, value = str(header or "").partition(" ")
        if scheme.lower() != "bearer" or not value:
            return False
        return hmac.compare_digest(value.strip().encode("utf-8"), self._key)

    def local_request(self, host: Optional[str], origin: Optional[str]) -> bool:
        if not _is_local(host, with_port=self.port):
            return False
        # Browsers send Origin; command-line clients usually do not.
        return origin is None or origin == "null" or _is_local(urlsplit(origin).netloc, with_port=None)

    def handle_post(self, body: bytes, session_id: Optional[str]) -> tuple[int, Optional[Any], dict[str, str]]:
        """Returns (status, JSON payload or None, extra headers)."""
        try:
            message = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return 400, _error(None, PARSE_ERROR, "Parse error"), {}
        messages = message if isinstance(message, list) else [message]
        initialising = any(isinstance(m, dict) and m.get("method") == "initialize" for m in messages)
        headers: dict[str, str] = {}
        if initialising:
            session_id = self._open_session(messages)
            headers[SESSION_HEADER] = session_id
        elif session_id and not self._touch(session_id, messages):
            # Unknown session (the app restarted the server): the client starts again.
            return 404, _error(None, -32001, "Session not found; initialize again"), {}
        answers = [a for a in (self._mcp.handle(m) for m in messages) if a is not None]
        if not answers:
            return 202, None, headers
        return 200, (answers if isinstance(message, list) else answers[0]), headers

    def close_session(self, session_id: Optional[str]) -> bool:
        with self._lock:
            removed = self._sessions.pop(str(session_id or ""), None) is not None
        if removed:
            self._changed()
        return removed

    def _open_session(self, messages: list[Any]) -> str:
        info: dict[str, Any] = {}
        for message in messages:
            if isinstance(message, dict) and message.get("method") == "initialize":
                params = message.get("params") if isinstance(message.get("params"), dict) else {}
                info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
        now = self._clock()
        session = ClientSession(
            session_id=secrets.token_hex(16),
            name=str(info.get("title") or info.get("name") or "MCP client")[:80],
            version=str(info.get("version") or "")[:40],
            started_at=now,
            last_seen=now,
        )
        with self._lock:
            self._sessions[session.session_id] = session
        self._changed()
        return session.session_id

    def _touch(self, session_id: str, messages: list[Any]) -> bool:
        calls = sum(1 for m in messages if isinstance(m, dict) and m.get("method") == "tools/call")
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            session.last_seen = self._clock()
            session.calls += calls
        if calls:
            self._changed()
        return True

    def _changed(self) -> None:
        if self._on_clients_changed is not None:
            try:
                self._on_clients_changed()
            except Exception:  # noqa: BLE001 - a listener error must not break a request
                logger.exception("MCP client listener failed")


def _is_local(netloc: Optional[str], *, with_port: Optional[int]) -> bool:
    netloc = str(netloc or "").strip().lower()
    if not netloc:
        return False
    if netloc.startswith("["):
        host, _, rest = netloc[1:].partition("]")
        host, port = f"[{host}]", rest.lstrip(":")
    else:
        host, _, port = netloc.partition(":")
    if host not in _LOCAL_HOSTS:
        return False
    return with_port is None or not port or port == str(with_port)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # never share the port with another listener (Windows semantics)
    owner: McpHttpServer
    stopped = False


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    server_version = "HMETAnalyzerMCP"
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        self.server.owner.track(self.connection, True)

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            self.server.owner.track(self.connection, False)

    # -- verbs -----------------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        if not self._admit():
            return
        version = self.headers.get(VERSION_HEADER)
        if version and version not in SUPPORTED_PROTOCOL_VERSIONS:
            self._send(400, _error(None, -32600, f"Unsupported protocol version {version}"))
            return
        length = self._length()
        if length is None:
            return
        body = self.rfile.read(length)
        status, payload, headers = self.server.owner.handle_post(body, self.headers.get(SESSION_HEADER))
        self._send(status, payload, headers)

    def do_GET(self) -> None:  # noqa: N802
        if not self._admit():
            return
        # No server-to-client stream: everything comes back in the POST answers.
        self._send(405, None, {"Allow": "POST, DELETE"})

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._admit():
            return
        closed = self.server.owner.close_session(self.headers.get(SESSION_HEADER))
        self._send(200 if closed else 404, None)

    # -- checks ----------------------------------------------------------------------
    def _admit(self) -> bool:
        owner = self.server.owner
        if self.server.stopped:
            self._send(503, {"error": "The server has stopped."})
            return False
        if not owner.local_request(self.headers.get("Host"), self.headers.get("Origin")):
            self._send(403, {"error": "Only this computer may connect."})
            return False
        if urlsplit(self.path).path.rstrip("/") != PATH:
            self._send(404, {"error": "Not found; the MCP endpoint is /mcp."})
            return False
        if not owner.authorised(self.headers.get("Authorization")):
            self._send(401, {"error": "Missing or wrong access key."}, {"WWW-Authenticate": 'Bearer realm="hmet-analyzer"'})
            return False
        return True

    def _length(self) -> Optional[int]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(413, {"error": "Request too large."})
            self.close_connection = True
            return None
        return length

    def _send(self, status: int, payload: Optional[Any], headers: Optional[dict[str, str]] = None) -> None:
        data = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if status >= 400:
            # The request body may be unread; do not reuse the connection.
            self.close_connection = True
            self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - base class name
        logger.debug("MCP HTTP %s - " + format, self.address_string(), *args)


__all__ = ["HOST", "PATH", "McpHttpServer", "new_access_key"]
