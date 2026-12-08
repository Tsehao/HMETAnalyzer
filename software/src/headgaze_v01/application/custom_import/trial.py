"""Dry run of a rule on a sample recording, for the wizard's check page.

The trial stages the first ``max_rows`` gaze rows into a temporary folder,
then reads the canonical files back and measures them. The recording folder
is never written. Issues carry lowercase codes and params only; the UI turns
them into sentences.
"""

from __future__ import annotations

import csv
import statistics
import tempfile
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from headgaze_v01.application.custom_import.rule import CustomImportRule
from headgaze_v01.application.custom_import.staging import (
    CANONICAL_FRAMES_FILE,
    CANONICAL_GAZE_FILE,
    PtsProvider,
    stage_canonical_files,
)
from headgaze_v01.infrastructure.media_probe import probe_video_frame_pts_us

MIN_SAMPLE_RATE_HZ = 30.0
MAX_SAMPLE_RATE_HZ = 2000.0
MIN_OVERLAP_RATIO = 0.5
MIN_IN_BOUNDS_RATIO = 0.2
WARN_VALID_RATIO = 0.5
WARN_IN_BOUNDS_RATIO = 0.8
WARN_PUPIL_MISSING_RATIO = 0.5
SAMPLE_POINT_COUNT = 6

# (gaze_ms, frame_index or None, x_px, y_px)
SamplePoint = tuple[int, int | None, float | None, float | None]


@dataclass(frozen=True)
class TrialIssue:
    code: str
    severity: Literal["blocking", "warning"]
    params: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class TrialReport:
    rows_read: int
    rows_valid: int
    valid_ratio: float | None
    time_span_s: float | None
    sample_rate_hz: float | None
    in_bounds_ratio: float | None
    missing_ratio: dict[str, float]
    frame_count: int
    frames_span_s: float | None
    overlap_ratio: float | None
    sample_points: list[SamplePoint]
    issues: list[TrialIssue]

    @property
    def has_blocking_issue(self) -> bool:
        return any(issue.severity == "blocking" for issue in self.issues)


