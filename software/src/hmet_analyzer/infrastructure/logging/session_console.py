"""In-memory terminal of the current application session.

``setup_logging`` attaches :func:`console_sink` to Loguru, so every record the
console would print (application and pipeline channels, the V01 engine via
the standard-library bridge, Qt messages and uncaught exceptions) is also kept
here, in order, for the Run Monitor's terminal pane. Only this launch is held:
the buffer starts empty and is never filled from older log files.

The buffer is bounded (``MAX_LINES``); the oldest lines go first and the count
of dropped lines is kept, so an export says when its start is missing. An
export writes plain UTF-8 text, one record per line with a local timestamp,
level and source, and any traceback indented under it, so it can be followed
in a text editor or ``tail``-style viewer.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import threading
import traceback
from typing import Any, Iterable

MAX_LINES = 20_000


@dataclass(frozen=True)
class ConsoleLine:
    seq: int
    time: str  # local HH:MM:SS.mmm
    date: str  # local YYYY-MM-DD
    level: str
    source: str
    message: str
    trace: str = ""  # formatted exception text, if any

    def display(self) -> str:
        text = f"{self.time}  {self.level:<7} {self.message}"
        if self.trace:
            text += "\n" + self.trace.rstrip("\n")
        return text

    def export(self) -> str:
        text = f"{self.date} {self.time} | {self.level:<8} | {self.source} | {self.message}"
        if self.trace:
            text += "\n" + "\n".join("    " + line for line in self.trace.rstrip("\n").splitlines())
        return text


class _SessionConsole:
    def __init__(self, max_lines: int = MAX_LINES) -> None:
        self._lines: deque[ConsoleLine] = deque(maxlen=max_lines)
        self._lock = threading.Lock()
        self._seq = 0
        self._dropped = 0
        self.started_at = datetime.now()

    def append(self, record: Any) -> None:
        moment = record["time"].astimezone()
        message = str(record["message"])
        event = (record.get("extra") or {}).get("event")
        if event and event not in message:
            message = f"{message}  [{event}]"
        trace = ""
        exception = record.get("exception")
        if exception is not None and getattr(exception, "value", None) is not None:
            trace = "".join(
                traceback.format_exception(exception.type, exception.value, exception.traceback)
            )
        with self._lock:
            self._seq += 1
            if len(self._lines) == self._lines.maxlen:
                self._dropped += 1
            self._lines.append(
                ConsoleLine(
                    seq=self._seq,
                    time=moment.strftime("%H:%M:%S.%f")[:-3],
                    date=moment.strftime("%Y-%m-%d"),
                    level=str(record["level"].name),
                    source=f"{record['name']}:{record['function']}:{record['line']}",
                    message=message,
                    trace=trace,
                )
            )

    def since(self, seq: int) -> tuple[int, list[ConsoleLine]]:
        with self._lock:
            lines = [line for line in self._lines if line.seq > seq] if seq < self._seq else []
            return self._seq, lines

    def snapshot(self) -> tuple[list[ConsoleLine], int]:
        with self._lock:
            return list(self._lines), self._dropped

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
            self._dropped = 0


_console = _SessionConsole()


def console_sink(message: Any) -> None:
    """Loguru sink: keep one record in the session terminal."""
    try:
        _console.append(message.record)
    except Exception:  # the terminal must never break logging itself
        pass


def console_lines_since(seq: int) -> tuple[int, list[ConsoleLine]]:
    """Lines newer than ``seq`` and the latest sequence number."""
    return _console.since(int(seq))


def console_line_count() -> int:
    return len(_console.snapshot()[0])


def clear_console() -> None:
    """Empty the on-screen terminal; the log files are not touched."""
    _console.clear()


def export_console(path: str | os.PathLike[str], *, header: Iterable[str] = ()) -> Path:
    """Write the session terminal to ``path`` as UTF-8 text and return the path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines, dropped = _console.snapshot()
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("# HMET Analyzer session terminal\n")
        handle.write(f"# Session started: {_console.started_at.strftime('%Y-%m-%d %H:%M:%S')}\n")
        handle.write(f"# Exported: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        for extra in header:
            handle.write(f"# {extra}\n")
        if dropped:
            handle.write(f"# {dropped} earliest line(s) were dropped (buffer holds {MAX_LINES}).\n")
        handle.write("\n")
        for line in lines:
            handle.write(line.export() + "\n")
    return target
