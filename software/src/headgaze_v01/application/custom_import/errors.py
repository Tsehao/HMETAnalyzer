"""Error type for the custom device import Core.

Every failure carries a stable snake_case ``code`` so the Bridge and the
wizard can decide how to present it. The message is an English developer
string; user-facing wording belongs to the UI layer.
"""

from __future__ import annotations

from typing import Any


class CustomImportError(Exception):
    """A custom import rule, file or conversion step failed."""

    def __init__(self, code: str, message: str, params: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.params: dict[str, Any] = dict(params or {})
