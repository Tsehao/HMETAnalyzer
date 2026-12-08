"""Stream records from device files described by a ``TableReader``.

Records come out as flat ``dict[str, str]`` so that the transforms only ever
see strings. csv rows are keyed by header name. jsonl objects are flattened to
dotted keys: ``data.gaze2d.0`` is the first element of the ``gaze2d`` list.
Nothing here loads a whole file into memory.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO, Any

from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.custom_import.rule import TableReader

MAX_FLATTEN_DEPTH = 6
MAX_EXPANDED_LIST = 16

_DECIMAL_COMMA_VALUE = re.compile(r"^-?\d+,\d+$")


def _is_gzip(path: Path, reader: TableReader) -> bool:
    if reader.compression == "gzip":
        return True
    if reader.compression == "none":
        return False
    return path.name.lower().endswith(".gz")


def _open_text(path: Path, reader: TableReader) -> IO[str]:
    try:
        raw: IO[bytes] = gzip.open(path, "rb") if _is_gzip(path, reader) else open(path, "rb")
    except OSError as exc:
        raise CustomImportError(
            "file_unreadable", f"Cannot open '{path.name}': {exc}", {"path": path.name}
        ) from exc
    return io.TextIOWrapper(raw, encoding=reader.encoding, newline="")


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _flatten_into(value: Any, key: str, depth: int, out: dict[str, str]) -> None:
    if isinstance(value, dict) and depth < MAX_FLATTEN_DEPTH:
        for child_key, child in value.items():
            _flatten_into(child, f"{key}.{child_key}" if key else str(child_key), depth + 1, out)
        return
    if isinstance(value, list) and depth < MAX_FLATTEN_DEPTH and len(value) <= MAX_EXPANDED_LIST:
        for index, child in enumerate(value):
            _flatten_into(child, f"{key}.{index}" if key else str(index), depth + 1, out)
        return
    if isinstance(value, (dict, list)):
        # Too deep or too long to expand: the field is not copied.
        return
    if key:
        out[key] = _to_text(value)


def flatten_record(payload: dict[str, Any]) -> dict[str, str]:
    """Flatten one decoded jsonl object into dotted string keys."""
    out: dict[str, str] = {}
    _flatten_into(payload, "", 0, out)
    return out


def _skip_comment_lines(handle: Iterable[str], prefix: str | None) -> Iterator[str]:
    for line in handle:
        if prefix and line.startswith(prefix):
            continue
        yield line


def _csv_header(lines: Iterator[str], reader: TableReader) -> list[str] | None:
    """Consume lines up to and including the header line.

    Returns the stripped names by column position (empty names kept so that
    positions stay aligned with the data rows), or None when there is no header.
    """
    for _ in range(reader.header_line):
        if next(lines, None) is None:
            return None
    header_text = next(lines, None)
    if header_text is None:
        return None
    header = next(csv.reader([header_text], delimiter=reader.delimiter), [])
    return [name.strip() for name in header]


def read_csv_header(path: Path, reader: TableReader) -> list[str]:
    """Return the non-empty column names of a csv table (empty list when none)."""
    with _open_text(path, reader) as handle:
        lines = _skip_comment_lines(handle, reader.comment_prefix)
        names = _csv_header(lines, reader) or []
    return [name for name in names if name]


def _csv_records(handle: IO[str], reader: TableReader) -> Iterator[dict[str, str]]:
    lines = _skip_comment_lines(handle, reader.comment_prefix)
    names = _csv_header(lines, reader)
    if not names:
        return
    for row in csv.reader(lines, delimiter=reader.delimiter):
        if not row or not any(cell.strip() for cell in row):
            continue
        record: dict[str, str] = {}
        for index, name in enumerate(names):
            if not name:
                continue
            value = row[index].strip() if index < len(row) else ""
            if reader.decimal == "," and _DECIMAL_COMMA_VALUE.match(value):
                value = value.replace(",", ".")
            record[name] = value
        yield record


def _jsonl_records(
    handle: IO[str], reader: TableReader
) -> Iterator[dict[str, str]]:
    record_filter = reader.record_filter
    expected = _to_text(record_filter.equals) if record_filter is not None else None
    for line_no, line in enumerate(handle, start=1):
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CustomImportError(
                "bad_json_line", f"Line {line_no} is not valid JSON.", {"line": line_no}
            ) from exc
        if not isinstance(payload, dict):
            raise CustomImportError(
                "bad_json_line", f"Line {line_no} is not a JSON object.", {"line": line_no}
            )
        flat = flatten_record(payload)
        if record_filter is not None and flat.get(record_filter.path) != expected:
            continue
        yield flat


def iter_records(
    path: Path,
    reader: TableReader,
    *,
    max_records: int | None = None,
) -> Iterator[dict[str, str]]:
    """Yield flat string records from one table file, streaming.

    ``max_records`` counts emitted records after filtering. Raises
    ``CustomImportError`` for unreadable files, undecodable text and bad jsonl lines.
    """
    if max_records is not None and max_records <= 0:
        return
    emitted = 0
    try:
        with _open_text(path, reader) as handle:
            records = (
                _csv_records(handle, reader)
                if reader.format == "csv"
                else _jsonl_records(handle, reader)
            )
            for record in records:
                yield record
                emitted += 1
                if max_records is not None and emitted >= max_records:
                    return
    except UnicodeDecodeError as exc:
        raise CustomImportError(
            "decode_failed",
            f"Cannot decode '{path.name}' as {reader.encoding}.",
            {"path": path.name, "encoding": reader.encoding},
        ) from exc
    except EOFError as exc:
        raise CustomImportError(
            "file_unreadable", f"Truncated gzip file '{path.name}'.", {"path": path.name}
        ) from exc
    except OSError as exc:
        raise CustomImportError(
            "file_unreadable", f"Cannot read '{path.name}': {exc}", {"path": path.name}
        ) from exc


__all__ = [
    "MAX_EXPANDED_LIST",
    "MAX_FLATTEN_DEPTH",
    "flatten_record",
    "iter_records",
    "read_csv_header",
]
