"""Write the canonical gaze and frame CSV files for a custom recording.

The output matches what the shared converter already reads: a gaze table
with ``timestamp`` (int ms), ``gaze_valid``, ``gaze_pos_x``, ``gaze_pos_y``,
``left_pupil_size``, ``right_pupil_size``, and a frame table
``timestamp,frame_index``. Both files are written to temporary names first
and only replace their targets once both are complete.
"""

from __future__ import annotations

import csv
import math
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.custom_import.readers import iter_records
from headgaze_v01.application.custom_import.rule import CustomImportRule, FilePattern
from headgaze_v01.application.custom_import.transforms import (
    gaze_to_px,
    is_valid,
    pupil_mm,
    to_ms,
)
from headgaze_v01.infrastructure.media_probe import probe_video_frame_pts_us

CANONICAL_GAZE_FILE = "hmet_custom_gaze.csv"
CANONICAL_FRAMES_FILE = "hmet_custom_video_timestamp.csv"

GAZE_HEADER = (
    "timestamp",
    "gaze_valid",
    "gaze_pos_x",
    "gaze_pos_y",
    "left_pupil_size",
    "right_pupil_size",
)
FRAME_HEADER = ("timestamp", "frame_index")

PtsProvider = Callable[[Path], "list[int] | None"]


@dataclass(frozen=True)
class ResolvedFiles:
    gaze: Path
    video: Path
    frames: Path | None  # None when frame times come from the video container


@dataclass(frozen=True)
class StagingResult:
    gaze_rows_written: int
    gaze_rows_skipped: int
    frame_rows_written: int
    gaze_first_ms: int | None
    gaze_last_ms: int | None
    frame_first_ms: int | None
    frame_last_ms: int | None
    gaze_csv: Path
    frame_csv: Path


def _resolve_pattern(folder: Path, file_pattern: FilePattern) -> Path:
    matches = sorted(
        path for path in folder.glob(file_pattern.pattern) if path.is_file()
    )
    relative = [path.relative_to(folder).as_posix() for path in matches]
    if not matches:
        raise CustomImportError(
            "file_missing",
            f"No file matches '{file_pattern.pattern}'.",
            {"pattern": file_pattern.pattern, "matches": []},
        )
    if len(matches) > 1:
        raise CustomImportError(
            "file_ambiguous",
            f"'{file_pattern.pattern}' matches {len(matches)} files.",
            {"pattern": file_pattern.pattern, "matches": relative[:10]},
        )
    return matches[0]


def resolve_rule_files(rule: CustomImportRule, folder: Path) -> ResolvedFiles:
    """Find the single gaze, video and frame file that the rule's patterns name."""
    root = Path(folder)
    gaze = _resolve_pattern(root, rule.gaze_file)
    video = _resolve_pattern(root, rule.scene_video)
    frames = None
    if rule.frame_times.kind == "file" and rule.frame_times.file is not None:
        frames = _resolve_pattern(root, rule.frame_times.file)
    return ResolvedFiles(gaze=gaze, video=video, frames=frames)


def _format_float(value: float | None, decimals: int) -> str:
    return "" if value is None else f"{value:.{decimals}f}"


class _AtomicCsv:
    """Write a CSV to a temporary sibling and replace the target on commit."""

    def __init__(self, target: Path, header: tuple[str, ...]) -> None:
        self.target = target
        self.temp = target.with_name(f".{target.stem}.{uuid.uuid4().hex[:8]}.tmp.csv")
        self._handle = self.temp.open("w", encoding="utf-8", newline="")
        self._writer = csv.writer(self._handle)
        self._writer.writerow(header)

    def write(self, row: list[object]) -> None:
        self._writer.writerow(row)

    def close(self) -> None:
        self._handle.close()

    def commit(self) -> None:
        self.close()
        os.replace(self.temp, self.target)

    def discard(self) -> None:
        try:
            self.close()
        finally:
            try:
                self.temp.unlink(missing_ok=True)
            except OSError:
                pass


def _gaze_pass(
    rule: CustomImportRule,
    gaze_path: Path,
    out: _AtomicCsv,
    *,
    scene_width: int,
    scene_height: int,
    max_gaze_rows: int | None,
) -> tuple[int, int, int | None, int | None]:
    reader = rule.gaze_file.reader
    if reader is None:  # guarded by the rule validator; kept for type narrowing
        raise CustomImportError("rule_invalid", "gaze_file needs a table reader")
    mapping = rule.mappings
    written = skipped = 0
    first_ms: int | None = None
    last_ms: int | None = None
    for raw_index, record in enumerate(
        iter_records(gaze_path, reader, max_records=max_gaze_rows), start=1
    ):
        ms_float = to_ms(record.get(mapping.timestamp.source, ""), mapping.timestamp.unit)
        if ms_float is None or not math.isfinite(ms_float):
            skipped += 1
            continue
        ms = math.floor(ms_float)
        if last_ms is not None and ms < last_ms:
            raise CustomImportError(
                "timestamps_not_sorted",
                f"Gaze timestamps decrease at source row {raw_index}.",
                {"row": raw_index},
            )
        x_px, y_px = gaze_to_px(
            record.get(mapping.gaze.x, ""),
            record.get(mapping.gaze.y, ""),
            mapping.gaze.space,
            scene_width,
            scene_height,
        )
        valid = is_valid(record, mapping.validity, x_px, y_px)
        left = (
            pupil_mm(record.get(mapping.left_pupil.source, ""))
            if mapping.left_pupil is not None
            else None
        )
        right = (
            pupil_mm(record.get(mapping.right_pupil.source, ""))
            if mapping.right_pupil is not None
            else None
        )
        out.write(
            [
                ms,
                1 if valid else 0,
                _format_float(x_px, 3),
                _format_float(y_px, 3),
                _format_float(left, 4),
                _format_float(right, 4),
            ]
        )
        written += 1
        if first_ms is None:
            first_ms = ms
        last_ms = ms
    return written, skipped, first_ms, last_ms


