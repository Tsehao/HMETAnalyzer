"""Batch download queue: a pure state machine that runs one download at a time.

The queue knows nothing about SettingsController, Core or the file system.  The
owner supplies two callbacks: ``start(item)`` begins one download (returning
False when it cannot), and ``cancel()`` asks the running download to stop.  The
owner reports progress through :meth:`on_bytes` and the final outcome through
:meth:`on_result`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal

logger = logging.getLogger(__name__)

PYTORCH_KEY = "third_party:pytorch"
_UNKNOWN_SIZE_ASSUMED_BYTES = 1000 * 1024 * 1024
_FATAL_REASONS = frozenset({"disk_full", "permission_error"})


@dataclass
class DownloadQueueItem:
    key: str          # asset key, or "third_party:<id>"
    kind: str         # "model" | "library"
    name: str
    size_bytes: int   # 0 = unknown
    payload: Any      # passed back to start()
    state: str = "queued"   # queued|running|done|failed|skipped|stopped
    phase: str = ""         # downloading|verifying|extracting
    done_bytes: int = 0
    total_bytes: int = 0
    progress: float = 0.0   # 0..1, never moves backwards during one attempt
    reason: str = ""
    resumable: bool = False # stopped by a fatal error: retry_unfinished() may restart it


def _sort_key(index: int, item: DownloadQueueItem) -> tuple[int, int, int]:
    is_pytorch = 1 if item.key == PYTORCH_KEY else 0
    size = item.size_bytes if item.size_bytes > 0 else _UNKNOWN_SIZE_ASSUMED_BYTES
    return (is_pytorch, size, index)


class DownloadQueueController(QObject):
    changed = Signal()         # any visible change (also progress)
    states_changed = Signal()  # an item's state or the active flag changed

    def __init__(
        self,
        *,
        start: Callable[[DownloadQueueItem], bool],
        cancel: Callable[[], bool],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._start = start
        self._cancel = cancel
        self._items: list[DownloadQueueItem] = []
        self._running: DownloadQueueItem | None = None
        self._fatal_reason = ""
        self._skip_requested = False
        self._stop_requested = False
        self._shut_down = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._advance)

    # -- read-only state ---------------------------------------------------
    @property
    def active(self) -> bool:
        return any(item.state in ("queued", "running") for item in self._items)

    @property
    def stopping(self) -> bool:
        """True from "Stop all" until the running item has ended."""
        return self._stop_requested and self._running is not None

    @property
    def cancelling(self) -> bool:
        """True while the running item was asked to stop but has not ended."""
        return self._running is not None and (self._skip_requested or self._stop_requested)

    @property
    def fatal_reason(self) -> str:
        return self._fatal_reason

    def items(self) -> tuple[DownloadQueueItem, ...]:
        return tuple(self._items)

    # -- commands ----------------------------------------------------------
    def start_batch(self, items: Any) -> bool:
        """Replace the batch with *items* and start it.  False when busy or empty."""
        if self._shut_down or self.active:
            return False
        batch = list(items)
        if not batch:
            return False
        ordered = [item for _, item in sorted(
            enumerate(batch), key=lambda pair: _sort_key(pair[0], pair[1])
        )]
        for item in ordered:
            _reset_item(item)
        self._items = ordered
        self._running = None
        self._fatal_reason = ""
        self._skip_requested = False
        self._stop_requested = False
        self._announce_states()
        self._schedule()
        return True

    def skip_current(self) -> None:
        """Cancel the running item; it ends as skipped unless it still succeeds."""
        if self._running is None or self._stop_requested or self._shut_down:
            return
        if self._skip_requested:
            return
        self._skip_requested = True
        self._request_cancel()
        self.changed.emit()

    def stop_all(self) -> None:
        """Stop the batch: queued items stop now, the running one when it reports."""
        self._stop_requested = True
        for item in self._items:
            if item.state == "queued":
                item.state = "stopped"
                item.resumable = False
        if self._running is not None:
            self._request_cancel()
        self._announce_states()

    def retry(self, key: str) -> bool:
        """Requeue one failed item.  The user must start it again explicitly."""
        item = self._find(key)
        if item is None or item.state != "failed" or not self._may_requeue():
            return False
        self._requeue([item])
        return True

    def retry_unfinished(self) -> bool:
        """Requeue failed items and the items stopped by a fatal error."""
        if not self._may_requeue():
            return False
        targets = [
            item for item in self._items
            if item.state == "failed" or (item.state == "stopped" and item.resumable)
        ]
        if not targets:
            return False
        self._requeue(targets)
        return True

    def shutdown(self) -> None:
        """Stop everything; the queue never starts another item afterwards."""
        self.stop_all()
        self._shut_down = True
        self._timer.stop()

    # -- events from the owner --------------------------------------------
    def on_bytes(self, key: str, phase: str, done: int, total: int) -> None:
        item = self._running
        if item is None or item.key != key:
            return
        item.phase = str(phase or "")
        item.done_bytes = int(done or 0)
        item.total_bytes = int(total or 0)
        if item.phase == "downloading":
            if item.total_bytes > 0:
                fraction = item.done_bytes / item.total_bytes
            else:
                fraction = item.progress
        else:
            fraction = 1.0
        item.progress = max(item.progress, min(1.0, max(0.0, fraction)))
        self.changed.emit()

    def on_result(self, key: str, ok: bool, reason: str, message: str) -> None:
        item = self._running
        if item is None or item.key != key:
            return
        reason = str(reason or "")
        if ok:
            item.progress = 1.0
            self._finish(item, "done", "")
            return
        if reason == "cancelled" and not (self._skip_requested or self._stop_requested):
            # Cancelled by something other than the user's buttons: treat as skipped.
            self._finish(item, "skipped", "")
            return
        if self._stop_requested:
            self._finish(item, "stopped", reason)
            return
        if self._skip_requested:
            self._finish(item, "skipped", reason)
            return
        if reason in _FATAL_REASONS:
            # Stop the rest before announcing, so listeners never see a half-updated batch.
            for other in self._items:
                if other.state == "queued":
                    other.state = "stopped"
                    other.resumable = True
            self._fatal_reason = reason
            self._finish(item, "failed", reason)
            return
        self._finish(item, "failed", reason or "error")

    # -- internals ---------------------------------------------------------
    def _find(self, key: str) -> DownloadQueueItem | None:
        for item in self._items:
            if item.key == key:
                return item
        return None

    def _may_requeue(self) -> bool:
        if self._shut_down:
            return False
        # While a batch is stopping, nothing may be requeued until it has ended.
        return not (self._stop_requested and self._running is not None)

    def _requeue(self, targets: list[DownloadQueueItem]) -> None:
        if self._stop_requested:
            # Idle after a stop: the user is choosing to run again.
            self._stop_requested = False
        self._fatal_reason = ""
        for item in targets:
            _reset_item(item)
        self._announce_states()
        self._schedule()

    def _finish(self, item: DownloadQueueItem, state: str, reason: str) -> None:
        item.state = state
        item.reason = reason
        item.phase = ""
        if self._running is item:
            self._running = None
        self._skip_requested = False
        self._announce_states()
        self._schedule()

    def _request_cancel(self) -> None:
        try:
            self._cancel()
        except Exception:
            logger.exception("Download cancel callback raised")

    def _schedule(self) -> None:
        if not self._shut_down:
            self._timer.start()

    def _announce_states(self) -> None:
        self.states_changed.emit()
        self.changed.emit()

    def _advance(self) -> None:
        if self._shut_down or self._stop_requested or self._running is not None:
            return
        item = next((candidate for candidate in self._items if candidate.state == "queued"), None)
        if item is None:
            return
        item.state = "running"
        item.phase = ""
        item.done_bytes = 0
        item.total_bytes = 0
        item.progress = 0.0
        item.reason = ""
        self._running = item
        self._announce_states()
        try:
            started = bool(self._start(item))
        except Exception:
            logger.exception("Could not start download %s", item.key)
            started = False
        if not started and item.state == "running" and self._running is item:
            # The start was refused (or raised): mark it failed and move on.
            self._finish(item, "failed", "error")


def _reset_item(item: DownloadQueueItem) -> None:
    item.state = "queued"
    item.phase = ""
    item.done_bytes = 0
    item.total_bytes = 0
    item.progress = 0.0
    item.reason = ""
    item.resumable = False