def _read_gaze_canonical(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _read_frame_ms(path: Path) -> list[int]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [int(row["timestamp"]) for row in csv.DictReader(handle)]


def _float_or_none(raw: str) -> float | None:
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _sample_points(
    valid_rows: list[tuple[int, float | None, float | None]],
    frame_ms: list[int],
) -> list[SamplePoint]:
    if not valid_rows:
        return []
    count = len(valid_rows)
    if count <= SAMPLE_POINT_COUNT:
        indices = list(range(count))
    else:
        indices = sorted({round(i * (count - 1) / (SAMPLE_POINT_COUNT - 1)) for i in range(SAMPLE_POINT_COUNT)})
    points: list[SamplePoint] = []
    for index in indices:
        ms, x_px, y_px = valid_rows[index]
        frame_index: int | None = None
        if frame_ms:
            position = bisect_right(frame_ms, ms) - 1
            frame_index = position if position >= 0 else None
        points.append((ms, frame_index, x_px, y_px))
    return points


def trial_convert(
    rule: CustomImportRule,
    folder: Path,
    *,
    scene_width: int,
    scene_height: int,
    max_rows: int = 1000,
    work_dir: Path | None = None,
    pts_us_provider: PtsProvider = probe_video_frame_pts_us,
) -> TrialReport:
    """Stage up to ``max_rows`` gaze rows and measure the result."""
    if work_dir is not None:
        Path(work_dir).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="hmet_custom_trial_",
        dir=str(work_dir) if work_dir is not None else None,
    ) as scratch:
        staged = stage_canonical_files(
            rule,
            Path(folder),
            scene_width=scene_width,
            scene_height=scene_height,
            out_dir=Path(scratch),
            max_gaze_rows=max_rows,
            pts_us_provider=pts_us_provider,
        )
        gaze_rows = _read_gaze_canonical(Path(scratch) / CANONICAL_GAZE_FILE)
        frame_ms = _read_frame_ms(Path(scratch) / CANONICAL_FRAMES_FILE)

    issues: list[TrialIssue] = []
    written = len(gaze_rows)
    rows_read = staged.gaze_rows_written + staged.gaze_rows_skipped
    if written == 0:
        issues.append(TrialIssue("no_rows", "blocking"))

    valid_rows: list[tuple[int, float | None, float | None]] = []
    ms_values: list[int] = []
    missing_x_or_y = 0
    left_missing = 0
    right_missing = 0
    in_bounds = 0
    for row in gaze_rows:
        ms = int(row["timestamp"])
        ms_values.append(ms)
        x_px = _float_or_none(row["gaze_pos_x"])
        y_px = _float_or_none(row["gaze_pos_y"])
        if x_px is None or y_px is None:
            missing_x_or_y += 1
        if not row["left_pupil_size"]:
            left_missing += 1
        if not row["right_pupil_size"]:
            right_missing += 1
        if row["gaze_valid"] == "1":
            valid_rows.append((ms, x_px, y_px))
            if (
                x_px is not None
                and y_px is not None
                and 0.0 <= x_px <= scene_width
                and 0.0 <= y_px <= scene_height
            ):
                in_bounds += 1

    rows_valid = len(valid_rows)
    valid_ratio = rows_valid / written if written else None
    if written and rows_valid == 0:
        issues.append(TrialIssue("no_valid_samples", "blocking"))
    elif valid_ratio is not None and valid_ratio < WARN_VALID_RATIO:
        issues.append(TrialIssue("low_valid_ratio", "warning", {"ratio": round(valid_ratio, 4)}))

    in_bounds_ratio = in_bounds / rows_valid if rows_valid else None
    if in_bounds_ratio is not None:
        if in_bounds_ratio < MIN_IN_BOUNDS_RATIO:
            issues.append(
                TrialIssue("gaze_out_of_bounds", "blocking", {"ratio": round(in_bounds_ratio, 4)})
            )
        elif in_bounds_ratio < WARN_IN_BOUNDS_RATIO:
            issues.append(
                TrialIssue("gaze_partly_out_of_bounds", "warning", {"ratio": round(in_bounds_ratio, 4)})
            )

    time_span_s = None
    sample_rate_hz = None
    if ms_values:
        time_span_s = (ms_values[-1] - ms_values[0]) / 1000.0
    if len(ms_values) >= 2:
        steps = [b - a for a, b in zip(ms_values, ms_values[1:]) if b > a]
        if steps:
            sample_rate_hz = 1000.0 / statistics.median(steps)
        if sample_rate_hz is None or not (MIN_SAMPLE_RATE_HZ <= sample_rate_hz <= MAX_SAMPLE_RATE_HZ):
            issues.append(
                TrialIssue(
                    "sample_rate_out_of_range",
                    "blocking",
                    {"rate_hz": None if sample_rate_hz is None else round(sample_rate_hz, 3)},
                )
            )
    elif written == 1:
        issues.append(TrialIssue("too_few_samples", "blocking"))

    missing_ratio: dict[str, float] = {}
    if written:
        missing_ratio["timestamp"] = round(staged.gaze_rows_skipped / (rows_read or 1), 4)
        missing_ratio["gaze"] = round(missing_x_or_y / written, 4)
        if rule.mappings.left_pupil is not None:
            missing_ratio["left_pupil"] = round(left_missing / written, 4)
            if missing_ratio["left_pupil"] > WARN_PUPIL_MISSING_RATIO:
                issues.append(
                    TrialIssue("pupil_mostly_missing", "warning", {"field": "left_pupil"})
                )
        if rule.mappings.right_pupil is not None:
            missing_ratio["right_pupil"] = round(right_missing / written, 4)
            if missing_ratio["right_pupil"] > WARN_PUPIL_MISSING_RATIO:
                issues.append(
                    TrialIssue("pupil_mostly_missing", "warning", {"field": "right_pupil"})
                )

    frame_count = len(frame_ms)
    frames_span_s = None
    overlap_ratio = None
    if frame_count == 0:
        issues.append(TrialIssue("no_frames", "blocking"))
    else:
        frames_span_s = (frame_ms[-1] - frame_ms[0]) / 1000.0
        if ms_values:
            inside = sum(1 for ms in ms_values if frame_ms[0] <= ms <= frame_ms[-1])
            overlap_ratio = inside / len(ms_values)
            if overlap_ratio < MIN_OVERLAP_RATIO:
                issues.append(
                    TrialIssue("frame_overlap_low", "blocking", {"overlap_ratio": round(overlap_ratio, 4)})
                )

    return TrialReport(
        rows_read=rows_read,
        rows_valid=rows_valid,
        valid_ratio=None if valid_ratio is None else round(valid_ratio, 4),
        time_span_s=time_span_s,
        sample_rate_hz=None if sample_rate_hz is None else round(sample_rate_hz, 3),
        in_bounds_ratio=None if in_bounds_ratio is None else round(in_bounds_ratio, 4),
        missing_ratio=missing_ratio,
        frame_count=frame_count,
        frames_span_s=frames_span_s,
        overlap_ratio=None if overlap_ratio is None else round(overlap_ratio, 4),
        sample_points=_sample_points(valid_rows, frame_ms),
        issues=issues,
    )


__all__ = ["TrialIssue", "TrialReport", "trial_convert"]
