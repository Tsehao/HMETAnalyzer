"""Fixed-step custom device import flow (Bridge).

The program reads a sample recording folder and proposes every choice itself.
A small local chat model only picks among those choices, one short question
per step. Each model answer is constrained by a JSON schema whose enums come
from the real file and column names, and the program checks the answer again
before using it. The flow runs fully without a model; the wizard never waits
on one for more than the step timeout.

Results carry codes and parameters only. The ViewModel writes the sentences.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from headgaze_v01.api.custom_import import (
    SCHEMA_VERSION,
    ColumnStats,
    CustomImportError,
    CustomImportRule,
    FrameCountPolicy,
    SniffedTable,
    TrialIssue,
    TrialReport,
    delete_rule,
    display_dimensions,
    guess_time_unit,
    list_recording_files,
    list_rules,
    new_adapter_id,
    parse_rule,
    probe_media_file,
    register_custom_adapters,
    rename_rule,
    resolve_rule_files,
    save_rule,
    sniff_table,
    suggest_candidates,
    trial_convert,
    unregister_custom_adapters,
)

logger = logging.getLogger(__name__)

# ----------------------------------------------------------------- constants

MAX_SNIFF_FILES = 12
SNIFF_ROWS_CAP = 2000  # sniff_table default sample size; used to skip row-count checks
MAX_MODEL_CALLS = 7
MODEL_TIMEOUT_S = 60.0
MODEL_MAX_TOKENS = 200
PROMPT_CHAR_BUDGET = 8000  # about 2000 tokens at 4 characters per token
MAX_SCHEMA_COLUMNS = 60
MAX_PROMPT_COLUMNS = 12
MAX_PROMPT_STAT_COLUMNS = 30
TRIAL_MAX_ROWS = 1000
SAMPLE_VALUES = 3
_KIND_ORDER = {"table": 0, "jsonl": 1, "video": 2}

TARGETS = ("timestamp", "gaze", "validity", "left_pupil", "right_pupil")
UNITS = ("s", "ms", "us", "ns")
UNIT_MS = {"s": 1000.0, "ms": 1.0, "us": 0.001, "ns": 0.000001}
SPACES = ("px", "normalized_top_left", "normalized_bottom_left")
VALIDITY_KINDS = ("flag", "threshold", "point_present")
CONFIDENCE_LEVELS = ("high", "medium", "low")
PUPIL_UNIT = "mm"
RATE_MIN_HZ = 30.0
RATE_MAX_HZ = 2000.0
PUPIL_MIN_MM = 1.0
PUPIL_MAX_MM = 10.0
NORMALIZED_FRACTION = 0.9
THRESHOLD_MIN_VALUE = 0.6
FLAG_TRUE_TOKENS = frozenset({"1", "true", "valid", "yes", "ok"})

_GAZE_NAME_RE = re.compile(r"gaze|eye")
_FRAME_NAME_RE = re.compile(r"world|frame|scene|video")
_MM_NAME_RE = re.compile(r"(\[mm\]|\(mm\)|\bmm\b|_mm\b|mm$)")
_BOTTOM_LEFT_RE = re.compile(r"bottom[- ]left", re.IGNORECASE)
_MM_TEXT_RE = re.compile(r"\bmm\b", re.IGNORECASE)

# Model prompts. Each step asks one question; the answer must match the schema.
SYSTEM_PROMPT = (
    "You fill one blank of a fixed import step for an eye-tracker recording. "
    "Answer only with JSON matching the schema. Do not explain."
)

FILE_PROMPT_TEMPLATE = """Task: choose the files of one eye-tracker recording folder.
Vendor: {vendor}
{vendor_block}
Files (path | kind | size in bytes | column names):
{files}

Pick gaze_file (the table with gaze samples and a time column), scene_video (the scene camera video) and frame_file (the table with one timestamp per video frame, or null when there is none). Set confidence to high, medium or low.
Answer only with JSON matching the schema."""

FIELD_PROMPT_TEMPLATE = """Task: find the column(s) of an eye-tracker gaze table for one quantity.
Quantity: {meaning}

Columns of the file:
{columns}
{vendor_block}
Answer only with JSON matching the schema."""

# Fixed English meaning per target. Standard field names stay out of prompts on purpose:
# the model must answer with real column names, not with HMET field identifiers.
FIELD_MEANINGS = {
    "timestamp": (
        "The time of each gaze sample: a numeric column that only increases, one value per row. "
        "Also give its unit; a typical sample interval is 1 to 33 ms."
    ),
    "gaze": (
        "The gaze point on the scene video: two numeric columns, horizontal (x) and vertical (y). "
        "Also give the coordinate space: px when values are pixels (often hundreds), "
        "normalized_top_left or normalized_bottom_left when values lie between 0 and 1."
    ),
    "validity": (
        "Whether each gaze sample is valid. kind=flag when a column marks valid samples with certain "
        "values (give those values), threshold when a 0-1 confidence column must be high enough, "
        "point_present when no such column exists."
    ),
    "left_pupil": (
        "The left eye pupil diameter in millimetres, typically 2 to 8 mm. "
        "Null if the file has no left pupil column."
    ),
    "right_pupil": (
        "The right eye pupil diameter in millimetres, typically 2 to 8 mm. "
        "Null if the file has no right pupil column."
    ),
}


class FlowCancelled(Exception):
    """Raised between steps when the caller's cancel check returns True."""


# ------------------------------------------------------------------ results


@dataclass(frozen=True)
class FlowIssue:
    code: str
    field: str | None = None
    params: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclass(frozen=True)
class SniffSummary:
    path: str
    kind: str
    size_bytes: int
    columns: tuple[str, ...]
    rows_sampled: int
    timestamp_candidates: tuple[str, ...]
    gaze_candidates: tuple[str, ...]
    # First few non-empty sample values per column, for the mapping table.
    samples: dict[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)


@dataclass(frozen=True)
class FolderFile:
    path: str
    kind: str  # "table" | "jsonl" | "video" | other kinds from the Core listing
    size_bytes: int


@dataclass(frozen=True)
class VideoInfo:
    width: int | None
    height: int | None
    total_frames: int | None
    duration_s: float | None


