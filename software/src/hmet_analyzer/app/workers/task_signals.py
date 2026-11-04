"""Qt signals for the task worker lifecycle.

``TaskSignals`` is attached to every ``TaskWorker`` and emits exactly one
terminal signal (``succeeded``, ``failed``, or ``cancelled``) per run.
The ``progress`` signal may fire zero or more times before the terminal.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal



class TaskSignals(QObject):
    """Signals emitted by :class:`TaskWorker` during its lifecycle.

    Signal payloads
    ---------------
    started(task_id: str)
        Emitted once, immediately after the worker begins execution.
    progress(view: ProgressView)
        Emitted zero or more times while the task is running.
    succeeded(task_id: str, result: object)
        Emitted exactly once on successful completion.
    failed(task_id: str, error: UserError)
        Emitted exactly once if the callable raises.
    cancelled(task_id: str)
        Emitted exactly once if cancellation was requested before or
        during execution.
    """

    started = Signal(str)           # task_id
    progress = Signal(object)       # ProgressView
    succeeded = Signal(str, object) # task_id, result
    failed = Signal(str, object)    # task_id, UserError
    cancelled = Signal(str)         # task_id
