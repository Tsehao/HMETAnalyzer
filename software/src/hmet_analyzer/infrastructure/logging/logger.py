"""Application-wide logging and diagnostic context.

The application has two kinds of callers that need to write logs:

* the PySide6 application layer, which historically used :mod:`loguru`;
* the bundled V01 engine, which uses the standard-library ``logging`` API.

This module keeps both APIs working while giving the application one durable
logging destination. ``setup_logging`` is intentionally the only place that
installs handlers. Callers should use the existing ``loguru.logger`` for
ordinary messages or ``log_event`` for structured lifecycle events.

The default destination is a per-user application log directory so startup
failures are retained even when no project has been opened yet. A deployment
or a test can override it with ``HMET_LOG_DIR`` (or
``HMET_ANALYZER_LOG_DIR``). Each session writes:

``app.log``
    Human-readable application and UI log.
``pipeline.log``
    Backend/inference log. Standard-library records from ``headgaze_v01``
    are routed here automatically.
``error.log``
    ERROR and CRITICAL records from both channels.
``events.jsonl``
    One structured JSON record per event for later filtering and bug reports.

The implementation deliberately avoids writing raw gaze samples, image bytes,
tokens, or model prompts. Structured details are bounded and sensitive field
names are redacted before they reach disk.
"""

from __future__ import annotations

import atexit
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime, timezone
from enum import Enum
import hashlib
import itertools
import logging as stdlib_logging
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import traceback
from typing import Any, Iterator, Mapping
import uuid

from loguru import logger

from .session_console import console_sink


_MAX_VALUE_LENGTH = 600
_MAX_SEQUENCE_ITEMS = 24
_DEFAULT_ASYNC_QUEUE_SIZE = 2048
_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
)
_MASK_RLE_KEY_PARTS = ("mask_rle",)

_context: ContextVar[dict[str, Any]] = ContextVar(
    "hmet_log_context",
    default={},
)
_lock = threading.RLock()
_state: "LoggingPaths | None" = None
_handler_ids: list[int] = []
_async_sinks: list["_BoundedAsyncSink"] = []
_stdlib_handler: "_InterceptHandler | None" = None
_previous_root_level: int | None = None
_previous_sys_excepthook: Any = None
_previous_threading_excepthook: Any = None
_previous_warnings_capture = False
_qt_message_handler_installed = False
_atexit_registered = False


class _LogFilePath(type(Path())):
    """Path subclass that flushes async log sinks before test/support reads."""

    def read_text(self, *args: Any, **kwargs: Any) -> str:
        flush_logging()
        return super().read_text(*args, **kwargs)

    def read_bytes(self) -> bytes:
        flush_logging()
        return super().read_bytes()