@dataclass(frozen=True)
class FileSelection:
    gaze: str | None
    video: str | None
    frames: str | None
    origin: str  # "program" | "model" | "user"
    confidence: str  # "high" | "medium" | "low"


@dataclass(frozen=True)
class MappingRow:
    target: str
    sources: tuple[str, ...]
    params: dict[str, Any]
    confidence: str
    origin: str  # "program" | "model"
    note_code: str | None
    options: dict[str, Any]


@dataclass(frozen=True)
class FlowDraft:
    vendor_hint: str
    files: FileSelection
    reader: dict[str, Any] | None
    frame_reader: dict[str, Any] | None
    record_filter: dict[str, Any] | None
    frame_time: dict[str, Any] | None
    video: VideoInfo | None
    rows: tuple[MappingRow, ...]
    sniffed: tuple[SniffSummary, ...]
    model_used: bool
    model_calls: int
    elapsed_s: float
    notes: tuple[str, ...]


@dataclass(frozen=True)
class BuildResult:
    rule: CustomImportRule | None
    issues: tuple[FlowIssue, ...] = ()


@dataclass(frozen=True)
class TrialResult:
    report: TrialReport | None
    scene_width: int | None
    scene_height: int | None
    issues: tuple[FlowIssue | TrialIssue, ...] = ()

    @property
    def blocking(self) -> bool:
        if self.report is None:
            return True
        return self.report.has_blocking_issue or any(
            isinstance(issue, FlowIssue) for issue in self.issues
        )


@dataclass(frozen=True)
class _Pick:
    sources: tuple[str, ...]
    params: dict[str, Any]
    confidence: str
    note: str | None


@dataclass
class _Run:
    cancel: Callable[[], bool]
    progress: Callable[[str, int, int], None]
    model_ready: bool = False
    model_failed: bool = False
    calls: int = 0
    answers: int = 0
    notes: list[str] = dataclasses.field(default_factory=list)


def _never() -> bool:
    return False


def _ignore_progress(stage: str, done: int, total: int) -> None:
    return None


def _check(run: _Run) -> None:
    if run.cancel():
        raise FlowCancelled()


def _default_media_probe(path: Path) -> VideoInfo | None:
    info = probe_media_file(path, frame_count_policy=FrameCountPolicy.METADATA_ONLY)
    width, height = display_dimensions(info)
    return VideoInfo(
        width=width,
        height=height,
        total_frames=info.total_frames,
        duration_s=info.duration_s,
    )


# ----------------------------------------------------------- heuristics


def _column_map(table: SniffedTable) -> dict[str, ColumnStats]:
    return {column.name: column for column in table.columns}


def _span(column: ColumnStats) -> float | None:
    if column.min is None or column.max is None:
        return None
    return column.max - column.min


def _in_unit_range(column: ColumnStats) -> bool:
    return column.fraction_in_0_1 is not None and column.fraction_in_0_1 > NORMALIZED_FRACTION


def _is_numeric(column: ColumnStats) -> bool:
    return column.inferred_type in ("int", "float")


def _rate_ok(median_step: float | None, unit: str) -> bool:
    if median_step is None or median_step <= 0 or unit not in UNIT_MS:
        return False
    rate = 1000.0 / (median_step * UNIT_MS[unit])
    return RATE_MIN_HZ <= rate <= RATE_MAX_HZ


def _has_timestamp_and_gaze(table: SniffedTable) -> bool:
    hints = suggest_candidates(table)
    if not hints["timestamp"]:
        return False
    return bool(
        (hints["gaze_x"] and hints["gaze_y"])
        or (hints["normalized_x"] and hints["normalized_y"])
    )


def _schema_columns(table: SniffedTable, hints: Mapping[str, list[str]]) -> list[str]:
    """Column names for a schema enum: suggested names first, capped."""
    ordered: list[str] = []
    for name in _target_candidate_names_from(hints):
        if name not in ordered:
            ordered.append(name)
    for column in table.columns:
        if column.name not in ordered:
            ordered.append(column.name)
    return ordered[:MAX_SCHEMA_COLUMNS]


def _target_candidate_names_from(hints: Mapping[str, list[str]]) -> list[str]:
    names: list[str] = []
    for key in ("timestamp", "gaze_x", "gaze_y", "normalized_x", "normalized_y", "validity", "pupil"):
        names.extend(hints.get(key, []))
    return list(dict.fromkeys(names))


def _target_candidates(target: str, table: SniffedTable, hints: Mapping[str, list[str]]) -> list[str]:
    if target == "timestamp":
        names = list(hints["timestamp"])
    elif target == "gaze":
        names = list(
            dict.fromkeys(hints["gaze_x"] + hints["gaze_y"] + hints["normalized_x"] + hints["normalized_y"])
        )
    elif target == "validity":
        names = list(hints["validity"])
    else:
        names = list(hints["pupil"])
    if not names:
        names = [column.name for column in table.columns if _is_numeric(column)][:MAX_PROMPT_COLUMNS]
    return names


def _pick_gaze_file(sniffed: Mapping[str, SniffedTable]) -> str | None:
    best: str | None = None
    best_key: tuple[int, int, int] | None = None
    for path, table in sniffed.items():
        if not _has_timestamp_and_gaze(table):
            continue
        key = (
            1 if _GAZE_NAME_RE.search(path.lower()) else 0,
            table.sampled_rows,
            len(table.columns),
        )
        if best_key is None or key > best_key:
            best, best_key = path, key
    return best


def _pick_frames_file(
    sniffed: Mapping[str, SniffedTable],
    gaze: str | None,
    total_frames: int | None,
) -> str | None:
    best: str | None = None
    best_gap: float | None = None
    for path, table in sniffed.items():
        if path == gaze or not _FRAME_NAME_RE.search(path.lower()):
            continue
        if not suggest_candidates(table)["timestamp"]:
            continue
        gap = 0.0
        if total_frames and table.sampled_rows < SNIFF_ROWS_CAP:
            gap = abs(table.sampled_rows - total_frames) / total_frames
            if gap > 0.5:
                continue
        if best_gap is None or gap < best_gap:
            best, best_gap = path, gap
    return best


def _record_filter(table: SniffedTable | None) -> dict[str, Any] | None:
    if table is None or table.reader.format != "jsonl":
        return None
    for key, values in table.record_type_candidates.items():
        if key.lower().endswith("type") and "gaze" in values:
            return {"path": key, "equals": "gaze"}
    return None


