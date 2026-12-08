"""Inspect a sample recording folder for the import wizard. Nothing is written.

The functions here propose a ``TableReader`` for a file, summarise its
columns and suggest which column plays which role. Every heuristic is plain
and deterministic; a model may refine the proposal later, but the program
side must work without one.
"""

from __future__ import annotations

import csv
import gzip
import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.custom_import.readers import iter_records, read_csv_header
from headgaze_v01.application.custom_import.rule import TableReader
from headgaze_v01.application.custom_import.transforms import parse_finite_float

VIDEO_EXTENSIONS = (".mp4", ".mov", ".avi", ".mkv")
TABLE_EXTENSIONS = (".csv", ".tsv", ".txt")
ALLOWED_DELIMITERS = (",", "\t", ";", "|")
ENCODINGS = ("utf-8-sig", "gbk", "latin-1")

_PROBE_BYTES = 64 * 1024
_SAMPLE_BYTES = 1024 * 1024
_NAME_MAX_DEPTH = 4
_MISSING_TOKENS = frozenset({"", "nan", "null", "none"})
_INT_RE = re.compile(r"^[+-]?\d+$")
_COMMA_NUMBER_RE = re.compile(r"^-?\d+,\d+$")
_DOT_NUMBER_RE = re.compile(r"^-?\d+\.\d+$")
# A decimal-comma token surrounded by whitespace or delimiter-free boundaries.
_DECIMAL_COMMA_TOKEN_RE = re.compile(r"(?<![\w.,])-?\d+,\d+(?![\w.,])")
_TIME_UNIT_MS = {"s": 1000.0, "ms": 1.0, "us": 0.001, "ns": 0.000001}

FileKind = Literal["table", "jsonl", "json", "video", "other"]


@dataclass(frozen=True)
class SniffedFile:
    relative_path: str
    size_bytes: int
    kind: FileKind


@dataclass(frozen=True)
class ColumnStats:
    name: str
    inferred_type: str  # "int" | "float" | "bool" | "text" | "empty"
    non_empty_ratio: float
    min: float | None
    max: float | None
    monotonic_non_decreasing: bool
    distinct_count: int  # capped at 50
    sample_values: list[str] = field(default_factory=list)
    median_step: float | None = None
    fraction_in_0_1: float | None = None


@dataclass(frozen=True)
class SniffedTable:
    relative_path: str
    reader: TableReader
    columns: list[ColumnStats]
    sample_records: list[dict[str, str]]
    sampled_rows: int
    # jsonl only: flattened keys with 1..8 distinct text values, to help pick a record_filter.
    record_type_candidates: dict[str, list[str]]


# ---------------------------------------------------------------- file listing


def _read_bytes(path: Path, compressed: bool, limit: int) -> bytes:
    if compressed:
        with gzip.open(path, "rb") as handle:
            return handle.read(limit)
    with path.open("rb") as handle:
        return handle.read(limit)


def _decode_lenient(data: bytes) -> str:
    return data.decode("utf-8-sig", errors="replace")


def _is_json_object(line: str) -> bool:
    if not line.startswith("{"):
        return False
    try:
        return isinstance(json.loads(line), dict)
    except json.JSONDecodeError:
        return False


def _looks_delimited(lines: list[str]) -> bool:
    hits = sum(1 for line in lines[:5] if any(d in line for d in ALLOWED_DELIMITERS))
    return hits >= min(2, len(lines))


def _classify(path: Path) -> FileKind:
    name = path.name.lower()
    suffix = Path(name).suffix
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in TABLE_EXTENSIONS:
        return "table"
    if suffix not in (".jsonl", ".json", ".gz"):
        return "other"
    compressed = name.endswith(".gz")
    inner_suffix = Path(name[:-3]).suffix if compressed else suffix
    try:
        head = _read_bytes(path, compressed, _PROBE_BYTES)
    except (OSError, EOFError):
        return "other"
    lines = [line for line in _decode_lenient(head).splitlines() if line.strip()]
    if not lines:
        return "other"
    first = lines[0].strip()
    if _is_json_object(first):
        return "jsonl"
    if inner_suffix == ".json" and first[:1] in ("[", "{"):
        return "json"
    if inner_suffix in TABLE_EXTENSIONS or _looks_delimited(lines):
        return "table"
    return "other"


