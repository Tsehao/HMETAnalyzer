"""Local llama.cpp runtime management (Bridge, headless).

Starts, health-checks, talks to and stops ``llama-server`` processes, and keeps at
most one chat model loaded under a GPU VRAM cap. See
docs/architecture/MCP_RAG_LOCAL_LLM_PLAN.md sections 7.2, 7.3 and 7.7.

Rules for this module:
* No Qt and no heavy libraries. Core is reached only through
  ``headgaze_v01.api.llm``, imported lazily so the module loads without it.
* Only 127.0.0.1 is used, and requests never go through a proxy.
* Every server gets a random port and a random API key for its own run.

The embedding server is a second ``LlamaServer`` with ``embedding=True``; its
GPU budget is what the chat server leaves under the same cap.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger(__name__)

CHAT_CTX_TOKENS = 8192
EMBED_CTX_TOKENS = 2048
# A whole chunk must fit one micro-batch, or llama-server rejects the embedding input.
EMBED_EXTRA_ARGS: tuple[str, ...] = ("-b", "2048", "-ub", "2048")
EMBED_TIMEOUT_S = 120.0
CAP_TOLERANCE = 1.05
_RUNTIME_START_REASONS = frozenset(
    {"exe_missing", "model_missing", "port_unavailable", "exited", "timeout", "over_cap", "not_running"}
)
_LLM_REQUEST_REASONS = frozenset({"http_error", "network_error", "bad_response"})
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


_LOG_RESET_BYTES = 5 * 1024 * 1024


class RuntimeStartError(RuntimeError):
    """Raised when a llama-server process cannot be started or does not become ready."""

    def __init__(self, reason: str, message: str) -> None:
        if reason not in _RUNTIME_START_REASONS:
            raise ValueError(f"Unknown runtime start reason: {reason}")
        super().__init__(message)
        self.reason = reason


class LlmRequestError(RuntimeError):
    """Raised when a request to a running llama-server fails."""

    def __init__(self, reason: str, message: str) -> None:
        if reason not in _LLM_REQUEST_REASONS:
            raise ValueError(f"Unknown LLM request reason: {reason}")
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class LlamaServerConfig:
    server_exe: Path
    model_path: Path
    n_gpu_layers: int
    ctx_tokens: int = CHAT_CTX_TOKENS
    embedding: bool = False
    log_path: Optional[Path] = None
    startup_timeout_s: float = 180.0
    extra_args: tuple[str, ...] = ()


def build_server_args(config: LlamaServerConfig, port: int, api_key: str) -> list[str]:
    """Return the llama-server command line for one run (pure function)."""
    args = [
        str(config.server_exe),
        "-m",
        str(config.model_path),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--api-key",
        api_key,
        "--fit",
        "off",
        "-ngl",
        str(config.n_gpu_layers),
        "-c",
        str(config.ctx_tokens),
        "-np",
        "1",
        "--no-webui",
        # Level 4: this llama.cpp build logs the device buffer sizes
        # (load_tensors / KV / compute) only from level 4 up; the cap check reads them.
        "-lv",
        "4",
    ]
    args += ["--embedding"] if config.embedding else ["--reasoning", "off"]
    args += list(config.extra_args)
    return args


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except OSError as exc:
            raise RuntimeStartError("port_unavailable", f"No free local port: {exc}") from exc
        return int(sock.getsockname()[1])


def _http_status(url: str, timeout_s: float) -> Optional[int]:
    """Return the HTTP status for a GET, or None when the connection fails."""
    try:
        with _NO_PROXY_OPENER.open(url, timeout=timeout_s) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, OSError):
        return None


# --- Windows job object -----------------------------------------------------------
# A job with KILL_ON_JOB_CLOSE ends llama-server when HMET exits or crashes, because the
# OS closes the last handle to the job. Any failure only logs a warning: the normal
# stop() path still runs, and the process is then only cleaned up on a clean exit.

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


def _assign_to_kill_job(pid_handle: int) -> Optional[int]:
    if os.name != "nt":
        return None
    job = None
    try:
        import ctypes
        from ctypes import wintypes

        class _IOCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class _BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimitInformation),
                ("IoInfo", _IOCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle_t = ctypes.c_void_p
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = handle_t
        kernel32.SetInformationJobObject.argtypes = [
            handle_t,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [handle_t, handle_t]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [handle_t]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
        if not kernel32.AssignProcessToJobObject(job, pid_handle):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        return int(job)
    except Exception as exc:  # noqa: BLE001 - job object is best effort
        logger.warning("llama-server job object unavailable: %s", exc)
        if job:
            _close_job_handle(job)
        return None


def _close_job_handle(job: int) -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(ctypes.c_void_p(job))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not close llama-server job handle: %s", exc)


class LlamaServer:
    """One llama-server subprocess bound to 127.0.0.1 with its own API key.

    ``argv_prefix`` is for tests only: it replaces the executable and its leading
    arguments, so a Python fake can stand in for llama-server.
    """

    def __init__(
        self,
        config: LlamaServerConfig,
        *,
        argv_prefix: Optional[Sequence[str]] = None,
    ) -> None:
        self._config = config
        self._argv_prefix = list(argv_prefix) if argv_prefix else None
        self._log_path = (
            Path(config.log_path)
            if config.log_path is not None
            else Path(tempfile.gettempdir()) / "hmet-llama-server.log"
        )
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._job: Optional[int] = None
        self._port: Optional[int] = None
        self._api_key: Optional[str] = None
        self._log_offset = 0

    # --- properties ---------------------------------------------------------------

    @property
    def running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def port(self) -> Optional[int]:
        return self._port

    @property
    def base_url(self) -> Optional[str]:
        return None if self._port is None else f"http://127.0.0.1:{self._port}"

    @property
    def api_key(self) -> Optional[str]:
        return self._api_key

    @property
    def pid(self) -> Optional[int]:
        return None if self._proc is None else self._proc.pid

    @property
    def log_path(self) -> Path:
        return self._log_path

    def log_text(self, max_bytes: int = 200_000) -> str:
        """Return the tail of the text this server run wrote to the log."""
        if not self._log_path.exists():
            return ""
        size = self._log_path.stat().st_size
        begin = max(self._log_offset, size - max_bytes, 0)
        with open(self._log_path, "rb") as fh:
            fh.seek(begin)
            data = fh.read(max(0, size - begin))
        return data.decode("utf-8", errors="replace")

    # --- lifecycle ----------------------------------------------------------------

    def start(self) -> None:
        """Start the process and wait until ``/health`` returns 200."""
        with self._lock:
            if self.running:
                return
            self._cleanup_locked()
            exe = Path(self._config.server_exe)
            model = Path(self._config.model_path)
            if not exe.is_file():
                raise RuntimeStartError("exe_missing", f"llama-server not found: {exe}")
            if not model.is_file():
                raise RuntimeStartError("model_missing", f"Model file not found: {model.name}")

            port = _free_local_port()
            api_key = secrets.token_urlsafe(24)
            argv = build_server_args(self._config, port, api_key)
            if self._argv_prefix is not None:
                argv = self._argv_prefix + argv[1:]

            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            size = self._log_path.stat().st_size if self._log_path.exists() else 0
            # Start a fresh log once it grows past the limit; one run's log is small.
            mode = "wb" if size > _LOG_RESET_BYTES else "ab"
            self._log_offset = 0 if mode == "wb" else size
            log_fh = open(self._log_path, mode)
            try:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    cwd=str(exe.parent),
                    creationflags=_CREATE_NO_WINDOW,
                )
            except OSError as exc:
                raise RuntimeStartError("exited", f"llama-server could not start: {exc}") from exc
            finally:
                log_fh.close()

            self._proc = proc
            self._port = port
            self._api_key = api_key
            handle = getattr(proc, "_handle", None)
            if handle is not None:
                self._job = _assign_to_kill_job(int(handle))
            try:
                self._wait_until_healthy()
            except BaseException:
                self.stop()
                raise

    def _wait_until_healthy(self) -> None:
        assert self._proc is not None and self._port is not None
        deadline = time.monotonic() + self._config.startup_timeout_s
        health_url = f"{self.base_url}/health"
        while True:
            returncode = self._proc.poll()
            if returncode is not None:
                raise RuntimeStartError(
                    "exited",
                    f"llama-server exited with code {returncode} during startup.\n"
                    + _tail_lines(self.log_text(), 20),
                )
            if _http_status(health_url, timeout_s=2.0) == 200:
                return
            if time.monotonic() >= deadline:
                raise RuntimeStartError(
                    "timeout",
                    f"llama-server was not ready within {self._config.startup_timeout_s:g} s.",
                )
            time.sleep(0.25)

    def stop(self, timeout_s: float = 5.0) -> None:
        """Terminate the process (kill after ``timeout_s``). Idempotent."""
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            self._cleanup_locked()

    def _cleanup_locked(self) -> None:
        self._proc = None
        self._port = None
        self._api_key = None
        if self._job is not None:
            _close_job_handle(self._job)
            self._job = None

    # --- requests -----------------------------------------------------------------

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        json_schema: Optional[dict[str, Any]] = None,
        max_tokens: int = 512,
        temperature: float = 0.2,
        timeout_s: float = 120.0,
    ) -> dict[str, Any]:
        """POST /v1/chat/completions and return content, finish reason, usage and timings."""
        payload: dict[str, Any] = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": json_schema, "strict": True},
            }
        data = self._post_json("/v1/chat/completions", payload, timeout_s)
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
            finish_reason = choice.get("finish_reason") or ""
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LlmRequestError("bad_response", "Chat response has no choices.") from exc
        if not isinstance(content, str):
            raise LlmRequestError("bad_response", "Chat response content is not text.")
        usage = data.get("usage")
        timings = data.get("timings")
        return {
            "content": content,
            "finish_reason": str(finish_reason),
            "usage": dict(usage) if isinstance(usage, dict) else {},
            "timings": dict(timings) if isinstance(timings, dict) else {},
        }

    def chat_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int = 512,
        temperature: float = 0.2,
        timeout_s: float = 120.0,
        cancel: Optional[Callable[[], bool]] = None,
        on_finish: Optional[Callable[[str], None]] = None,
    ) -> Iterator[str]:
        """POST /v1/chat/completions with ``stream: true`` and yield content pieces.

        Reads the server-sent events line by line. ``cancel`` is checked between pieces;
        when it returns True the connection is closed, which makes llama-server stop the slot.
        Reasoning text (``reasoning_content``) is not yielded. ``on_finish`` gets the
        stream's ``finish_reason`` ("stop", "length", ...) once the server sends it.
        """
        if not self.running or self.base_url is None or self._api_key is None:
            raise LlmRequestError("network_error", "The local model server is not running.")
        payload = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        request = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Authorization": f"Bearer {self._api_key}",
            },
        )
        try:
            resp = _NO_PROXY_OPENER.open(request, timeout=timeout_s)
        except urllib.error.HTTPError as exc:
            detail = _safe_read(exc)
            raise LlmRequestError(
                "http_error", f"Local model server returned HTTP {exc.code}: {detail}"
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise LlmRequestError("network_error", f"Local model request failed: {exc}") from exc
        with resp:
            for piece in _sse_content_pieces(resp, on_finish=on_finish):
                if cancel is not None and cancel():
                    return
                yield piece

    def embed(self, texts: list[str], timeout_s: float = 60.0) -> list[list[float]]:
        """POST /v1/embeddings and return one vector per input text, in input order."""
        data = self._post_json("/v1/embeddings", {"input": list(texts)}, timeout_s)
        try:
            items = list(data["data"])
            if any(not isinstance(item, dict) for item in items):
                raise TypeError("embedding item is not an object")
            if all("index" in item for item in items):
                items.sort(key=lambda item: int(item["index"]))
            vectors = [[float(x) for x in item["embedding"]] for item in items]
        except (KeyError, TypeError, ValueError) as exc:
            raise LlmRequestError("bad_response", "Embedding response is malformed.") from exc
        if len(vectors) != len(texts):
            raise LlmRequestError("bad_response", "Embedding count does not match input.")
        return vectors

    def _post_json(self, path: str, payload: dict[str, Any], timeout_s: float) -> Any:
        if not self.running or self.base_url is None or self._api_key is None:
            raise LlmRequestError("network_error", "The local model server is not running.")
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
        )
        try:
            with _NO_PROXY_OPENER.open(request, timeout=timeout_s) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = _safe_read(exc)
            raise LlmRequestError(
                "http_error", f"Local model server returned HTTP {exc.code}: {detail}"
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise LlmRequestError("network_error", f"Local model request failed: {exc}") from exc
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LlmRequestError("bad_response", "Response is not valid JSON.") from exc


def _sse_content_pieces(
    lines: Iterable[bytes], *, on_finish: Optional[Callable[[str], None]] = None
) -> Iterator[str]:
    """Content pieces of an OpenAI-style chat stream (``data: {...}`` lines, ``[DONE]`` ends).

    A ``data:`` line with an ``error`` object raises :class:`LlmRequestError`; lines that are
    not JSON are skipped. The first non-empty ``finish_reason`` goes to ``on_finish``.
    """
    finished = False
    for raw in lines:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body == "[DONE]":
            return
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        error = data.get("error")
        if isinstance(error, dict):
            raise LlmRequestError("http_error", str(error.get("message") or "Local model stream failed."))
        try:
            choice = data["choices"][0]
            delta = choice.get("delta") or {}
        except (KeyError, IndexError, TypeError, AttributeError):
            continue
        content = delta.get("content") if isinstance(delta, dict) else None
        if isinstance(content, str) and content:
            yield content
        reason = choice.get("finish_reason")
        if on_finish is not None and not finished and isinstance(reason, str) and reason:
            finished = True
            on_finish(reason)


def _tail_lines(text: str, count: int) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-count:])


def _safe_read(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read(300).decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - error detail is optional
        return ""


# --- model manager ----------------------------------------------------------------


@dataclass(frozen=True)
class ChatServerInfo:
    base_url: str
    api_key: str
    n_gpu_layers: int
    offload_all: bool
    est_vram_mib: int
    measured_vram_mib: Optional[int]
    layer_count: int
    restarted_for_cap: bool


@dataclass(frozen=True)
class EmbeddingServerInfo:
    base_url: str
    api_key: str
    n_gpu_layers: int
    est_vram_mib: int
    measured_vram_mib: Optional[int]


def _gpu_usage_mib(info: Any) -> int:
    """Graphics memory one server uses: the measured figure, else the estimate."""
    measured = info.measured_vram_mib
    return int(measured if measured is not None else info.est_vram_mib)


class LocalModelManager:
    """Owns at most one chat and one embedding llama-server under a shared VRAM cap.

    The chat server is planned within the cap minus what a running embedding server
    uses on the GPU. The embedding server is planned within the cap minus what a
    running chat server uses. Each server has its own idle timer; a GPU workload
    stops whichever of them hold layers on the graphics card.
    """

    def __init__(
        self,
        *,
        server_exe_provider: Callable[[], Optional[Path]],
        log_dir: Path,
        idle_timeout_s: float = 600.0,
        clock: Callable[[], float] = time.monotonic,
        server_factory: Callable[[LlamaServerConfig], Any] = LlamaServer,
        core: Any = None,
        poll_interval_s: float = 5.0,
    ) -> None:
        self._server_exe_provider = server_exe_provider
        self._log_dir = Path(log_dir)
        self._idle_timeout_s = float(idle_timeout_s)
        self._clock = clock
        self._server_factory = server_factory
        self._core_override = core
        self._poll_interval_s = float(poll_interval_s)
        self._lock = threading.RLock()
        self._server: Any = None
        self._model_path: Optional[Path] = None
        self._cap_mib: Optional[int] = None
        self._info: Optional[ChatServerInfo] = None
        self._deadline: Optional[float] = None
        self._embed_server: Any = None
        self._embed_model_path: Optional[Path] = None
        self._embed_cap_mib: Optional[int] = None
        self._embed_info: Optional[EmbeddingServerInfo] = None
        self._embed_deadline: Optional[float] = None
        self._paused_for_gpu: Optional[str] = None
        # Context size for the chat server, and whether the idle timer may unload the models
        # (Settings "Start" keeps them loaded until "Stop").
        self._chat_ctx_tokens: int = CHAT_CTX_TOKENS
        self._running_ctx_tokens: Optional[int] = None
        self._keep_loaded = False
        self._unregister_hook: Optional[Callable[[], None]] = None
        self._wake = threading.Event()
        self._watch_thread: Optional[threading.Thread] = None

    @property
    def paused_for_gpu(self) -> Optional[str]:
        with self._lock:
            return self._paused_for_gpu

    # --- chat server ----------------------------------------------------------------

    @property
    def chat_ctx_tokens(self) -> int:
        with self._lock:
            return self._chat_ctx_tokens

    def set_chat_ctx_tokens(self, ctx_tokens: int) -> None:
        """Context size used by later ``ensure_chat`` calls that do not pass one."""
        with self._lock:
            self._chat_ctx_tokens = max(512, int(ctx_tokens))

    @property
    def keep_loaded(self) -> bool:
        with self._lock:
            return self._keep_loaded

    def set_keep_loaded(self, keep: bool) -> None:
        """True: the idle timer does not unload the models (a process that exits is still cleaned up)."""
        with self._lock:
            self._keep_loaded = bool(keep)
            if not keep:
                if self._server is not None:
                    self._touch_locked()
                if self._embed_server is not None:
                    self._touch_embed_locked()

    def ensure_chat(self, model_path: Path, cap_mib: int, *, ctx_tokens: Optional[int] = None) -> ChatServerInfo:
        """Return a running chat server for this model, starting or restarting it if needed.

        ``ctx_tokens`` None uses the configured context size (``set_chat_ctx_tokens``).
        """
        model_path = Path(model_path)
        cap_mib = int(cap_mib)
        with self._lock:
            ctx = max(512, int(ctx_tokens)) if ctx_tokens is not None else self._chat_ctx_tokens
            self._paused_for_gpu = None
            if (
                self._server is not None
                and self._server.running
                and self._model_path == model_path
                and self._cap_mib == cap_mib
                and self._running_ctx_tokens == ctx
                and self._info is not None
            ):
                self._touch_locked()
                return self._info

            self._stop_locked("switching model, cap or context size")
            self._running_ctx_tokens = ctx
            core = self._core()
            summary = core.read_gguf_summary(model_path)
            budget = self._chat_budget_locked(cap_mib)
            plan = core.plan_gpu_layers(summary, budget, ctx_tokens=ctx)
            try:
                return self._start_and_check_cap(core, summary, model_path, plan, cap_mib, budget)
            except BaseException:
                self._stop_locked("start failed")
                raise

    def _chat_budget_locked(self, cap_mib: int) -> int:
        """VRAM the chat server may plan for: the cap minus a running embedding server's GPU use."""
        embed = self._embed_info
        if embed is None or self._embed_server is None or not self._embed_server.running:
            return cap_mib
        if int(embed.n_gpu_layers) <= 0:
            return cap_mib
        return max(0, cap_mib - _gpu_usage_mib(embed))

    def _start_and_check_cap(
        self,
        core: Any,
        summary: Any,
        model_path: Path,
        plan: Any,
        cap_mib: int,
        budget: int,
    ) -> ChatServerInfo:
        server = self._start_with_plan(model_path, plan)
        self._server = server  # stored first so every stop path below can reach it
        measured = self._measure(core, server)
        restarted = False

        if measured is not None and plan.n_gpu_layers > 0 and _over_cap(measured, budget):
            logger.warning(
                "Local model over cap: measured=%d MiB budget=%d MiB, restarting with fewer layers",
                measured,
                budget,
            )
            self._stop_locked("over VRAM cap, restarting")
            reduced_cap = max(0, budget - (measured - int(plan.est_vram_mib)))
            plan = core.plan_gpu_layers(summary, reduced_cap, ctx_tokens=self._running_ctx_tokens or CHAT_CTX_TOKENS)
            server = self._start_with_plan(model_path, plan)
            self._server = server
            measured = self._measure(core, server)
            restarted = True
            if measured is not None and _over_cap(measured, budget):
                self._stop_locked("still over VRAM cap")
                raise RuntimeStartError(
                    "over_cap",
                    f"Local model uses {measured} MiB, above the {budget} MiB budget.",
                )

        self._model_path = model_path
        self._cap_mib = cap_mib
        self._info = ChatServerInfo(
            base_url=server.base_url,
            api_key=server.api_key,
            n_gpu_layers=int(plan.n_gpu_layers),
            offload_all=bool(plan.offload_all),
            est_vram_mib=int(plan.est_vram_mib),
            measured_vram_mib=measured,
            layer_count=int(plan.layer_count),
            restarted_for_cap=restarted,
        )
        logger.info(
            "Local model started: layers=%d est=%d MiB measured=%s MiB cap=%d MiB budget=%d MiB",
            self._info.n_gpu_layers,
            self._info.est_vram_mib,
            "n/a" if measured is None else str(measured),
            cap_mib,
            budget,
        )
        self._touch_locked()
        self._ensure_watch_locked()
        return self._info

    def _start_with_plan(self, model_path: Path, plan: Any) -> Any:
        return self._launch(model_path, plan, embedding=False)

    def _launch(self, model_path: Path, plan: Any, *, embedding: bool) -> Any:
        exe = self._server_exe_provider()
        if exe is None:
            raise RuntimeStartError("exe_missing", "The llama.cpp runtime is not installed.")
        config = LlamaServerConfig(
            server_exe=Path(exe),
            model_path=model_path,
            n_gpu_layers=int(plan.n_gpu_layers),
            ctx_tokens=EMBED_CTX_TOKENS if embedding else (self._running_ctx_tokens or CHAT_CTX_TOKENS),
            embedding=embedding,
            extra_args=EMBED_EXTRA_ARGS if embedding else (),
            log_path=self._log_dir / ("llama-embed.log" if embedding else "llama-chat.log"),
        )
        server = self._server_factory(config)
        server.start()
        return server

    def _measure(self, core: Any, server: Any) -> Optional[int]:
        return core.parse_server_vram_mib(server.log_text())

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        """Send one chat request to the running chat server and reset its idle timer.

        The request runs outside the lock, so the idle watcher is not held up while
        the model answers. Call ``ensure_chat`` first.
        """
        with self._lock:
            server = self._server
            if server is None or not server.running:
                raise LlmRequestError("network_error", "The local model server is not running.")
            self._touch_locked()
        return server.chat(messages, **kwargs)

    def warm_up(self, prompt_tokens: int = 900) -> None:
        """Send one long throw-away prompt so the first real question is not slow.

        Measured 2026-12-07 (Nemotron 3.5 Bolt E4B, Vulkan, 20 of 42 layers on the GPU): the
        first prompt longer than one batch ran at 117 tokens/s, later ones at about 1,170.
        llama-server's own warm-up uses an empty prompt and does not cover this.
        """
        filler = " ".join(["eye tracking fixation saccade"] * max(1, prompt_tokens // 4))
        self.chat([{"role": "user", "content": filler}], max_tokens=1, temperature=0.0)

    def chat_stream(self, messages: list[dict[str, Any]], **kwargs: Any) -> Iterator[str]:
        """Streaming form of :meth:`chat`; the idle timer is reset before and after the reply."""
        with self._lock:
            server = self._server
            if server is None or not server.running:
                raise LlmRequestError("network_error", "The local model server is not running.")
            self._touch_locked()
        stream = getattr(server, "chat_stream", None)
        if stream is None:  # a test stand-in without streaming answers in one piece
            on_finish = kwargs.get("on_finish")
            result = server.chat(messages, **{k: v for k, v in kwargs.items() if k not in ("cancel", "on_finish")}) or {}
            content = str(result.get("content", ""))
            if content:
                yield content
            if on_finish is not None and result.get("finish_reason"):
                on_finish(str(result["finish_reason"]))
            return
        try:
            yield from stream(messages, **kwargs)
        finally:
            with self._lock:
                if self._server is server:
                    self._touch_locked()

    # --- embedding server -----------------------------------------------------------

    def ensure_embedding(self, model_path: Path, cap_mib: int) -> EmbeddingServerInfo:
        """Return a running embedding server, starting it on CPU or GPU within the cap.

        The GPU budget is the cap minus the running chat server's use. A budget too
        small for any layer gives a CPU server; that is a normal result, not an error.
        """
        model_path = Path(model_path)
        cap_mib = int(cap_mib)
        with self._lock:
            if (
                self._embed_server is not None
                and self._embed_server.running
                and self._embed_model_path == model_path
                and self._embed_cap_mib == cap_mib
                and self._embed_info is not None
            ):
                self._touch_embed_locked()
                return self._embed_info

            self._stop_embed_locked("switching embedding model or cap")
            core = self._core()
            summary = core.read_gguf_summary(model_path)
            budget = self._embed_budget_locked(cap_mib)
            plan = core.plan_gpu_layers(summary, budget, ctx_tokens=EMBED_CTX_TOKENS)
            try:
                server = self._launch(model_path, plan, embedding=True)
                self._embed_server = server  # stored first so the stop path can reach it
                measured = self._measure(core, server)
            except BaseException:
                self._stop_embed_locked("start failed")
                raise

            info = EmbeddingServerInfo(
                base_url=server.base_url,
                api_key=server.api_key,
                n_gpu_layers=int(plan.n_gpu_layers),
                est_vram_mib=int(plan.est_vram_mib),
                measured_vram_mib=measured,
            )
            self._embed_model_path = model_path
            self._embed_cap_mib = cap_mib
            self._embed_info = info
            logger.info(
                "Embedding model started: layers=%d est=%d MiB measured=%s MiB cap=%d MiB budget=%d MiB",
                info.n_gpu_layers,
                info.est_vram_mib,
                "n/a" if measured is None else str(measured),
                cap_mib,
                budget,
            )
            self._touch_embed_locked()
            self._ensure_watch_locked()
            return info

    def _embed_budget_locked(self, cap_mib: int) -> int:
        """VRAM the embedding server may plan for: the cap minus a running chat server's use."""
        chat = self._info
        if chat is None or self._server is None or not self._server.running:
            return cap_mib
        return max(0, cap_mib - _gpu_usage_mib(chat))

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed texts with the running embedding server and reset its idle timer.

        Raises ``RuntimeStartError("not_running")`` when no embedding server is up; this
        call never starts one. Call ``ensure_embedding`` first.
        """
        with self._lock:
            server = self._embed_server
            if server is None or not server.running:
                raise RuntimeStartError("not_running", "The embedding model is not running.")
            self._touch_embed_locked()
        return server.embed(list(texts), timeout_s=EMBED_TIMEOUT_S)

    # --- shared lifecycle -----------------------------------------------------------

    def touch(self) -> None:
        """Reset the idle deadlines; call whenever a model is used."""
        with self._lock:
            self._touch_locked()
            self._touch_embed_locked()

    def _touch_locked(self) -> None:
        self._deadline = self._clock() + self._idle_timeout_s

    def _touch_embed_locked(self) -> None:
        self._embed_deadline = self._clock() + self._idle_timeout_s

    def check_idle(self) -> bool:
        """Stop each server whose process exited or whose idle deadline has passed.

        Returns True when at least one server was stopped.
        """
        with self._lock:
            stopped = False
            if self._server is not None:
                if not self._server.running:
                    self._stop_locked("process exited")
                    stopped = True
                elif not self._keep_loaded and self._deadline is not None and self._clock() >= self._deadline:
                    self._stop_locked(f"idle for {self._idle_timeout_s:g} s")
                    stopped = True
            if self._embed_server is not None:
                if not self._embed_server.running:
                    self._stop_embed_locked("process exited")
                    stopped = True
                elif (
                    not self._keep_loaded
                    and self._embed_deadline is not None
                    and self._clock() >= self._embed_deadline
                ):
                    self._stop_embed_locked(f"idle for {self._idle_timeout_s:g} s")
                    stopped = True
            return stopped

    def stop(self, reason: str) -> None:
        with self._lock:
            self._stop_locked(reason)
            self._stop_embed_locked(reason)

    def _stop_locked(self, reason: str) -> None:
        if self._server is None:
            return
        logger.info("Stopping local model: %s", reason)
        try:
            self._server.stop()
        finally:
            self._server = None
            self._info = None
            self._deadline = None

    def _stop_embed_locked(self, reason: str) -> None:
        if self._embed_server is None:
            return
        logger.info("Stopping embedding model: %s", reason)
        try:
            self._embed_server.stop()
        finally:
            self._embed_server = None
            self._embed_info = None
            self._embed_deadline = None
            self._embed_model_path = None
            self._embed_cap_mib = None

    def on_gpu_workload(self, kind: str) -> None:
        """Core hook: stop the models that hold graphics memory before a GPU job starts.

        ``paused_for_gpu`` is set only when a server was actually stopped. A server with
        no layers on the graphics card keeps running: it holds no graphics memory.
        """
        with self._lock:
            chat_on_gpu = self._server is not None and (
                self._info is None or int(self._info.n_gpu_layers) > 0
            )
            embed_on_gpu = self._embed_server is not None and (
                self._embed_info is None or int(self._embed_info.n_gpu_layers) > 0
            )
            if not chat_on_gpu and not embed_on_gpu:
                return
            if chat_on_gpu:
                self._stop_locked(f"gpu workload {kind}")
            if embed_on_gpu:
                self._stop_embed_locked(f"gpu workload {kind}")
            self._paused_for_gpu = str(kind)

    def install_gpu_hook(self) -> None:
        with self._lock:
            if self._unregister_hook is not None:
                return
            self._unregister_hook = self._core().register_gpu_workload_hook(self.on_gpu_workload)

    def shutdown(self) -> None:
        with self._lock:
            unregister = self._unregister_hook
            self._unregister_hook = None
            if unregister is not None:
                unregister()
            self._stop_locked("shutdown")
            self._stop_embed_locked("shutdown")
            self._wake.set()

    def try_status(self) -> Optional[dict[str, Any]]:
        """``status()`` without waiting: None while another thread holds the lock (a model is loading).

        For the GUI thread, which must not wait for a model to load.
        """
        if not self._lock.acquire(blocking=False):
            return None
        try:
            return self.status()
        finally:
            self._lock.release()

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self._server is not None and bool(self._server.running)
            info = self._info if running else None
            embed_running = self._embed_server is not None and bool(self._embed_server.running)
            embed = self._embed_info if embed_running else None
            return {
                "running": running,
                "model_file": self._model_path.name if running and self._model_path else None,
                "n_gpu_layers": info.n_gpu_layers if info else None,
                "est_vram_mib": info.est_vram_mib if info else None,
                "measured_vram_mib": info.measured_vram_mib if info else None,
                "paused_for_gpu": self._paused_for_gpu,
                "ctx_tokens": self._running_ctx_tokens if running else None,
                "keep_loaded": self._keep_loaded,
                "embedding": {
                    "running": embed_running,
                    "model_file": (
                        self._embed_model_path.name if embed_running and self._embed_model_path else None
                    ),
                    "n_gpu_layers": embed.n_gpu_layers if embed else None,
                    "est_vram_mib": embed.est_vram_mib if embed else None,
                    "measured_vram_mib": embed.measured_vram_mib if embed else None,
                },
            }

    def _ensure_watch_locked(self) -> None:
        if self._watch_thread is not None and self._watch_thread.is_alive():
            return
        self._wake = threading.Event()
        thread = threading.Thread(
            target=self._watch_loop,
            args=(self._wake,),
            name="local-model-idle-watch",
            daemon=True,
        )
        self._watch_thread = thread
        thread.start()

    def _watch_loop(self, wake: threading.Event) -> None:
        while not wake.wait(self._poll_interval_s):
            with self._lock:
                if self._server is None and self._embed_server is None:
                    self._watch_thread = None
                    return
                self.check_idle()

    def _core(self) -> Any:
        if self._core_override is not None:
            return self._core_override
        from headgaze_v01.api import llm as llm_api

        return SimpleNamespace(
            read_gguf_summary=llm_api.read_gguf_summary,
            plan_gpu_layers=llm_api.plan_gpu_layers,
            parse_server_vram_mib=llm_api.parse_server_vram_mib,
            register_gpu_workload_hook=llm_api.register_gpu_workload_hook,
        )


def _over_cap(measured: int, cap_mib: int) -> bool:
    return measured > cap_mib * CAP_TOLERANCE