def _pick_timestamp(cols: Mapping[str, ColumnStats], candidates: list[str]) -> _Pick:
    if not candidates:
        return _Pick((), {"unit": None}, "low", "no_timestamp_candidate")
    column = cols[candidates[0]]
    unit = guess_time_unit(column.median_step, _span(column))
    if unit is None:
        return _Pick((column.name,), {"unit": None}, "low", "timestamp_unit_unknown")
    if len(candidates) > 1:
        return _Pick((column.name,), {"unit": unit}, "low", "timestamp_ambiguous")
    return _Pick((column.name,), {"unit": unit}, "medium", None)


def _pick_gaze(cols: Mapping[str, ColumnStats], hints: Mapping[str, list[str]], bottom_left_hint: bool) -> _Pick:
    xs = hints["gaze_x"] or hints["normalized_x"]
    ys = hints["gaze_y"] or hints["normalized_y"]
    if not xs or not ys:
        return _Pick((), {"space": None}, "low", "no_gaze_pair")
    x, y = cols[xs[0]], cols[ys[0]]
    if _in_unit_range(x) and _in_unit_range(y):
        if "norm_pos" in x.name.lower() or bottom_left_hint:
            space = "normalized_bottom_left"
        else:
            space = "normalized_top_left"
    else:
        space = "px"
    if len(xs) > 1 or len(ys) > 1:
        return _Pick((x.name, y.name), {"space": space}, "low", "gaze_pair_ambiguous")
    return _Pick((x.name, y.name), {"space": space}, "medium", None)


def _pick_validity(cols: Mapping[str, ColumnStats], candidates: list[str]) -> _Pick:
    if not candidates:
        return _Pick((), {"kind": "point_present"}, "medium", None)
    column = cols[candidates[0]]
    if "confiden" in column.name.lower() and _is_numeric(column):
        return _Pick(
            (column.name,),
            {"kind": "threshold", "min_value": THRESHOLD_MIN_VALUE},
            "medium",
            None,
        )
    valid = [value for value in column.sample_values if value.strip().lower() in FLAG_TRUE_TOKENS]
    if valid:
        return _Pick((column.name,), {"kind": "flag", "valid_values": valid}, "medium", None)
    return _Pick((), {"kind": "point_present"}, "low", "validity_values_unmatched")


def _pick_pupil(
    cols: Mapping[str, ColumnStats],
    candidates: list[str],
    side: str,
    unit_hint: bool,
) -> _Pick:
    pool = [name for name in candidates if side in name.lower() and _is_numeric(cols[name])]
    if not pool:
        return _Pick((), {}, "low", "pupil_not_found")
    column = cols[pool[0]]
    if _MM_NAME_RE.search(column.name.lower()) or unit_hint:
        confidence = "medium" if len(pool) == 1 else "low"
        return _Pick((column.name,), {"unit": PUPIL_UNIT}, confidence, None)
    return _Pick((), {}, "low", "pupil_unit_unknown")


# Words that name no device; a note matched only by these is not about this vendor.
_GENERIC_VENDOR_WORDS = frozenset({"unknown", "glasses", "other", "device", "eye", "tracker", "camera"})


def _note_tokens(vendor: str) -> list[str]:
    """Vendor-name tokens (>= 3 letters, case-insensitive) that may select a device note."""
    return [
        token
        for token in re.findall(r"[a-z]+", vendor.lower())
        if len(token) >= 3 and token not in _GENERIC_VENDOR_WORDS
    ]


def _hit_matches_vendor(hit: Any, tokens: list[str]) -> bool:
    haystack = f"{hit.chunk.text} {hit.chunk.source_id}".lower()
    return any(token in haystack for token in tokens)


def _fmt(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.6g}"


def _stats_line(column: ColumnStats, table: SniffedTable) -> str:
    samples = list(column.sample_values[:5])
    if not samples:
        for record in table.sample_records:
            text = record.get(column.name, "").strip()
            if text and text not in samples:
                samples.append(text)
            if len(samples) >= 5:
                break
    fraction = "-" if column.fraction_in_0_1 is None else f"{column.fraction_in_0_1:.2f}"
    return " | ".join(
        [
            column.name,
            column.inferred_type,
            f"min={_fmt(column.min)}",
            f"max={_fmt(column.max)}",
            f"monotonic={'yes' if column.monotonic_non_decreasing else 'no'}",
            f"step={_fmt(column.median_step)}",
            f"frac01={fraction}",
            "samples=" + json.dumps(samples, ensure_ascii=False),
        ]
    )


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


# ------------------------------------------------------------ schemas


def _file_schema(gaze_paths: list[str], video_paths: list[str], frame_paths: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "gaze_file": {"type": "string", "enum": gaze_paths},
            "scene_video": {"type": "string", "enum": video_paths},
            "frame_file": {"type": ["string", "null"], "enum": [*frame_paths, None]},
            "confidence": {"type": "string", "enum": list(CONFIDENCE_LEVELS)},
        },
        "required": ["gaze_file", "scene_video", "frame_file", "confidence"],
        "additionalProperties": False,
    }


def _field_schema(target: str, names: list[str], value_pool: list[str]) -> dict[str, Any]:
    nullable_name = {"type": ["string", "null"], "enum": [*names, None]}
    column_name = {"type": "string", "enum": list(names)}
    confidence = {"type": "string", "enum": list(CONFIDENCE_LEVELS)}
    if target == "timestamp":
        props: dict[str, Any] = {
            "column": nullable_name,
            "unit": {"type": "string", "enum": list(UNITS)},
            "confidence": confidence,
        }
    elif target == "gaze":
        props = {
            "x_column": column_name,
            "y_column": column_name,
            "space": {"type": "string", "enum": list(SPACES)},
            "confidence": confidence,
        }
    elif target == "validity":
        values_items: dict[str, Any] = (
            {"type": "string", "enum": value_pool} if value_pool else {"type": "string", "maxLength": 40}
        )
        props = {
            "kind": {"type": "string", "enum": list(VALIDITY_KINDS)},
            "column": nullable_name,
            "valid_values": {"type": "array", "items": values_items, "maxItems": 16},
            "confidence": confidence,
        }
    else:
        props = {"column": nullable_name, "confidence": confidence}
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