def list_recording_files(
    folder: Path,
    *,
    max_files: int = 500,
    max_depth: int = 4,
) -> list[SniffedFile]:
    """List candidate recording files under ``folder`` (hidden entries skipped)."""
    root = Path(folder)
    results: list[SniffedFile] = []
    for path in _walk_limited(root, max_depth):
        if len(results) >= max_files:
            break
        try:
            size = path.stat().st_size
        except OSError:
            continue
        results.append(
            SniffedFile(
                relative_path=path.relative_to(root).as_posix(),
                size_bytes=size,
                kind=_classify(path),
            )
        )
    return results


def _walk_limited(root: Path, max_depth: int) -> Iterator[Path]:
    # max_depth counts subfolder levels below the root (root files are level 0).
    def _inner(directory: Path, depth: int) -> Iterator[Path]:
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        files: list[Path] = []
        dirs: list[Path] = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    dirs.append(entry)
                elif entry.is_file():
                    files.append(entry)
            except OSError:
                continue
        yield from files
        if depth < max_depth:
            for sub in dirs:
                yield from _inner(sub, depth + 1)

    return _inner(root, 0)


# ------------------------------------------------------------ table sniffing


def _resolve_inside(folder: Path, relative_path: str) -> Path:
    root = Path(folder).resolve()
    candidate = (root / relative_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise CustomImportError(
            "path_outside_folder", "The sample file is outside the recording folder."
        ) from exc
    if not candidate.is_file():
        raise CustomImportError(
            "file_missing", f"Sample file not found: {relative_path}", {"path": relative_path}
        )
    return candidate


def _decode_sample(data: bytes, truncated: bool) -> tuple[str, str]:
    body = data
    if truncated:
        cut = body.rfind(b"\n")
        if cut > 0:
            body = body[: cut + 1]
    for encoding in ENCODINGS:
        try:
            return body.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return body.decode("latin-1"), "latin-1"


def _is_number(text: str) -> bool:
    return parse_finite_float(text) is not None


def _delimiter_count(line: str, delimiter: str) -> int:
    text = _DECIMAL_COMMA_TOKEN_RE.sub("", line) if delimiter == "," else line
    return text.count(delimiter)


def _delimiter_consistency(sample: list[str], delimiter: str) -> tuple[float, int]:
    counts = [_delimiter_count(line, delimiter) for line in sample]
    nonzero = [count for count in counts if count > 0]
    if not nonzero:
        return 0.0, 0
    modal, frequency = Counter(nonzero).most_common(1)[0]
    return frequency / len(sample), modal


def _detect_delimiter(lines: list[str]) -> str:
    sample = [line for line in lines if line.strip()][:30]
    if not sample:
        return ","
    try:
        sniffed = csv.Sniffer().sniff("\n".join(sample[:20]), delimiters=",\t;|").delimiter
    except csv.Error:
        sniffed = None
    best = ","
    best_key: tuple[float, bool, int, int] | None = None
    for order, delimiter in enumerate(ALLOWED_DELIMITERS):
        fraction, modal = _delimiter_consistency(sample, delimiter)
        if modal == 0:
            continue
        key = (round(fraction, 3), delimiter == sniffed, modal, -order)
        if best_key is None or key > best_key:
            best_key, best = key, delimiter
    return best


def _detect_comment_prefix(lines: list[str]) -> str | None:
    flags = [line.startswith("#") for line in lines[:50]]
    if flags and flags[0] and not all(flags):
        return "#"
    return None


def _detect_header_index(parsed: list[list[str]]) -> int:
    """Pick the first mostly-textual line whose width matches the lines after it."""
    for index, fields in enumerate(parsed[:10]):
        cells = [cell.strip() for cell in fields if cell.strip()]
        if len(fields) < 2 or not cells:
            continue
        numeric = sum(1 for cell in cells if _is_number(cell))
        if numeric * 2 > len(cells):
            continue
        following = parsed[index + 1 : index + 4]
        if following and not any(len(row) == len(fields) and row for row in following):
            continue
        return index
    return 0


def _detect_decimal(delimiter: str, rows: list[list[str]]) -> str:
    if delimiter == ",":
        return "."
    comma = dot = 0
    for row in rows:
        for cell in row:
            value = cell.strip()
            if _COMMA_NUMBER_RE.match(value):
                comma += 1
            elif _DOT_NUMBER_RE.match(value):
                dot += 1
    return "," if comma > 0 and comma > dot else "."


def _propose_csv_reader(lines: list[str], compression: str, encoding: str) -> TableReader:
    prefix = _detect_comment_prefix(lines)
    non_comment = [line for line in lines if not (prefix and line.startswith(prefix))]
    delimiter = _detect_delimiter(non_comment[:60])
    parsed = [
        next(csv.reader([line], delimiter=delimiter), []) for line in non_comment[:12]
    ]
    header_index = _detect_header_index(parsed)
    data_rows = parsed[header_index + 1 : header_index + 31]
    return TableReader(
        format="csv",
        compression=compression,  # type: ignore[arg-type]
        delimiter=delimiter,  # type: ignore[arg-type]
        encoding=encoding,  # type: ignore[arg-type]
        header_line=header_index,
        comment_prefix=prefix,
        decimal=_detect_decimal(delimiter, data_rows),  # type: ignore[arg-type]
    )


def _axis_of(name: str) -> str | None:
    lower = name.lower()
    if not re.search(r"gaze|pos|point|norm", lower):
        return None
    if re.search(r"(^|[^a-z])x([^a-z]|$)", lower):
        return "x"
    if re.search(r"(^|[^a-z])y([^a-z]|$)", lower):
        return "y"
    if lower.endswith(".0"):
        return "x"
    if lower.endswith(".1"):
        return "y"
    return None


def _column_stats(name: str, values: list[str]) -> ColumnStats:
    total = len(values)
    present = [value.strip() for value in values if value.strip().lower() not in _MISSING_TOKENS]
    if not present:
        return ColumnStats(
            name=name,
            inferred_type="empty",
            non_empty_ratio=0.0,
            min=None,
            max=None,
            monotonic_non_decreasing=False,
            distinct_count=0,
        )
    ratio = len(present) / total if total else 0.0
    if {value.lower() for value in present} <= {"true", "false"}:
        kind = "bool"
    elif all(_INT_RE.match(value) for value in present):
        kind = "int"
    elif all(_is_number(value) for value in present):
        kind = "float"
    else:
        kind = "text"

    distinct = set(present)
    distinct_count = min(len(distinct), 50)
    samples = list(dict.fromkeys(present))[:8] if len(distinct) <= 8 and kind != "float" else []

    numbers: list[int | float] | None = None
    if kind == "int":
        numbers = [int(value) for value in present]
    elif kind == "float":
        numbers = [float(value) for value in present]

    if numbers is None:
        return ColumnStats(
            name=name,
            inferred_type=kind,
            non_empty_ratio=ratio,
            min=None,
            max=None,
            monotonic_non_decreasing=False,
            distinct_count=distinct_count,
            sample_values=samples,
        )

    monotonic = len(numbers) >= 2 and all(b >= a for a, b in zip(numbers, numbers[1:]))
    median_step = None
    if monotonic:
        steps = [b - a for a, b in zip(numbers, numbers[1:]) if b > a]
        if steps:
            median_step = float(statistics.median(steps))
    fraction = None
    if kind == "float":
        fraction = sum(1 for value in numbers if 0.0 <= value <= 1.0) / len(numbers)
    return ColumnStats(
        name=name,
        inferred_type=kind,
        non_empty_ratio=ratio,
        min=float(min(numbers)),
        max=float(max(numbers)),
        monotonic_non_decreasing=monotonic,
        distinct_count=distinct_count,
        sample_values=samples,
        median_step=median_step,
        fraction_in_0_1=fraction,
    )


def _record_type_candidates(records: list[dict[str, str]]) -> dict[str, list[str]]:
    seen: dict[str, list[str]] = {}
    too_many: set[str] = set()
    for record in records:
        for key, value in record.items():
            if key in too_many or not value or _is_number(value):
                continue
            values = seen.setdefault(key, [])
            if value not in values:
                values.append(value)
                if len(values) > 8:
                    too_many.add(key)
    return {key: values for key, values in seen.items() if key not in too_many}


def sniff_table(
    folder: Path,
    relative_path: str,
    *,
    sample_rows: int = 2000,
) -> SniffedTable:
    """Propose a reader for one table file and summarise its columns."""
    path = _resolve_inside(folder, relative_path)
    compressed = path.name.lower().endswith(".gz")
    compression = "gzip" if compressed else "none"
    try:
        raw = _read_bytes(path, compressed, _SAMPLE_BYTES)
    except (OSError, EOFError) as exc:
        raise CustomImportError(
            "file_unreadable", f"Cannot read '{path.name}': {exc}", {"path": relative_path}
        ) from exc
    text, encoding = _decode_sample(raw, truncated=len(raw) >= _SAMPLE_BYTES)
    lines = text.splitlines()
    first_content = next((line.strip() for line in lines if line.strip()), "")

    if _is_json_object(first_content):
        reader = TableReader(
            format="jsonl",
            compression=compression,  # type: ignore[arg-type]
            encoding=encoding,  # type: ignore[arg-type]
        )
        records = list(iter_records(path, reader, max_records=sample_rows))
        columns: list[str] = []
        seen_columns: set[str] = set()
        for record in records:
            for key in record:
                if key not in seen_columns:
                    seen_columns.add(key)
                    columns.append(key)
        candidates = _record_type_candidates(records)
    else:
        reader = _propose_csv_reader(lines, compression, encoding)
        columns = read_csv_header(path, reader)
        records = list(iter_records(path, reader, max_records=sample_rows))
        candidates = {}

    stats = [_column_stats(name, [record.get(name, "") for record in records]) for name in columns]
    return SniffedTable(
        relative_path=relative_path,
        reader=reader,
        columns=stats,
        sample_records=records[:20],
        sampled_rows=len(records),
        record_type_candidates=candidates,
    )


# ----------------------------------------------------------- suggestions


def guess_time_unit(median_step: float | None, values_span: float | None) -> TimeUnit | None:
    """Pick the clock unit that gives a 30-2000 Hz sample interval.

    ``median_step`` and ``values_span`` are in the column's native unit.
    Returns None when no unit fits, when more than one fits, or when the
    recording is shorter than one second in the candidate unit.
    """
    if median_step is None or not math.isfinite(median_step) or median_step <= 0:
        return None
    fits: list[str] = []
    for unit, factor in _TIME_UNIT_MS.items():
        interval_ms = median_step * factor
        if not 0.5 <= interval_ms <= 34.0:
            continue
        if values_span is not None and values_span * factor < 1000.0:
            continue
        fits.append(unit)
    if len(fits) == 1:
        return fits[0]  # type: ignore[return-value]
    return None


def _column_span(column: ColumnStats) -> float | None:
    if column.min is None or column.max is None:
        return None
    return column.max - column.min


def suggest_candidates(table: SniffedTable) -> dict[str, list[str]]:
    """Heuristic column roles for the wizard. Deterministic, no model.

    Keys: ``timestamp`` (monotonic numeric, ranked by name hint then integer
    type), ``gaze_x`` / ``gaze_y`` (name has x/y and gaze/pos/point/norm, or
    jsonl ``.0``/``.1`` under such a name), ``normalized_x`` / ``normalized_y``
    (the gaze candidates with at least 95 % of values in 0..1), ``validity``
    (valid/worn/confidence/status-like names that are bool-like, few-valued
    or confidence), and ``pupil`` (pupil or diameter numeric columns).
    """
    numeric = [c for c in table.columns if c.inferred_type in ("int", "float")]

    def timestamp_hint(name: str) -> int:
        lower = name.lower()
        if "timestamp" in lower or re.search(r"(^|[^a-z])ts([^a-z]|$)", lower):
            return 2
        return 1 if "time" in lower else 0

    timestamp_pool = [
        (index, c)
        for index, c in enumerate(numeric)
        if c.monotonic_non_decreasing and c.median_step is not None
    ]
    timestamp_pool.sort(
        key=lambda item: (
            -timestamp_hint(item[1].name),
            0 if item[1].inferred_type == "int" else 1,
            item[0],
        )
    )
    timestamp = [c.name for _, c in timestamp_pool]

    gaze_x = [c.name for c in numeric if _axis_of(c.name) == "x"]
    gaze_y = [c.name for c in numeric if _axis_of(c.name) == "y"]
    normalized_x = [
        c.name
        for c in numeric
        if _axis_of(c.name) == "x" and c.fraction_in_0_1 is not None and c.fraction_in_0_1 >= 0.95
    ]
    normalized_y = [
        c.name
        for c in numeric
        if _axis_of(c.name) == "y" and c.fraction_in_0_1 is not None and c.fraction_in_0_1 >= 0.95
    ]

    validity_hint = re.compile(r"valid|worn|confiden|status|quality|tracked")
    validity = [
        c.name
        for c in table.columns
        if validity_hint.search(c.name.lower())
        and (
            c.inferred_type == "bool"
            or c.distinct_count <= 4
            or "confiden" in c.name.lower()
        )
        and c.inferred_type != "empty"
    ]

    pupil = [
        c.name
        for c in numeric
        if re.search(r"pupil|diameter", c.name.lower())
    ]

    return {
        "timestamp": timestamp,
        "gaze_x": gaze_x,
        "gaze_y": gaze_y,
        "normalized_x": normalized_x,
        "normalized_y": normalized_y,
        "validity": validity,
        "pupil": pupil,
    }


__all__ = [
    "ColumnStats",
    "SniffedFile",
    "SniffedTable",
    "guess_time_unit",
    "list_recording_files",
    "sniff_table",
    "suggest_candidates",
]
