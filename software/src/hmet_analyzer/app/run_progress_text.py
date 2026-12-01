"""Readable task-row text for long runs: what, where, how far, how long.

Helpers used by the main window when it publishes AOI mapping progress to
the shared activity bar, which feeds the top-bar task centre and the Run
Monitor page.  Stage strings arrive in the active UI language (English or
Chinese), so the count patterns accept both; output goes through the Qt
catalogue (context ``RunProgressText``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication

# Stage text is produced by the AOI controllers in the active UI language:
#   "Fixations processed 12/300 · recording 1/2 · …"  /  "已处理注视点 12/300 · 录制 1/2 · …"
# (older builds wrote "已处理 fixation 12/300").
_PROCESSED_RE = re.compile(
    r"(?:已处理\s*(?:fixation|注视点)|fixations\s+processed)\s*(\d+)\s*/\s*(\d+)",
    re.IGNORECASE,
)
_RECORDING_RE = re.compile(r"(?:录制|recording)\s*(\d+)\s*/\s*(\d+)", re.IGNORECASE)


# Below this share done, a remaining-time estimate is mostly noise.
_MIN_FRACTION_FOR_ETA = 0.005
_MIN_ELAPSED_FOR_ETA_S = 20.0


@dataclass(frozen=True)
class RunProgress:
    fraction: float  # 0..1
    processed: int | None = None
    total: int | None = None
    recording_index: int | None = None
    recording_count: int | None = None


def parse_progress(percent: float, stage: str) -> RunProgress:
    """Use the exact fixation counts in the stage text when present."""
    text = str(stage or "")
    processed = total = rec_i = rec_n = None
    match = _PROCESSED_RE.search(text)
    if match:
        processed, total = int(match.group(1)), int(match.group(2))
    match = _RECORDING_RE.search(text)
    if match:
        rec_i, rec_n = int(match.group(1)), int(match.group(2))
    if processed is not None and total:
        fraction = processed / total
    else:
        fraction = float(percent or 0) / 100.0
    return RunProgress(max(0.0, min(1.0, fraction)), processed, total, rec_i, rec_n)


def format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def remaining_seconds(fraction: float, elapsed_s: float) -> float | None:
    if fraction < _MIN_FRACTION_FOR_ETA or elapsed_s < _MIN_ELAPSED_FOR_ETA_S or fraction >= 1.0:
        return None
    return elapsed_s * (1.0 - fraction) / fraction


class RemainingTimeEstimator:
    """Estimate time left from the first finished work, not from the click.

    Loading the models takes many seconds before any fixation is done. Counting
    it as work makes early estimates far too long.
    """

    def __init__(self) -> None:
        self._first: tuple[float, float] | None = None

    def reset(self) -> None:
        self._first = None

    def remaining(self, fraction: float, elapsed_s: float) -> float | None:
        if fraction <= 0.0:
            self._first = None
            return None
        if self._first is None or fraction < self._first[0]:
            self._first = (fraction, elapsed_s)
        first_fraction, first_elapsed = self._first
        done = fraction - first_fraction
        spent = elapsed_s - first_elapsed
        if done < _MIN_FRACTION_FOR_ETA or spent < _MIN_ELAPSED_FOR_ETA_S or fraction >= 1.0:
            return None
        return spent * (1.0 - fraction) / done


def progress_summary(
    progress: RunProgress,
    elapsed_s: float,
    estimator: RemainingTimeEstimator | None = None,
) -> str:
    """One line: counts, percent, elapsed, estimated remaining."""
    parts: list[str] = []
    if progress.recording_count and progress.recording_count > 1:
        parts.append(
            QCoreApplication.translate("RunProgressText", "Recording {index}/{count}").format(
                index=progress.recording_index, count=progress.recording_count
            )
        )
    if progress.processed is not None and progress.total:
        parts.append(
            QCoreApplication.translate("RunProgressText", "Fixations {processed}/{total}").format(
                processed=progress.processed, total=progress.total
            )
        )
    parts.append(f"{progress.fraction * 100:.1f}%")
    parts.append(
        QCoreApplication.translate("RunProgressText", "Elapsed {elapsed}").format(
            elapsed=format_duration(elapsed_s)
        )
    )
    eta = (
        estimator.remaining(progress.fraction, elapsed_s)
        if estimator is not None
        else remaining_seconds(progress.fraction, elapsed_s)
    )
    parts.append(
        QCoreApplication.translate("RunProgressText", "About {eta} left").format(eta=format_duration(eta))
        if eta is not None
        else QCoreApplication.translate("RunProgressText", "Time left: estimating…")
    )
    return " · ".join(parts)