def _value_pool(table: SniffedTable) -> list[str]:
    """Distinct sample values of every column whose values are known (flag candidates)."""
    pool: list[str] = []
    for column in table.columns:
        for value in column.sample_values:
            if value not in pool:
                pool.append(value)
    return pool


# ------------------------------------------------------------ answer checks


def _check_files_answer(
    answer: Mapping[str, Any],
    sniffed: Mapping[str, SniffedTable],
    video_paths: set[str],
) -> tuple[str | None, FileSelection | None]:
    gaze = _opt_str(answer.get("gaze_file"))
    video = _opt_str(answer.get("scene_video"))
    frame = _opt_str(answer.get("frame_file"))
    confidence = answer.get("confidence")
    if gaze is None or gaze not in sniffed or not _has_timestamp_and_gaze(sniffed[gaze]):
        return "gaze_not_usable", None
    if video is None or video not in video_paths:
        return "video_invalid", None
    if answer.get("frame_file") is not None and (frame is None or frame not in sniffed or frame == gaze):
        return "frame_invalid", None
    if confidence not in CONFIDENCE_LEVELS:
        return "confidence_invalid", None
    return None, FileSelection(gaze=gaze, video=video, frames=frame, origin="model", confidence=confidence)


def _flag_check(source: str | None, values: Any, cols: Mapping[str, ColumnStats]) -> _Pick | str:
    if source is None or source not in cols:
        return "source_missing"
    if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
        return "valid_values_missing"
    if not all(value in cols[source].sample_values for value in values):
        return "valid_values_not_in_column"
    return _Pick((source,), {"kind": "flag", "valid_values": list(values)}, "medium", None)


def _check_field_answer(
    target: str,
    answer: Mapping[str, Any],
    table: SniffedTable,
    cols: Mapping[str, ColumnStats],
    program: _Pick,
) -> _Pick | str:
    """Return the checked pick, or a rejection code."""
    if target == "timestamp":
        source = _opt_str(answer.get("column"))
        unit = answer.get("unit")
        if source is None:
            return "null_answer"
        column = cols.get(source)
        if column is None or not _is_numeric(column) or not column.monotonic_non_decreasing:
            return "timestamp_not_monotonic"
        if unit not in UNITS:
            return "unit_invalid"
        if not _rate_ok(column.median_step, unit):
            return "unit_rate_out_of_range"
        return _Pick((source,), {"unit": unit}, "medium", None)

    if target == "gaze":
        x = _opt_str(answer.get("x_column"))
        y = _opt_str(answer.get("y_column"))
        space = answer.get("space")
        if x is None or y is None:
            return "null_answer"
        if x == y or x not in cols or y not in cols:
            return "gaze_pair_invalid"
        if not (_is_numeric(cols[x]) and _is_numeric(cols[y])):
            return "gaze_not_numeric"
        if space not in SPACES:
            return "space_invalid"
        both_unit = _in_unit_range(cols[x]) and _in_unit_range(cols[y])
        if space != "px" and not both_unit:
            return "normalized_out_of_range"
        if space == "px" and both_unit:
            return "px_but_unit_range"
        return _Pick((x, y), {"space": space}, "medium", None)

    if target == "validity":
        kind = answer.get("kind")
        source = _opt_str(answer.get("column"))
        values = answer.get("valid_values")
        if kind not in VALIDITY_KINDS:
            return "kind_invalid"
        if kind == "point_present":
            # A flag column with valid values that pass the flag check wins over point_present.
            flag = _flag_check(source, values, cols)
            if isinstance(flag, _Pick):
                return flag
            if program.sources and program.params.get("kind") in ("flag", "threshold"):
                return "point_present_but_column_available"
            return _Pick((), {"kind": "point_present"}, "medium", None)
        if source is None or source not in cols:
            return "source_missing"
        column = cols[source]
        if kind == "threshold":
            if not _is_numeric(column):
                return "threshold_not_numeric"
            return _Pick((source,), {"kind": kind, "min_value": THRESHOLD_MIN_VALUE}, "medium", None)
        return _flag_check(source, values, cols)

    # Pupil diameters: unit mm only, values must sit in the plausible range.
    source = _opt_str(answer.get("column"))
    if source is None:
        if program.sources:
            return "null_answer"
        return _Pick((), {}, "low", None)
    column = cols.get(source)
    if column is None or not _is_numeric(column) or column.min is None or column.max is None:
        return "pupil_not_numeric"
    if column.min < PUPIL_MIN_MM or column.max > PUPIL_MAX_MM:
        return "pupil_range_invalid"
    return _Pick((source,), {"unit": PUPIL_UNIT}, "medium", None)


# ------------------------------------------------------------ the flow


