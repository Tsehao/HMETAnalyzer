from __future__ import annotations

import csv
from pathlib import Path
from typing import Any
from headgaze_v01.api.errors import HeadGazeError, ErrorCode

def read_csv_header(path: Path) -> list[str]:
    if not path.exists() or not path.is_file():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"CSV file not found: '{path}'")
    try:
        with open(path, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header is None:
                raise HeadGazeError(ErrorCode.SOURCE_SCHEMA_UNSUPPORTED, f"CSV file '{path}' is empty")
            return [col.strip() for col in header]
    except Exception as e:
        if isinstance(e, HeadGazeError):
            raise
        raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Failed to read CSV header from '{path}': {e}") from e

def count_csv_rows(path: Path) -> int:
    if not path.exists() or not path.is_file():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"CSV file not found: '{path}'")
    try:
        with open(path, "rb") as f:
            lines = sum(1 for _ in f)
        return max(0, lines - 1)
    except Exception as e:
        raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Failed counting rows in '{path}': {e}") from e

def sample_csv_rows(path: Path, max_samples: int = 100) -> list[dict[str, Any]]:
    if not path.exists() or not path.is_file():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"CSV file not found: '{path}'")
    samples: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for idx, row in enumerate(reader):
                samples.append(dict(row))
                if len(samples) >= max_samples:
                    break
        return samples
    except Exception as e:
        raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Failed sampling CSV rows from '{path}': {e}") from e
