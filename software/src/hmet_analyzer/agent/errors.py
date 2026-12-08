"""Error codes for agent tools and the mapping from Core errors."""

from __future__ import annotations

from typing import Any

from headgaze_v01 import HeadGazeError

CODES = frozenset(
    {
        "unknown_tool",
        "invalid_argument",
        "not_found",
        "not_ready",
        "unavailable",
        "failed",
        "internal_error",
    }
)


class ToolError(Exception):
    """An error a tool raises on purpose; ``code`` is one of :data:`CODES`."""

    def __init__(self, code: str, message: str) -> None:
        if code not in CODES:
            raise ValueError(f"Unknown tool error code: {code}")
        super().__init__(message)
        self.code = code
        self.message = message


def core_error_code(code: Any) -> str:
    """Return the string value of a Core ErrorCode (enum or plain string)."""
    return str(getattr(code, "value", code))


def is_not_found(exc: HeadGazeError) -> bool:
    """True when a Core error reports a missing object (code ends with _NOT_FOUND)."""
    return core_error_code(exc.code).endswith("_NOT_FOUND")


def map_core_error(exc: HeadGazeError) -> ToolError:
    """Map a Core error to a tool error: *_NOT_FOUND -> not_found, others -> failed."""
    message = str(exc.message) if exc.message else str(exc)
    if is_not_found(exc):
        return ToolError("not_found", message)
    return ToolError("failed", message)