class CustomImportFlow:
    """Runs the wizard steps for one vendor and builds, tests and saves rules."""

    def __init__(
        self,
        *,
        manager: Any = None,
        knowledge: Any = None,
        chat_model_provider: Callable[[], Optional[Path]],
        cap_provider: Callable[[], int],
        media_probe: Callable[[Path], VideoInfo | None] | None = None,
        rules_dir: Path,
        work_dir: Path,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._manager = manager
        self._knowledge = knowledge
        self._chat_model_provider = chat_model_provider
        self._cap_provider = cap_provider
        self._media_probe = media_probe or _default_media_probe
        self._rules_dir = Path(rules_dir)
        self._work_dir = Path(work_dir)
        self._clock = clock

    @property
    def rules_dir(self) -> Path:
        return self._rules_dir

    # --- analysis -----------------------------------------------------------

    def list_files(self, folder: Path) -> list[FolderFile]:
        """Files of one sample recording folder, grouped by kind, largest first. Reads names and sizes only."""
        try:
            listed = list_recording_files(Path(folder))
        except CustomImportError as exc:
            logger.info("Custom import: cannot list %s (%s)", Path(folder).name, exc.code)
            return []
        return [
            FolderFile(path=item.relative_path, kind=str(item.kind), size_bytes=int(item.size_bytes))
            for item in sorted(
                listed,
                key=lambda item: (_KIND_ORDER.get(str(item.kind), len(_KIND_ORDER)), -item.size_bytes, item.relative_path),
            )
        ]

    def reselect(
        self,
        draft: FlowDraft,
        folder: Path,
        *,
        gaze: str | None,
        video: str | None,
        frames: str | None,
    ) -> FlowDraft:
        """Use other files the user picked. Program rules only: the model is not asked again.

        Rows keep the draft's choices when the gaze file did not change.
        """
        root = Path(folder)
        run = _Run(cancel=_never, progress=_ignore_progress, model_failed=True)
        started = self._clock()

        def sniff(path: str | None) -> SniffedTable | None:
            if not path:
                return None
            try:
                return sniff_table(root, path)
            except CustomImportError as exc:
                logger.info("Custom import: cannot sniff %s (%s)", path, exc.code)
                run.notes.append("sniff_failed")
                return None

        gaze_table = sniff(gaze)
        frame_table = sniff(frames)
        video_info = draft.video
        if video != draft.files.video:
            video_info = self._probe_video(run, root / video) if video else None
        if gaze == draft.files.gaze and gaze_table is not None:
            rows = draft.rows
        else:
            rows = tuple(self._mapping_rows(run, gaze_table, draft.vendor_hint))
        sniffed = {item.path: item for item in draft.sniffed}
        for path, table in ((gaze, gaze_table), (frames, frame_table)):
            if path and table is not None and path not in sniffed:
                size = (root / path).stat().st_size if (root / path).is_file() else 0
                sniffed[path] = self._summary(path, "table", size, table)
        return dataclasses.replace(
            draft,
            files=FileSelection(gaze=gaze, video=video, frames=frames, origin="user", confidence="high"),
            reader=gaze_table.reader.model_dump(mode="json") if gaze_table else None,
            frame_reader=frame_table.reader.model_dump(mode="json") if frame_table else None,
            record_filter=_record_filter(gaze_table),
            frame_time=self._frame_time(frame_table),
            video=video_info,
            rows=tuple(rows),
            sniffed=tuple(sniffed.values()),
            elapsed_s=round(draft.elapsed_s + self._clock() - started, 3),
            notes=tuple(dict.fromkeys([*draft.notes, *run.notes])),
        )

    def analyze(
        self,
        folder: Path,
        *,
        vendor_hint: str,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[str, int, int], None] | None = None,
    ) -> FlowDraft:
        run = _Run(cancel=cancel or _never, progress=progress or _ignore_progress)
        started = self._clock()
        vendor = " ".join(str(vendor_hint or "").split()) or "Unknown device"
        root = Path(folder)

        _check(run)
        run.progress("list", 0, 0)
        listed = list_recording_files(root)
        videos = sorted(
            (item for item in listed if item.kind == "video"),
            key=lambda item: (-item.size_bytes, item.relative_path),
        )
        tables = sorted(
            (item for item in listed if item.kind in ("table", "jsonl")),
            key=lambda item: (-item.size_bytes, item.relative_path),
        )
        if len(tables) > MAX_SNIFF_FILES:
            run.notes.append("sniff_limited")
            tables = tables[:MAX_SNIFF_FILES]

        sniffed: dict[str, SniffedTable] = {}
        for index, item in enumerate(tables):
            _check(run)
            run.progress("sniff", index, len(tables))
            try:
                sniffed[item.relative_path] = sniff_table(root, item.relative_path)
            except CustomImportError as exc:
                logger.info("Custom import: cannot sniff %s (%s)", item.relative_path, exc.code)
                run.notes.append("sniff_failed")

        video_path = videos[0].relative_path if videos else None
        video_info = self._probe_video(run, root / video_path) if video_path else None
        total_frames = video_info.total_frames if video_info else None

        gaze = _pick_gaze_file(sniffed)
        frames = _pick_frames_file(sniffed, gaze, total_frames)
        if gaze is None:
            run.notes.append("no_gaze_file")
        if video_path is None:
            run.notes.append("no_scene_video")
        selection = FileSelection(
            gaze=gaze,
            video=video_path,
            frames=frames,
            origin="program",
            confidence="medium" if gaze and video_path else "low",
        )

        if sniffed and video_path and self._open_model(run):
            sizes = {item.relative_path: item.size_bytes for item in listed}
            selection = self._file_step(
                run, selection, sniffed, sizes, {item.relative_path for item in videos}, vendor
            )

        gaze_table = sniffed.get(selection.gaze) if selection.gaze else None
        frame_table = sniffed.get(selection.frames) if selection.frames else None
        frame_time = self._frame_time(frame_table)

        rows = self._mapping_rows(run, gaze_table, vendor)

        return FlowDraft(
            vendor_hint=vendor,
            files=selection,
            reader=gaze_table.reader.model_dump(mode="json") if gaze_table else None,
            frame_reader=frame_table.reader.model_dump(mode="json") if frame_table else None,
            record_filter=_record_filter(gaze_table),
            frame_time=frame_time,
            video=video_info,
            rows=tuple(rows),
            sniffed=tuple(
                self._summary(item.relative_path, item.kind, item.size_bytes, sniffed[item.relative_path])
                for item in tables
                if item.relative_path in sniffed
            ),
            model_used=run.answers > 0,
            model_calls=run.calls,
            elapsed_s=round(self._clock() - started, 3),
            notes=tuple(dict.fromkeys(run.notes)),
        )

    def _summary(self, path: str, kind: str, size: int, table: SniffedTable) -> SniffSummary:
        hints = suggest_candidates(table)
        return SniffSummary(
            path=path,
            kind=kind,
            size_bytes=size,
            columns=tuple(column.name for column in table.columns),
            rows_sampled=table.sampled_rows,
            timestamp_candidates=tuple(hints["timestamp"]),
            gaze_candidates=tuple(hints["gaze_x"] + hints["gaze_y"] + hints["normalized_x"] + hints["normalized_y"]),
            samples=_first_values(table),
        )

    def _frame_time(self, table: SniffedTable | None) -> dict[str, Any] | None:
        if table is None:
            return None
        candidates = suggest_candidates(table)["timestamp"]
        if not candidates:
            return None
        column = _column_map(table)[candidates[0]]
        return {"source": column.name, "unit": guess_time_unit(column.median_step, _span(column))}

    def _probe_video(self, run: _Run, path: Path) -> VideoInfo | None:
        try:
            return self._media_probe(path)
        except Exception as exc:  # noqa: BLE001 - a probe failure is a note, not a crash
            logger.warning("Custom import: media probe failed for %s: %s", path.name, exc)
            run.notes.append("media_probe_failed")
            return None

    def _open_model(self, run: _Run) -> bool:
        """Load the chat model once per analysis. False means heuristics only."""
        if run.model_ready:
            return True
        if run.model_failed:
            return False
        if self._manager is None:
            run.model_failed = True
            run.notes.append("model_unavailable")
            return False
        path = self._chat_model_provider()
        if path is None:
            run.model_failed = True
            run.notes.append("no_chat_model")
            return False
        run.progress("model_loading", 0, 0)
        try:
            info = self._manager.ensure_chat(Path(path), int(self._cap_provider()))
        except Exception as exc:  # noqa: BLE001 - any start problem means heuristics only
            logger.warning("Custom import: chat model not available, using heuristics: %s", exc)
            run.model_failed = True
            run.notes.append("model_unavailable")
            return False
        run.model_ready = True
        # "model:<file name>" with layers on the card and the total (output layer counted, as llama.cpp does).
        try:
            layers = int(getattr(info, "n_gpu_layers", 0) or 0)
            count = int(getattr(info, "layer_count", 0) or 0)
        except (TypeError, ValueError):
            layers, count = 0, 0
        total = count + 1 if count > 0 else 0
        run.progress(f"model:{Path(path).name}", layers, total)
        return True

    def _ask(self, run: _Run, schema: dict[str, Any], prompt: str) -> dict[str, Any] | None:
        """One constrained call. Any failure returns None so the caller keeps the program answer."""
        if run.calls >= MAX_MODEL_CALLS:
            run.notes.append("model_budget_exhausted")
            return None
        run.calls += 1
        touch = getattr(self._manager, "touch", None)
        if callable(touch):
            touch()
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
        logger.debug(
            "Custom import: prompt %d:\n%s\nschema: %s", run.calls, prompt, json.dumps(schema)[:2000]
        )
        try:
            reply = self._manager.chat(
                messages,
                json_schema=schema,
                max_tokens=MODEL_MAX_TOKENS,
                temperature=0,
                timeout_s=MODEL_TIMEOUT_S,
            )
        except Exception as exc:  # noqa: BLE001 - fall back to the program for this step
            logger.warning("Custom import: model call failed: %s", exc)
            run.notes.append("model_error")
            return None
        if reply.get("finish_reason") == "length":
            run.notes.append("model_truncated")
            return None
        try:
            answer = json.loads(str(reply.get("content", "")))
        except (TypeError, ValueError):
            run.notes.append("model_invalid_json")
            return None
        if not isinstance(answer, dict):
            run.notes.append("model_invalid_json")
            return None
        run.answers += 1
        return answer

    def _vendor_note_text(self, run: _Run, vendor: str, query: str, top_k: int, limit: int) -> str:
        """Device-note chunk texts that name this vendor. Empty for generic vendors."""
        tokens = _note_tokens(vendor)
        if not tokens:
            return ""
        hits = [
            hit
            for hit in self._search(run, query, ("device_note",), top_k)
            if _hit_matches_vendor(hit, tokens)
        ]
        return _clip("\n\n".join(hit.chunk.text.strip() for hit in hits), limit)

    def _search(self, run: _Run, query: str, kinds: tuple[str, ...], top_k: int) -> list[Any]:
        if self._knowledge is None:
            return []
        try:
            return list(self._knowledge.search(query, top_k=top_k, kinds=list(kinds)))
        except Exception as exc:  # noqa: BLE001 - knowledge is advisory
            logger.warning("Custom import: docs search failed: %s", exc)
            run.notes.append("knowledge_unavailable")
            return []

    def _file_step(
        self,
        run: _Run,
        selection: FileSelection,
        sniffed: Mapping[str, SniffedTable],
        sizes: Mapping[str, int],
        video_paths: set[str],
        vendor: str,
    ) -> FileSelection:
        _check(run)
        run.progress("files", 0, 1)
        notes_text = self._vendor_note_text(run, vendor, f"{vendor} gaze file format", 2, 1500)
        listing = "\n".join(
            f"{path} | {table.reader.format} | {sizes.get(path, 0)} | {', '.join(c.name for c in table.columns[:20])}"
            for path, table in sniffed.items()
        )
        listing += "".join(f"\n{path} | video | - | -" for path in sorted(video_paths))
        prompt = FILE_PROMPT_TEMPLATE.format(
            vendor=vendor,
            vendor_block=f"Vendor notes:\n{notes_text}\n" if notes_text else "",
            files=_clip(listing, 3000),
        )
        prompt = _clip(prompt, PROMPT_CHAR_BUDGET)
        schema = _file_schema(
            sorted(sniffed),
            sorted(video_paths),
            sorted(sniffed),
        )
        answer = self._ask(run, schema, prompt)
        if answer is None:
            return dataclasses.replace(selection, confidence="low")
        error, picked = _check_files_answer(answer, sniffed, video_paths)
        if error is not None or picked is None:
            run.notes.append(f"reject:files:{error}")
            return dataclasses.replace(selection, origin="program", confidence="low")
        agree = (picked.gaze, picked.video, picked.frames) == (selection.gaze, selection.video, selection.frames)
        confidence = "high" if agree else ("medium" if picked.confidence == "high" else picked.confidence)
        return dataclasses.replace(picked, confidence=confidence)

    # --- field mapping --------------------------------------------------------

    def _mapping_rows(self, run: _Run, table: SniffedTable | None, vendor: str) -> list[MappingRow]:
        if table is None:
            return [
                MappingRow(
                    target=target,
                    sources=(),
                    params={},
                    confidence="low",
                    origin="program",
                    note_code="no_gaze_file",
                    options={},
                )
                for target in TARGETS
            ]
        cols = _column_map(table)
        hints = suggest_candidates(table)
        device_text = self._vendor_note_text(run, vendor, f"{vendor} gaze timestamp pupil coordinates", 3, 4000)
        bottom_left_hint = bool(_BOTTOM_LEFT_RE.search(device_text))
        mm_hint = bool(_MM_TEXT_RE.search(device_text))

        programs = {
            "timestamp": _pick_timestamp(cols, hints["timestamp"]),
            "gaze": _pick_gaze(cols, hints, bottom_left_hint),
            "validity": _pick_validity(cols, hints["validity"]),
            "left_pupil": _pick_pupil(cols, hints["pupil"], "left", mm_hint),
            "right_pupil": _pick_pupil(cols, hints["pupil"], "right", mm_hint),
        }
        model_on = self._open_model(run)
        rows: list[MappingRow] = []
        for index, target in enumerate(TARGETS):
            _check(run)
            program = programs[target]
            options = _options(target, table, hints)
            final = program
            origin = "program"
            confidence = program.confidence
            note = program.note
            if model_on:
                run.progress(f"field:{target}", index, len(TARGETS))
                notes = self._vendor_note_text(run, vendor, f"{vendor} {target} column unit", 2, 800)
                schema, prompt = _field_request(target, table, cols, hints, notes)
                answer = self._ask(run, schema, prompt)
                if answer is not None:
                    checked = _check_field_answer(target, answer, table, cols, program)
                    logger.info(
                        "Custom import: model answer for %s: %s -> %s",
                        target,
                        json.dumps(answer, ensure_ascii=False)[:300],
                        checked if isinstance(checked, str) else "accepted",
                    )
                    if isinstance(checked, str):
                        run.notes.append(f"reject:{target}:{checked}")
                        confidence = "low"
                        note = "model_answer_rejected"
                    else:
                        final = checked
                        origin = "model"
                        agree = (checked.sources, checked.params) == (program.sources, program.params)
                        confidence = "high" if agree else "medium"
                        note = None
                        if target.endswith("pupil") and not checked.sources:
                            confidence = "low"
                            note = "pupil_unmapped"
            rows.append(
                MappingRow(
                    target=target,
                    sources=final.sources,
                    params=dict(final.params),
                    confidence=confidence,
                    origin=origin,
                    note_code=note,
                    options=options,
                )
            )
        return rows

    # --- build, trial, save ----------------------------------------------------

    def build_rule(
        self,
        draft: FlowDraft,
        *,
        edits: Mapping[str, Mapping[str, Any]] | None = None,
        display_name: str,
        vendor_name: str,
        model_name: str = "",
        adapter_id: str | None = None,
    ) -> BuildResult:
        """Apply user edits to the draft and validate through the Core rule model.

        ``edits`` has the row structure: ``{target: {"sources": [...], "params": {...}}}``.
        Keys that are present replace the draft value; ``params`` merges.
        ``adapter_id`` keeps the id of a saved device whose mapping is edited; saving then
        replaces that rule (its creation time is kept by the store).
        """
        issues: list[FlowIssue] = []
        merged: dict[str, tuple[tuple[str, ...], dict[str, Any]]] = {
            row.target: (row.sources, dict(row.params)) for row in draft.rows
        }
        for target, edit in (edits or {}).items():
            if target not in merged:
                issues.append(FlowIssue("unknown_target", field=target))
                continue
            sources, params = merged[target]
            if "sources" in edit:
                sources = tuple(str(item) for item in edit["sources"])
            if "params" in edit:
                params = {**params, **dict(edit["params"])}
            merged[target] = (sources, params)
        if draft.files.gaze is None:
            issues.append(FlowIssue("gaze_file_missing", field="gaze_file"))
        if draft.files.video is None:
            issues.append(FlowIssue("video_missing", field="scene_video"))
        if draft.reader is None:
            issues.append(FlowIssue("gaze_reader_missing", field="gaze_file"))
        if issues:
            return BuildResult(None, tuple(issues))

        mappings: dict[str, Any] = {}
        ts_sources, ts_params = merged["timestamp"]
        if len(ts_sources) != 1 or ts_params.get("unit") not in UNITS:
            issues.append(FlowIssue("mapping_incomplete", field="timestamp"))
        else:
            mappings["timestamp"] = {"source": ts_sources[0], "unit": ts_params["unit"]}

        gaze_sources, gaze_params = merged["gaze"]
        if len(gaze_sources) != 2 or gaze_params.get("space") not in SPACES:
            issues.append(FlowIssue("mapping_incomplete", field="gaze"))
        else:
            mappings["gaze"] = {"x": gaze_sources[0], "y": gaze_sources[1], "space": gaze_params["space"]}

        validity_sources, validity_params = merged["validity"]
        kind = validity_params.get("kind")
        if kind == "point_present":
            mappings["validity"] = {"kind": "point_present"}
        elif kind == "flag" and len(validity_sources) == 1 and validity_params.get("valid_values"):
            mappings["validity"] = {
                "kind": "flag",
                "source": validity_sources[0],
                "valid_values": list(validity_params["valid_values"]),
            }
        elif kind == "threshold" and len(validity_sources) == 1:
            mappings["validity"] = {
                "kind": "threshold",
                "source": validity_sources[0],
                "min_value": validity_params.get("min_value", THRESHOLD_MIN_VALUE),
            }
        else:
            issues.append(FlowIssue("mapping_incomplete", field="validity"))

        for target in ("left_pupil", "right_pupil"):
            sources, params = merged[target]
            if not sources:
                continue
            if len(sources) != 1 or params.get("unit") != PUPIL_UNIT:
                issues.append(FlowIssue("mapping_incomplete", field=target))
            else:
                mappings[target] = {"source": sources[0], "unit": PUPIL_UNIT}

        frame_times = self._frame_times_payload(draft, issues)
        if issues:
            return BuildResult(None, tuple(issues))

        reader = dict(draft.reader or {})
        if draft.record_filter is not None:
            reader["record_filter"] = dict(draft.record_filter)
        now = _utc_now()
        payload = {
            "schema_version": SCHEMA_VERSION,
            "adapter_id": adapter_id or new_adapter_id(),
            "display_name": display_name,
            "vendor_name": vendor_name,
            "model_name": model_name,
            "created_at": now,
            "updated_at": now,
            "generated_by": "assistant_and_user" if draft.model_used else "user",
            "gaze_file": {"pattern": draft.files.gaze, "reader": reader},
            "scene_video": {"pattern": draft.files.video},
            "frame_times": frame_times,
            "mappings": mappings,
            "optional_files": [],
            "ignored_fields": [],
        }
        try:
            rule = parse_rule(payload)
        except CustomImportError as exc:
            errors = exc.params.get("errors", [])
            if not errors:
                return BuildResult(None, (FlowIssue("rule_invalid"),))
            return BuildResult(
                None,
                tuple(FlowIssue("rule_invalid", field=str(err.get("loc") or "") or None) for err in errors),
            )
        return BuildResult(rule, ())

    def _frame_times_payload(self, draft: FlowDraft, issues: list[FlowIssue]) -> dict[str, Any]:
        if draft.files.frames is None:
            return {"kind": "video_container", "container_origin": "gaze_zero"}
        if draft.frame_reader is None or draft.frame_time is None:
            issues.append(FlowIssue("frame_time_missing", field="frame_times"))
            return {}
        unit = draft.frame_time.get("unit")
        if unit not in UNITS:
            issues.append(FlowIssue("frame_time_unit_unknown", field="frame_times"))
            return {}
        return {
            "kind": "file",
            "file": {"pattern": draft.files.frames, "reader": dict(draft.frame_reader)},
            "timestamp": {"source": draft.frame_time["source"], "unit": unit},
        }

    def trial(self, rule: CustomImportRule, folder: Path) -> TrialResult:
        """Dry-run the rule on the sample folder. The folder is never written."""
        try:
            video_path = resolve_rule_files(rule, Path(folder)).video
            info = self._media_probe(Path(video_path))
        except CustomImportError as exc:
            return TrialResult(None, None, None, (FlowIssue(exc.code, params=dict(exc.params)),))
        except Exception as exc:  # noqa: BLE001 - probe failure is a blocking issue
            logger.warning("Custom import: trial probe failed: %s", exc)
            return TrialResult(None, None, None, (FlowIssue("media_probe_failed"),))
        if info is None or not info.width or not info.height:
            return TrialResult(None, None, None, (FlowIssue("media_probe_failed"),))
        try:
            report = trial_convert(
                rule,
                Path(folder),
                scene_width=int(info.width),
                scene_height=int(info.height),
                max_rows=TRIAL_MAX_ROWS,
                work_dir=self._work_dir,
            )
        except CustomImportError as exc:
            return TrialResult(None, info.width, info.height, (FlowIssue(exc.code, params=dict(exc.params)),))
        except OSError:
            return TrialResult(None, info.width, info.height, (FlowIssue("trial_io_error"),))
        return TrialResult(report, info.width, info.height, ())

    def save(self, rule: CustomImportRule) -> str:
        """Write the rule to the rules folder and register its adapter. Returns the adapter id."""
        save_rule(self._rules_dir, rule)
        register_custom_adapters(self._rules_dir)
        logger.info("Custom import: saved rule %s", rule.adapter_id)
        return rule.adapter_id

    def register_saved(self) -> list[str]:
        """Register every saved rule. Call once at startup, before any import can run."""
        return register_custom_adapters(self._rules_dir)

    def unregister_saved(self) -> list[str]:
        """Take every custom device out of the import list (AI assist switched off).

        Rule files stay on disk; ``register_saved`` brings them back.
        """
        return unregister_custom_adapters()

    def list_devices(self) -> list[CustomImportRule]:
        return list_rules(self._rules_dir)

    def rename(self, adapter_id: str, name: str) -> CustomImportRule:
        rule = rename_rule(self._rules_dir, adapter_id, name)
        register_custom_adapters(self._rules_dir)
        return rule

    def delete(self, adapter_id: str) -> Path:
        target = delete_rule(self._rules_dir, adapter_id)
        register_custom_adapters(self._rules_dir)
        return target


