"""Track one explicitly seeded initialization tree through GUI task callbacks.

Scopes never inspect the global worker registry. Only submissions made inside a
scope, or inside a callback of a scoped task, belong to that scope.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable

_current_scope: ContextVar[TaskSubmissionScope | None] = ContextVar(
    "hmet_task_submission_scope", default=None,
)


class TaskSubmissionScope:
    """GUI-thread completion barrier for a bounded tree of initialization work."""

    def __init__(self, on_ready: Callable[[], None], *, accept_task=None) -> None:
        self._on_ready = on_ready
        self._accept_task = accept_task
        self._pending: set[str] = set()
        self._cancelled = False
        self._finished = False
        self.errors: list[object] = []

    @property
    def pending(self) -> frozenset[str]:
        return frozenset(self._pending)

    def accepts(self, task_id: str) -> bool:
        return not self._cancelled and not self._finished and (
            self._accept_task is None or bool(self._accept_task(task_id))
        )

    def hold(self, key: str) -> None:
        if not self._cancelled and not self._finished:
            self._pending.add(key)

    def release(self, key: str, error: object = None) -> None:
        if self._cancelled or self._finished or key not in self._pending:
            return
        if error is not None:
            self.errors.append(error)
        self._pending.remove(key)
        if not self._pending:
            self._finished = True
            self._on_ready()

    def cancel(self) -> None:
        self._cancelled = True
        self._pending.clear()

    @contextmanager
    def activate(self):
        token = _current_scope.set(self if not self._cancelled else None)
        try:
            yield
        finally:
            _current_scope.reset(token)

    def run(self, callback, *args, **kwargs):
        with self.activate():
            return callback(*args, **kwargs)

    def terminal_callback(self, key: str, callback, *, failed: bool = False):
        def dispatched(*args):
            error = args[1] if failed and len(args) > 1 else None
            try:
                if callback is not None:
                    return self.run(callback, *args)
            except Exception as callback_error:
                error = callback_error
                raise
            finally:
                self.release(key, error)
        return dispatched


def current_submission_scope() -> TaskSubmissionScope | None:
    return _current_scope.get()