class _BoundedAsyncSink:
    """Non-blocking bounded queue wrapper around a Loguru file sink."""

    def __init__(
        self,
        inner_sink: Any,
        *,
        name: str = "log",
        maxsize: int = _DEFAULT_ASYNC_QUEUE_SIZE,
        is_jsonl: bool = False,
    ) -> None:
        self._inner_sink = inner_sink
        self._name = name
        self._is_jsonl = is_jsonl
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=max(1, int(maxsize)))
        self._state_lock = threading.Lock()
        self._flush_cond = threading.Condition(self._state_lock)
        self._pending_dropped: int = 0
        self._total_dropped: int = 0
        self._inflight: int = 0
        self._stopped = False
        self._sentinel = object()
        self._worker = threading.Thread(
            target=self._run,
            name=f"hmet-log-sink-{name}",
            daemon=True,
        )
        self._worker.start()

    @property
    def dropped_count(self) -> int:
        with self._state_lock:
            return self._total_dropped

    def write(self, message: Any) -> None:
        with self._state_lock:
            if self._stopped:
                return
            try:
                self._queue.put_nowait(message)
                self._inflight += 1
            except queue.Full:
                self._pending_dropped += 1
                self._total_dropped += 1

    def _format_drop_notice(self, dropped: int) -> str:
        if self._is_jsonl:
            import json

            payload = {
                "text": (
                    f"[hmet-logging] dropped {dropped} log record(s) due to full async queue\n"
                ),
                "record": {
                    "extra": {
                        "event": "logging.dropped",
                        "log_channel": "app",
                        "context": {},
                        "details": {"dropped_count": dropped, "sink": self._name},
                    }
                },
            }
            return json.dumps(payload, ensure_ascii=False) + "\n"
        return (
            "1970-01-01T00:00:00.000Z | WARNING  | "
            "hmet_analyzer.infrastructure.logging:write:0 | "
            f"Dropped {dropped} log record(s) due to full async queue | "
            f"event=logging.dropped | details={{\"dropped_count\":{dropped},\"sink\":\"{self._name}\"}}\n"
        )

    def _drain_pending_drops(self) -> None:
        with self._state_lock:
            dropped = self._pending_dropped
            self._pending_dropped = 0
        if dropped > 0:
            try:
                self._inner_sink.write(self._format_drop_notice(dropped))
            except Exception:
                pass

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is self._sentinel:
                self._drain_pending_drops()
                with self._flush_cond:
                    self._flush_cond.notify_all()
                break
            try:
                self._drain_pending_drops()
                self._inner_sink.write(item)
            except Exception:
                pass
            finally:
                with self._flush_cond:
                    self._inflight = max(0, self._inflight - 1)
                    if self._inflight == 0 and self._queue.empty():
                        self._flush_cond.notify_all()

    def flush(self, timeout_s: float = 2.0) -> bool:
        if threading.current_thread() is self._worker:
            return True
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._flush_cond:
            while (self._inflight > 0 or not self._queue.empty()) and not self._stopped:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._flush_cond.wait(timeout=remaining)
        self._drain_pending_drops()
        return True

    def stop(self, timeout_s: float = 2.0) -> None:
        self.flush(timeout_s=timeout_s)
        with self._state_lock:
            if self._stopped:
                return
            self._stopped = True
        try:
            self._queue.put(self._sentinel, timeout=0.5)
        except Exception:
            pass
        if threading.current_thread() is not self._worker:
            self._worker.join(timeout=max(0.1, float(timeout_s)))
        try:
            self._inner_sink.stop()
        except Exception:
            pass

    def tasks_to_complete(self) -> list[Any]:
        self.flush(timeout_s=2.0)
        tasks_to_complete = getattr(self._inner_sink, "tasks_to_complete", None)
        if callable(tasks_to_complete):
            return list(tasks_to_complete())
        return []

@dataclass(frozen=True)
class LoggingPaths:
    """Resolved paths for one application logging session."""

    log_dir: Path
    app_log: Path
    pipeline_log: Path
    error_log: Path
    events_log: Path
    session_id: str

    @property
    def files(self) -> tuple[Path, ...]:
        """Return log files in the order shown to users and support staff."""
        return (self.app_log, self.pipeline_log, self.error_log, self.events_log)


def default_log_dir() -> Path:
    """Return the platform-appropriate per-user log directory.

    ``HMET_LOG_DIR`` is the documented override. The longer alias is kept so
    packaged deployments can use a namespace-specific environment variable.
    """
    configured = os.environ.get("HMET_LOG_DIR") or os.environ.get("HMET_ANALYZER_LOG_DIR")
    if configured:
        return Path(configured).expanduser()

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "HMET Analyzer"
    if sys.platform.startswith("win"):
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (
            Path(local_app_data).expanduser()
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base / "HMET Analyzer" / "logs"

    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return base / "hmet-analyzer" / "logs"


def current_log_context() -> dict[str, Any]:
    """Return a copy of the diagnostic context for the current thread/task."""
    return dict(_context.get())


def set_log_context(**values: Any) -> None:
    """Update persistent context for the current execution context.

    ``None`` removes a field. The function is useful for project/recording
    selection changes, while :func:`log_context` is preferable for a scoped
    operation.
    """
    updated = current_log_context()
    for key, value in values.items():
        if value is None:
            updated.pop(key, None)
        else:
            updated[str(key)] = value
    _context.set(updated)


@contextmanager
def log_context(**values: Any) -> Iterator[dict[str, Any]]:
    """Temporarily add context fields to all logs in the current scope."""
    updated = current_log_context()
    for key, value in values.items():
        if value is None:
            updated.pop(key, None)
        else:
            updated[str(key)] = value
    token = _context.set(updated)
    try:
        yield dict(updated)
    finally:
        _context.reset(token)


def new_operation_id(prefix: str = "op") -> str:
    """Create a short, human-searchable operation/correlation ID."""
    safe_prefix = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in prefix)
    return f"{safe_prefix or 'op'}_{uuid.uuid4().hex[:12]}"


