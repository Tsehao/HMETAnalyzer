"""Opt-in GUI-thread stall recorder.

Set ``HMET_GUI_STALL=1`` to enable.  A Qt timer on the GUI thread updates a
heartbeat; a daemon thread samples the GUI thread's Python stack whenever the
heartbeat is older than the threshold (default 250 ms).  When the stall ends,
one human-readable report is appended to ``gui_stalls.log`` in the log
directory: duration, the most frequent stacks, and the project functions the
GUI thread was executing ("leaf" frames).

Optional tuning:
``HMET_GUI_STALL_THRESHOLD_MS`` (default 250), ``HMET_GUI_STALL_SAMPLE_MS``
(default 10).

Disabled by default; when disabled nothing is started.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

_PROJECT_MARKERS = ("hmet_analyzer", "headgaze_v01")
_MAX_STACK_DEPTH = 60


def _env_ms(name: str, default: float) -> float:
    try:
        return max(1.0, float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def _short(filename: str) -> str:
    normalized = filename.replace("\\", "/")
    marker = "/src/"
    index = normalized.rfind(marker)
    return normalized[index + len(marker):] if index >= 0 else normalized


def _is_project(filename: str) -> bool:
    normalized = filename.replace("\\", "/")
    return any(f"/{marker}/" in normalized for marker in _PROJECT_MARKERS)


class GuiStallMonitor:
    """Sample the GUI thread's stack while its event loop is not turning."""

    def __init__(
        self,
        log_path: Path,
        *,
        threshold_s: float = 0.25,
        sample_s: float = 0.01,
        heartbeat_ms: int = 40,
    ) -> None:
        self.log_path = Path(log_path)
        self.threshold_s = threshold_s
        self.sample_s = sample_s
        self.heartbeat_ms = heartbeat_ms
        self._beat = time.monotonic()
        self._main_ident: int | None = None
        self._timer: Any = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stall_count = 0

    def start(self, app: Any) -> None:
        from PySide6.QtCore import QTimer

        self._main_ident = threading.get_ident()
        self._beat = time.monotonic()
        self._timer = QTimer(app)
        self._timer.setInterval(self.heartbeat_ms)
        self._timer.timeout.connect(self._heartbeat)
        self._timer.start()
        self._thread = threading.Thread(
            target=self._run, name="hmet-gui-stall-monitor", daemon=True
        )
        self._thread.start()
        self._write(
            f"=== GUI stall monitor started {time.strftime('%Y-%m-%d %H:%M:%S')} "
            f"threshold={self.threshold_s * 1000:.0f}ms sample={self.sample_s * 1000:.0f}ms pid={os.getpid()}\n"
        )

    def stop(self) -> None:
        self._stop.set()
        if self._timer is not None:
            self._timer.stop()

    def _heartbeat(self) -> None:
        self._beat = time.monotonic()

    @staticmethod
    def _stack_of(frame) -> tuple[tuple[str, int, str], ...]:
        stack: list[tuple[str, int, str]] = []
        while frame is not None and len(stack) < _MAX_STACK_DEPTH:
            code = frame.f_code
            stack.append((code.co_filename, frame.f_lineno, code.co_name))
            frame = frame.f_back
        stack.reverse()
        return tuple(stack)

    def _sample_others(self) -> list[tuple[str, tuple[tuple[str, int, str], ...]]]:
        """Stacks of the other Python threads (who may be holding the GIL)."""
        names = {thread.ident: thread.name for thread in threading.enumerate()}
        me = threading.get_ident()
        result = []
        for ident, frame in sys._current_frames().items():  # noqa: SLF001
            if ident in (self._main_ident, me):
                continue
            stack = self._stack_of(frame)
            project = tuple(item for item in stack if _is_project(item[0]))
            if not project:
                continue  # idle pool workers / library-only threads
            result.append((names.get(ident, str(ident)), project))
        return result

    def _sample(self) -> tuple[tuple[str, int, str], ...] | None:
        frame = sys._current_frames().get(self._main_ident)  # noqa: SLF001
        if frame is None:
            return None
        stack: list[tuple[str, int, str]] = []
        while frame is not None and len(stack) < _MAX_STACK_DEPTH:
            code = frame.f_code
            stack.append((code.co_filename, frame.f_lineno, code.co_name))
            frame = frame.f_back
        stack.reverse()  # outermost first
        return tuple(stack)

    def _run(self) -> None:
        stacks: Counter[tuple[tuple[str, int, str], ...]] = Counter()
        leaves: Counter[tuple[str, int, str]] = Counter()
        functions: Counter[tuple[str, str]] = Counter()
        others: Counter[tuple[str, str, int, str]] = Counter()
        other_functions: Counter[tuple[str, str]] = Counter()
        stall_start: float | None = None
        samples = 0
        while not self._stop.wait(self.sample_s):
            now = time.monotonic()
            lag = now - self._beat
            if lag > self.threshold_s:
                if stall_start is None:
                    stall_start = self._beat
                    stacks.clear()
                    leaves.clear()
                    functions.clear()
                    others.clear()
                    other_functions.clear()
                    samples = 0
                stack = self._sample()
                if stack:
                    samples += 1
                    project = tuple(item for item in stack if _is_project(item[0]))
                    stacks[project[-12:] or stack[-6:]] += 1
                    leaf = project[-1] if project else stack[-1]
                    leaves[leaf] += 1
                    seen: set[tuple[str, str]] = set()
                    for filename, _line, name in project:
                        key = (filename, name)
                        if key not in seen:
                            seen.add(key)
                            functions[key] += 1
                for thread_name, project in self._sample_others():
                    leaf_file, leaf_line, leaf_name = project[-1]
                    others[(thread_name.split("-")[0], leaf_file, leaf_line, leaf_name)] += 1
                    seen_other: set[tuple[str, str]] = set()
                    for filename, _line, name in project:
                        if (filename, name) not in seen_other:
                            seen_other.add((filename, name))
                            other_functions[(filename, name)] += 1
            elif stall_start is not None:
                duration = now - stall_start
                self._report(duration, samples, stacks, leaves, functions, others, other_functions)
                stall_start = None

    def _report(self, duration, samples, stacks, leaves, functions, others=None, other_functions=None) -> None:
        self._stall_count += 1
        lines = [
            "",
            f"--- stall #{self._stall_count} at {time.strftime('%H:%M:%S')} "
            f"duration={duration * 1000:.0f}ms samples={samples}",
        ]
        if samples:
            lines.append("  inclusive project functions (share of samples):")
            for (filename, name), count in functions.most_common(25):
                lines.append(f"    {count * 100 / samples:5.1f}%  {name}  ({_short(filename)})")
            lines.append("  leaf project frames:")
            for (filename, line, name), count in leaves.most_common(12):
                lines.append(f"    {count * 100 / samples:5.1f}%  {_short(filename)}:{line}  {name}")
            lines.append("  top stacks (outermost -> innermost, project frames only):")
            for stack, count in stacks.most_common(4):
                lines.append(f"    [{count * 100 / samples:5.1f}%]")
                for filename, line, name in stack:
                    lines.append(f"        {_short(filename)}:{line}  {name}")
        if samples and other_functions:
            lines.append("  OTHER THREADS running project code during the stall (share of samples):")
            for (filename, name), count in other_functions.most_common(20):
                lines.append(f"    {count * 100 / samples:5.1f}%  {name}  ({_short(filename)})")
            lines.append("  other-thread leaf frames:")
            for (thread_name, filename, line, name), count in others.most_common(12):
                lines.append(f"    {count * 100 / samples:5.1f}%  [{thread_name}] {_short(filename)}:{line}  {name}")
        self._write("\n".join(lines) + "\n")

    def _write(self, text: str) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(text)
        except OSError:
            pass


def install_gui_stall_monitor(app: Any, log_dir: Path | str) -> GuiStallMonitor | None:
    """Start the monitor when ``HMET_GUI_STALL=1``; otherwise do nothing."""
    if os.environ.get("HMET_GUI_STALL") != "1":
        return None
    monitor = GuiStallMonitor(
        Path(log_dir) / "gui_stalls.log",
        threshold_s=_env_ms("HMET_GUI_STALL_THRESHOLD_MS", 250.0) / 1000.0,
        sample_s=_env_ms("HMET_GUI_STALL_SAMPLE_MS", 10.0) / 1000.0,
    )
    monitor.start(app)
    return monitor