def _frame_pass_file(rule: CustomImportRule, frames_path: Path, out: _AtomicCsv) -> tuple[int, int | None, int | None]:
    frame_times = rule.frame_times
    if frame_times.file is None or frame_times.file.reader is None or frame_times.timestamp is None:
        raise CustomImportError("rule_invalid", "frame_times kind 'file' is incomplete")
    previous: int | None = None
    count = 0
    first: int | None = None
    for row_number, record in enumerate(
        iter_records(frames_path, frame_times.file.reader), start=1
    ):
        ms_float = to_ms(record.get(frame_times.timestamp.source, ""), frame_times.timestamp.unit)
        if ms_float is None or not math.isfinite(ms_float):
            raise CustomImportError(
                "frame_time_invalid",
                f"Frame row {row_number} has no usable timestamp.",
                {"row": row_number},
            )
        ms = math.floor(ms_float)
        if previous is not None and ms < previous:
            raise CustomImportError(
                "frame_times_not_sorted",
                f"Frame timestamps decrease at row {row_number}.",
                {"row": row_number},
            )
        out.write([ms, count])
        previous = ms
        if first is None:
            first = ms
        count += 1
    return count, first, previous


def _frame_pass_video(
    rule: CustomImportRule,
    video_path: Path,
    gaze_first_ms: int | None,
    out: _AtomicCsv,
    pts_us_provider: PtsProvider,
) -> tuple[int, int | None, int | None]:
    pts_us = pts_us_provider(video_path)
    if not pts_us:
        raise CustomImportError(
            "frame_times_unreadable",
            f"Cannot read frame times from '{video_path.name}'.",
            {"path": video_path.name},
        )
    origin = 0
    if rule.frame_times.container_origin == "first_gaze_sample":
        if gaze_first_ms is None:
            raise CustomImportError(
                "no_gaze_samples",
                "container_origin 'first_gaze_sample' needs at least one gaze row.",
            )
        origin = gaze_first_ms
    first: int | None = None
    last: int | None = None
    for index, pts in enumerate(pts_us):
        # Round to the nearest ms, as device frame files do (66.67 ms -> 67).
        ms = origin + (int(pts) + 500) // 1000
        out.write([ms, index])
        if first is None:
            first = ms
        last = ms
    return len(pts_us), first, last


def stage_canonical_files(
    rule: CustomImportRule,
    folder: Path,
    *,
    scene_width: int,
    scene_height: int,
    out_dir: Path | None = None,
    max_gaze_rows: int | None = None,
    pts_us_provider: PtsProvider = probe_video_frame_pts_us,
) -> StagingResult:
    """Write the canonical gaze and frame CSVs for one recording folder."""
    resolved = resolve_rule_files(rule, Path(folder))
    target_dir = Path(out_dir) if out_dir is not None else Path(folder)
    target_dir.mkdir(parents=True, exist_ok=True)
    gaze_target = target_dir / CANONICAL_GAZE_FILE
    frame_target = target_dir / CANONICAL_FRAMES_FILE

    gaze_out = _AtomicCsv(gaze_target, GAZE_HEADER)
    frame_out: _AtomicCsv | None = None
    try:
        written, skipped, gaze_first, gaze_last = _gaze_pass(
            rule,
            resolved.gaze,
            gaze_out,
            scene_width=scene_width,
            scene_height=scene_height,
            max_gaze_rows=max_gaze_rows,
        )
        frame_out = _AtomicCsv(frame_target, FRAME_HEADER)
        if resolved.frames is not None:
            frame_count, frame_first, frame_last = _frame_pass_file(rule, resolved.frames, frame_out)
        else:
            frame_count, frame_first, frame_last = _frame_pass_video(
                rule, resolved.video, gaze_first, frame_out, pts_us_provider
            )
        gaze_out.commit()
        frame_out.commit()
    except BaseException:
        gaze_out.discard()
        if frame_out is not None:
            frame_out.discard()
        raise

    return StagingResult(
        gaze_rows_written=written,
        gaze_rows_skipped=skipped,
        frame_rows_written=frame_count,
        gaze_first_ms=gaze_first,
        gaze_last_ms=gaze_last,
        frame_first_ms=frame_first,
        frame_last_ms=frame_last,
        gaze_csv=gaze_target,
        frame_csv=frame_target,
    )