def _first_values(table: SniffedTable) -> dict[str, tuple[str, ...]]:
    """First few non-empty values of every column, in file order (for the mapping table)."""
    out: dict[str, list[str]] = {column.name: [] for column in table.columns}
    for record in table.sample_records:
        for name, values in out.items():
            value = record.get(name)
            if len(values) < SAMPLE_VALUES and value not in (None, ""):
                values.append(str(value))
        if all(len(values) >= SAMPLE_VALUES for values in out.values()):
            break
    return {name: tuple(values) for name, values in out.items()}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _options(target: str, table: SniffedTable, hints: Mapping[str, list[str]]) -> dict[str, Any]:
    names = [column.name for column in table.columns]
    numeric = [column.name for column in table.columns if _is_numeric(column)]
    if target == "timestamp":
        return {"sources": names, "units": list(UNITS)}
    if target == "gaze":
        return {"sources": names, "spaces": list(SPACES)}
    if target == "validity":
        return {"sources": names, "kinds": list(VALIDITY_KINDS)}
    return {"sources": numeric, "units": [PUPIL_UNIT]}


def _ordered_columns(table: SniffedTable, candidates: list[str]) -> list[str]:
    names = [name for name in candidates if any(column.name == name for column in table.columns)]
    names += [column.name for column in table.columns if column.name not in names]
    return names


