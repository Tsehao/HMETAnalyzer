"""GUI-side unified error model.

UserError is the single error type that controllers and widgets see.
Infrastructure adapters (e.g. ``error_mapper``) translate backend-specific
exceptions into UserError instances.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class UserError(Exception):
    """Immutable, GUI-friendly error representation.

    Attributes:
        code: Machine-readable error code (e.g. ``"PROJECT_NOT_FOUND"``).
        title: Short, user-facing title for dialog headers / toasts.
        message: Detailed, user-facing description of what went wrong.
        retryable: ``True`` if the operation can be retried without changes.
        technical_detail: Optional traceback or trace-id for bug reports.
        suggested_action: Optional operator-facing remediation hint carried
            through from backend errors (e.g. the V3 preflight gates).
    """

    code: str
    title: str
    message: str
    retryable: bool
    technical_detail: str | None = None
    suggested_action: str | None = None
    _initialized: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "_initialized", True)

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_initialized", False) and name in {"code", "title", "message", "retryable", "technical_detail", "suggested_action"}:
            raise AttributeError(f"Cannot modify immutable field '{name}' on UserError")
        super().__setattr__(name, value)

    def __str__(self) -> str:
        return self.message or self.title or self.code