def _is_sensitive_key(key: object) -> bool:
    normalized = str(key).lower().replace("-", "_")
    return any(part in normalized for part in _SENSITIVE_KEY_PARTS)


def _is_mask_rle_key(key: object) -> bool:
    """Return whether a diagnostic mapping key contains a persisted mask RLE."""
    normalized = str(key).lower().replace("-", "_")
    return any(part in normalized for part in _MASK_RLE_KEY_PARTS)


def _summarize_mask_rle(value: Any) -> Any:
    """Keep RLE diagnostics bounded without removing it from the DTO itself."""
    if value is None:
        return None
    if isinstance(value, str):
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
        return {
            "_redacted": "mask_rle",
            "length": len(value),
            "sha256_12": digest,
        }
    return {
        "_redacted": "mask_rle",
        "type": type(value).__name__,
    }


def _truncate(value: str) -> str:
    if len(value) <= _MAX_VALUE_LENGTH:
        return value
    return f"{value[:_MAX_VALUE_LENGTH - 3]}..."


def _safe_value(value: Any, *, depth: int = 0) -> Any:
    """Convert a diagnostic value into a bounded, JSON-friendly value."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    # Qt signal audits can receive decoded video/thumbnail DTOs whose
    # ``bgra_bytes`` field contains the complete raster.  ``repr(bytes)``
    # expands that payload into the log and can monopolize the UI/logging
    # path.  Keep the diagnostic fact that a binary payload was present
    # without persisting pixels (or any other binary artifact), even beyond
    # the recursion depth limit.
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{type(value).__name__}:{len(value)} bytes len={len(value)}>"
    if isinstance(value, str):
        return _truncate(value)
    if isinstance(value, (Path, datetime, date, uuid.UUID)):
        return str(value)
    value_type = type(value)
    value_module = getattr(value_type, "__module__", "") or ""
    if value_module.startswith("numpy") and hasattr(value, "shape") and hasattr(value, "dtype"):
        return {
            "__type__": value_type.__name__,
            "shape": [int(dim) for dim in getattr(value, "shape", ())],
            "dtype": str(getattr(value, "dtype", "")),
            "nbytes": int(getattr(value, "nbytes", 0)),
        }
    if value_module.startswith("PySide6"):
        if value_type.__name__ in {"QImage", "QPixmap"} or (
            callable(getattr(value, "width", None))
            and callable(getattr(value, "height", None))
            and callable(getattr(value, "sizeInBytes", None))
        ):
            try:
                return (
                    f"<{value_type.__name__} {value.width()}x{value.height()} "
                    f"bytes={value.sizeInBytes()}>"
                )
            except Exception:
                return f"<{value_type.__name__}>"
        if value_type.__name__ == "QByteArray" and callable(getattr(value, "size", None)):
            try:
                size = int(value.size())
                return f"<QByteArray:{size} bytes len={size}>"
            except Exception:
                return "<QByteArray>"
    if isinstance(value, Enum):
        return _safe_value(value.value, depth=depth + 1)
    if isinstance(value, BaseException):
        return _exception_summary(value)
    if depth > 4:
        if isinstance(value, (Mapping, list, tuple, set, frozenset)):
            try:
                return f"<{value_type.__name__}:{len(value)}>"
            except Exception:
                return f"<{value_type.__name__}>"
        return f"<{value_type.__name__}>"
    if is_dataclass(value) and not isinstance(value, type):
        try:
            dc_fields = fields(value)
            result: dict[str, Any] = {}
            for field_info in itertools.islice(dc_fields, _MAX_SEQUENCE_ITEMS):
                key = field_info.name
                try:
                    field_val = getattr(value, key)
                except Exception:
                    field_val = f"<unreadable:{key}>"
                result[key] = (
                    "[REDACTED]"
                    if _is_sensitive_key(key)
                    else _summarize_mask_rle(field_val)
                    if _is_mask_rle_key(key)
                    else _safe_value(field_val, depth=depth + 1)
                )
            if len(dc_fields) > _MAX_SEQUENCE_ITEMS:
                result["_truncated_items"] = len(dc_fields) - _MAX_SEQUENCE_ITEMS
            return result
        except Exception:
            return f"<{value_type.__name__}>"
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return _safe_value(model_dump(mode="json"), depth=depth + 1)
        except Exception:
            pass
    if isinstance(value, Mapping):
        result = {}
        for key, item in itertools.islice(value.items(), _MAX_SEQUENCE_ITEMS):
            result[str(key)] = (
                "[REDACTED]"
                if _is_sensitive_key(key)
                else _summarize_mask_rle(item)
                if _is_mask_rle_key(key)
                else _safe_value(item, depth=depth + 1)
            )
        try:
            total_len = len(value)
        except Exception:
            total_len = 0
        if total_len > _MAX_SEQUENCE_ITEMS:
            result["_truncated_items"] = total_len - _MAX_SEQUENCE_ITEMS
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        seq_result = [
            _safe_value(item, depth=depth + 1)
            for item in itertools.islice(value, _MAX_SEQUENCE_ITEMS)
        ]
        try:
            total_len = len(value)
        except Exception:
            total_len = 0
        if total_len > _MAX_SEQUENCE_ITEMS:
            seq_result.append(f"... ({total_len - _MAX_SEQUENCE_ITEMS} more items)")
        return seq_result
    try:
        return _truncate(repr(value))
    except Exception:
        return f"<{value_type.__module__}.{value_type.__name__}>"


def _exception_summary(exc: BaseException) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "type": f"{exc.__class__.__module__}.{exc.__class__.__name__}",
        "message": _truncate(getattr(exc, "message", None) or str(exc)),
    }
    for name in ("code", "trace_id", "retryable", "recoverable", "suggested_action"):
        value = getattr(exc, name, None)
        if value is not None:
            summary[name] = _safe_value(value, depth=1)
    return summary


def _format_record(record: Mapping[str, Any]) -> str:
    """Format a loguru record without assuming optional ``extra`` keys exist."""
    timestamp = record["time"].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
    level = record["level"].name
    source = f"{record['name']}:{record['function']}:{record['line']}"
    message = str(record["message"]).replace("\n", "\\n")
    extra = record.get("extra", {})
    event = extra.get("event")
    context = extra.get("context") or {}
    details = extra.get("details") or {}
    metadata: list[str] = []
    if event:
        metadata.append(f"event={event}")
    if context:
        metadata.append("context=" + str(_safe_value(context)).replace("\n", "\\n"))
    if details:
        try:
            import json

            encoded = json.dumps(
                _safe_value(details), ensure_ascii=False, separators=(",", ":")
            )
        except Exception:
            encoded = f"<{type(details).__name__}>"
        metadata.append(f"details={encoded.replace(chr(10), chr(92) + 'n')}")
    suffix = " | " + " | ".join(metadata) if metadata else ""
    output = f"{timestamp}Z | {level:<8} | {source} | {message}{suffix}\n"
    exception = record.get("exception")
    if exception is not None and getattr(exception, "value", None) is not None:
        output += "".join(
            traceback.format_exception(
                exception.type,
                exception.value,
                exception.traceback,
            )
        )
    # A callable loguru format is parsed once more by the handler. Escape
    # braces from JSON/dict values and angle brackets from ``<module>`` style
    # function names so user/backend text cannot be interpreted as formatting
    # directives or colour tags.
    return (
        output.replace("{", "{{")
        .replace("}", "}}")
        .replace("<", "[")
        .replace(">", "]")
    )


def _channel_filter(channel: str):
    def predicate(record: Mapping[str, Any]) -> bool:
        return record.get("extra", {}).get("log_channel", "app") == channel

    return predicate


def _app_filter(record: Mapping[str, Any]) -> bool:
    return record.get("extra", {}).get("log_channel", "app") != "pipeline"


def _error_filter(record: Mapping[str, Any]) -> bool:
    return record["level"].no >= 40


def _resolve_paths(
    log_file: str | os.PathLike[str] | None,
    log_dir: str | os.PathLike[str] | None,
    pipeline_file: str | os.PathLike[str] | None,
    error_file: str | os.PathLike[str] | None,
    events_file: str | os.PathLike[str] | None,
) -> tuple[Path, Path, Path, Path, Path]:
    if log_file is not None:
        app_path = Path(log_file).expanduser()
        base = app_path.parent
    else:
        base = Path(log_dir).expanduser() if log_dir is not None else default_log_dir()
        app_path = base / "app.log"
    return (
        base,
        app_path,
        Path(pipeline_file).expanduser() if pipeline_file else base / "pipeline.log",
        Path(error_file).expanduser() if error_file else base / "error.log",
        Path(events_file).expanduser() if events_file else base / "events.jsonl",
    )


def _mkdir_or_fallback(path: Path) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "hmet-analyzer" / "logs"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _remove_stdlib_handler() -> None:
    global _stdlib_handler
    if _stdlib_handler is not None:
        root = stdlib_logging.getLogger()
        try:
            root.removeHandler(_stdlib_handler)
        except Exception:
            pass
        _stdlib_handler = None


def _wrap_handler_async(
    handler_id: int,
    *,
    name: str,
    maxsize: int,
    is_jsonl: bool = False,
) -> None:
    core = getattr(logger, "_core", None)
    handlers = getattr(core, "handlers", None)
    if not isinstance(handlers, Mapping):
        return
    handler = handlers.get(handler_id)
    inner_sink = getattr(handler, "_sink", None)
    if handler is None or inner_sink is None or isinstance(inner_sink, _BoundedAsyncSink):
        return
    async_sink = _BoundedAsyncSink(
        inner_sink,
        name=name,
        maxsize=maxsize,
        is_jsonl=is_jsonl,
    )
    handler._sink = async_sink
    _async_sinks.append(async_sink)


def flush_logging(timeout_s: float = 2.0) -> None:
    """Flush all active asynchronous file sinks up to ``timeout_s`` seconds."""
    with _lock:
        sinks = list(_async_sinks)
    for sink in sinks:
        try:
            sink.flush(timeout_s=timeout_s)
        except Exception:
            pass


def _remove_handlers() -> None:
    flush_logging(timeout_s=2.0)
    for handler_id in list(_handler_ids):
        try:
            logger.remove(handler_id)
        except Exception:
            pass
    _handler_ids.clear()
    for sink in list(_async_sinks):
        try:
            sink.stop(timeout_s=1.0)
        except Exception:
            pass
    _async_sinks.clear()


def setup_logging(
    log_file: str | os.PathLike[str] | None = None,
    *,
    log_dir: str | os.PathLike[str] | None = None,
    pipeline_file: str | os.PathLike[str] | None = None,
    error_file: str | os.PathLike[str] | None = None,
    events_file: str | os.PathLike[str] | None = None,
    level: str | int | None = None,
    console: bool = True,
    capture_stdlib: bool = True,
    install_exception_hooks: bool = True,
    async_write: bool = True,
    async_queue_size: int = _DEFAULT_ASYNC_QUEUE_SIZE,
    force: bool = False,
) -> LoggingPaths:
    """Configure the shared application logger and return its file paths.

    The function is idempotent for normal application startup. ``force=True``
    is useful for an isolated test or a command-line diagnostic that needs a
    fresh temporary destination.
    """
    global _state, _stdlib_handler, _previous_root_level, _previous_warnings_capture
    global _atexit_registered

    with _lock:
        if _state is not None and not force:
            return _state

        if _state is not None:
            shutdown_logging()
        else:
            _remove_handlers()
            _remove_stdlib_handler()

        base, app_path, pipeline_path, error_path, events_path = _resolve_paths(
            log_file, log_dir, pipeline_file, error_file, events_file
        )
        resolved_base = _mkdir_or_fallback(base)
        if base != resolved_base:
            app_path = resolved_base / app_path.name
            pipeline_path = resolved_base / pipeline_path.name
            error_path = resolved_base / error_path.name
            events_path = resolved_base / events_path.name
        try:
            for path in (app_path, pipeline_path, error_path, events_path):
                path.parent.mkdir(parents=True, exist_ok=True)
                # Opening in append mode verifies the actual write permission;
                # `mkdir(exist_ok=True)` alone cannot detect a read-only log
                # file or a directory that became unavailable.
                with path.open("a", encoding="utf-8"):
                    pass
        except OSError:
            # A custom file path may point to a directory that became
            # unavailable after `_mkdir_or_fallback` resolved the base. Keep
            # startup diagnostics available instead of making logging itself
            # crash the application.
            resolved_base = _mkdir_or_fallback(Path(tempfile.gettempdir()) / "hmet-analyzer" / "logs")
            app_path = resolved_base / "app.log"
            pipeline_path = resolved_base / "pipeline.log"
            error_path = resolved_base / "error.log"
            events_path = resolved_base / "events.jsonl"

        session_id = new_operation_id("session")
        _state = LoggingPaths(
            log_dir=resolved_base,
            app_log=_LogFilePath(app_path),
            pipeline_log=_LogFilePath(pipeline_path),
            error_log=_LogFilePath(error_path),
            events_log=_LogFilePath(events_path),
            session_id=session_id,
        )
        _context.set({"session_id": session_id})

        logger.remove()
        logger.configure(extra={"session_id": session_id})
        configured_level = level or os.environ.get("HMET_LOG_LEVEL", "DEBUG")
        if isinstance(configured_level, int):
            file_level: str | int = configured_level
            console_level: str | int = configured_level
        else:
            candidate = str(configured_level).upper()
            try:
                logger.level(candidate)
            except ValueError:
                candidate = "DEBUG"
            file_level = candidate
            console_level = "INFO"

        common_file_options = {
            "rotation": "10 MB",
            "retention": "10 days",
            "compression": "zip",
            "encoding": "utf-8",
            "enqueue": False,
            "backtrace": False,
            "diagnose": False,
            "format": _format_record,
        }

        if console:
            _handler_ids.append(
                logger.add(
                    sys.stderr,
                    level=console_level,
                    format=_format_record,
                    backtrace=False,
                    diagnose=False,
                )
            )
        # Run Monitor terminal: what the console shows, kept for this launch only.
        _handler_ids.append(
            logger.add(console_sink, level="INFO", format="{message}", backtrace=False, diagnose=False)
        )
        app_hid = logger.add(
            Path(app_path), level=file_level, filter=_app_filter, **common_file_options
        )
        _handler_ids.append(app_hid)
        pipeline_hid = logger.add(
            Path(pipeline_path),
            level=file_level,
            filter=_channel_filter("pipeline"),
            **common_file_options,
        )
        _handler_ids.append(pipeline_hid)
        error_hid = logger.add(
            Path(error_path), level="ERROR", filter=_error_filter, **common_file_options
        )
        _handler_ids.append(error_hid)
        events_hid = logger.add(
            Path(events_path),
            level=file_level,
            serialize=True,
            rotation="10 MB",
            retention="10 days",
            compression="zip",
            encoding="utf-8",
            enqueue=False,
            backtrace=False,
            diagnose=False,
        )
        _handler_ids.append(events_hid)

        if async_write:
            queue_cap = max(1, int(async_queue_size))
            _wrap_handler_async(app_hid, name="app", maxsize=queue_cap, is_jsonl=False)
            _wrap_handler_async(
                pipeline_hid, name="pipeline", maxsize=queue_cap, is_jsonl=False
            )
            _wrap_handler_async(error_hid, name="error", maxsize=queue_cap, is_jsonl=False)
            _wrap_handler_async(events_hid, name="events", maxsize=queue_cap, is_jsonl=True)

        if not _atexit_registered:
            atexit.register(shutdown_logging)
            _atexit_registered = True

        if capture_stdlib:
            root = stdlib_logging.getLogger()
            _previous_root_level = root.level
            _stdlib_handler = _InterceptHandler()
            root.addHandler(_stdlib_handler)
            root.setLevel(stdlib_logging.DEBUG)
            _previous_warnings_capture = (
                getattr(stdlib_logging, "_warnings_showwarning", None) is not None
            )
            stdlib_logging.captureWarnings(True)

        if install_exception_hooks:
            _install_exception_hooks()

        log_event(
            "logging.initialized",
            "Application logging initialized",
            level="INFO",
            files=[str(path) for path in _state.files],
            capture_stdlib=capture_stdlib,
        )
        return _state


def shutdown_logging(timeout_s: float = 2.0) -> None:
    """Flush and remove handlers installed by :func:`setup_logging`."""
    global _state, _previous_root_level, _previous_warnings_capture
    global _previous_sys_excepthook, _previous_threading_excepthook

    with _lock:
        if _state is None:
            return
        try:
            log_event("logging.shutdown", "Application logging shutting down", level="INFO")
            flush_logging(timeout_s=timeout_s)
            logger.complete()
        finally:
            _remove_handlers()
            _remove_stdlib_handler()
            if _previous_root_level is not None:
                stdlib_logging.getLogger().setLevel(_previous_root_level)
            _previous_root_level = None
            if not _previous_warnings_capture:
                stdlib_logging.captureWarnings(False)
            _previous_warnings_capture = False
            if _previous_sys_excepthook is not None and sys.excepthook is not _previous_sys_excepthook:
                sys.excepthook = _previous_sys_excepthook
            if _previous_threading_excepthook is not None:
                import threading as _threading

                if _threading.excepthook is not _previous_threading_excepthook:
                    _threading.excepthook = _previous_threading_excepthook
            _previous_sys_excepthook = None
            _previous_threading_excepthook = None
            _context.set({})
            _state = None
            _uninstall_qt_message_handler()


def log_event(
    event: str,
    message: str | None = None,
    *,
    level: str | int = "INFO",
    channel: str = "app",
    exc: BaseException | None = None,
    **details: Any,
) -> None:
    """Write a bounded structured lifecycle event.

    ``details`` is nested in the JSON record and is safe to pass DTOs or
    exceptions to. Sensitive keys are redacted and large values are capped.
    """
    context = current_log_context()
    payload: dict[str, Any] = {
        "event": str(event),
        "log_channel": str(channel),
        "context": _safe_value(context),
        "details": _safe_value(details),
    }
    if exc is not None:
        payload["exception"] = _exception_summary(exc)
    bound = logger.bind(**payload)
    text = message or str(event)
    if exc is not None:
        bound.opt(exception=exc).log(level, text)
    else:
        bound.log(level, text)


def log_signal(
    component: str,
    signal_name: str,
    *args: Any,
    level: str | int = "DEBUG",
    **details: Any,
) -> None:
    """Record a Qt signal emission without persisting unbounded payloads."""
    log_event(
        "signal.emitted",
        f"{component}.{signal_name}",
        level=level,
        component=component,
        signal=signal_name,
        arguments=args,
        **details,
    )


@contextmanager
def logged_operation(
    name: str,
    *,
    channel: str = "app",
    operation_id: str | None = None,
    **details: Any,
) -> Iterator[str]:
    """Log start/completion/failure for a synchronous operation."""
    op_id = operation_id or new_operation_id("op")
    started = time.monotonic()
    with log_context(operation_id=op_id, operation=name):
        log_event(
            "operation.started",
            f"{name} started",
            channel=channel,
            operation=name,
            **details,
        )
        try:
            yield op_id
        except BaseException as exc:
            log_event(
                "operation.failed",
                f"{name} failed",
                level="ERROR",
                channel=channel,
                exc=exc,
                operation=name,
                duration_ms=round((time.monotonic() - started) * 1000, 2),
                **details,
            )
            raise
        else:
            log_event(
                "operation.completed",
                f"{name} completed",
                level="INFO",
                channel=channel,
                operation=name,
                duration_ms=round((time.monotonic() - started) * 1000, 2),
                **details,
            )


class _InterceptHandler(stdlib_logging.Handler):
    """Forward standard-library records into the configured loguru sinks."""

    def emit(self, record: stdlib_logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        channel = "pipeline" if record.name.startswith("headgaze_v01") else "app"
        bound = logger.bind(
            log_channel=channel,
            source_logger=record.name,
            stdlib_level=record.levelname,
        )
        try:
            bound.opt(exception=record.exc_info, depth=6).log(level, record.getMessage())
        except Exception:
            # Diagnostics must never break the operation that emitted them.
            pass


def _install_exception_hooks() -> None:
    global _previous_sys_excepthook, _previous_threading_excepthook
    import threading as _threading

    _previous_sys_excepthook = sys.excepthook
    _previous_threading_excepthook = _threading.excepthook

    def handle_exception(exc_type, exc_value, exc_traceback) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            _previous_sys_excepthook(exc_type, exc_value, exc_traceback)
            return
        try:
            log_event(
                "application.uncaught_exception",
                "Unhandled exception reached the application boundary",
                level="CRITICAL",
                exc=exc_value,
                exception_type=f"{exc_type.__module__}.{exc_type.__name__}",
            )
        finally:
            _previous_sys_excepthook(exc_type, exc_value, exc_traceback)

    def handle_thread_exception(args) -> None:
        try:
            log_event(
                "thread.uncaught_exception",
                "Unhandled exception reached a worker thread boundary",
                level="CRITICAL",
                exc=args.exc_value,
                thread=getattr(args.thread, "name", None),
                exception_type=f"{args.exc_type.__module__}.{args.exc_type.__name__}",
            )
        finally:
            _previous_threading_excepthook(args)

    sys.excepthook = handle_exception
    _threading.excepthook = handle_thread_exception


def install_qt_message_handler() -> bool:
    """Route Qt warnings/errors into the structured event stream."""
    global _qt_message_handler_installed
    if _qt_message_handler_installed:
        return True
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except Exception:
        return False

    def handle_qt_message(message_type, context, message) -> None:
        level = {
            QtMsgType.QtDebugMsg: "DEBUG",
            QtMsgType.QtInfoMsg: "INFO",
            QtMsgType.QtWarningMsg: "WARNING",
            QtMsgType.QtCriticalMsg: "ERROR",
            QtMsgType.QtFatalMsg: "CRITICAL",
        }.get(message_type, "WARNING")
        log_event(
            "qt.message",
            str(message),
            level=level,
            category=getattr(context, "category", None),
            source_file=getattr(context, "file", None),
            source_line=getattr(context, "line", None),
            source_function=getattr(context, "function", None),
        )

    qInstallMessageHandler(handle_qt_message)
    _qt_message_handler_installed = True
    log_event("qt.logging_installed", "Qt message handler installed", level="DEBUG")
    return True


def _uninstall_qt_message_handler() -> None:
    global _qt_message_handler_installed
    if not _qt_message_handler_installed:
        return
    try:
        from PySide6.QtCore import qInstallMessageHandler

        qInstallMessageHandler(None)
    except Exception:
        pass
    _qt_message_handler_installed = False


__all__ = [
    "LoggingPaths",
    "current_log_context",
    "default_log_dir",
    "flush_logging",
    "install_qt_message_handler",
    "log_context",
    "log_event",
    "log_signal",
    "logged_operation",
    "logger",
    "new_operation_id",
    "set_log_context",
    "setup_logging",
    "shutdown_logging",
]