def _field_request(
    target: str,
    table: SniffedTable,
    cols: Mapping[str, ColumnStats],
    hints: Mapping[str, list[str]],
    notes: str,
) -> tuple[dict[str, Any], str]:
    """Schema and prompt for one field step. Standard field names never appear here."""
    names = _schema_columns(table, hints)
    ordered = _ordered_columns(table, _target_candidates(target, table, hints))
    lines = [_stats_line(cols[name], table) for name in ordered[:MAX_PROMPT_STAT_COLUMNS]]
    vendor_block = f"\nVendor notes:\n{notes}\n" if notes else ""
    prompt = FIELD_PROMPT_TEMPLATE.format(
        meaning=FIELD_MEANINGS[target],
        columns="\n".join(lines) or "(no columns)",
        vendor_block=vendor_block,
    )
    prompt = _clip(prompt, PROMPT_CHAR_BUDGET)
    value_pool = _value_pool(table) if target == "validity" else []
    schema = _field_schema(target, names, value_pool)
    return schema, prompt


__all__ = [
    "BuildResult",
    "CustomImportFlow",
    "FileSelection",
    "FlowCancelled",
    "FlowDraft",
    "FlowIssue",
    "FolderFile",
    "MappingRow",
    "SniffSummary",
    "TrialResult",
    "VideoInfo",
]
