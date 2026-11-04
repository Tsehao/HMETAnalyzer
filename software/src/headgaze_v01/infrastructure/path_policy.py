"""Portable checks and short sibling temporary paths for app-owned writes."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
from typing import Iterable

from headgaze_v01.api.errors import ErrorCode, HeadGazeError


PORTABLE_PATH_BUDGET = 240
PORTABLE_COMPONENT_BUDGET = 240


def normalized_absolute_path(path: Path | str) -> str:
    """Return a normalized absolute path without requiring it to exist."""

    return os.path.normpath(os.path.abspath(os.fspath(path)))


def _utf16_code_units(value: str) -> int:
    """Count Windows path length in UTF-16 code units, including astral chars."""

    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def ensure_path_budget(
    paths: Iterable[Path | str],
    *,
    operation: str,
    budget: int = PORTABLE_PATH_BUDGET,
) -> None:
    """Reject generated paths that exceed the conservative portable budget."""

    for candidate in paths:
        normalized = normalized_absolute_path(candidate)
        component = max(
            normalized.replace("\\", "/").split("/"),
            key=_utf16_code_units,
            default="",
        )
        path_length = _utf16_code_units(normalized)
        component_length = _utf16_code_units(component)
        if path_length > budget or component_length > PORTABLE_COMPONENT_BUDGET:
            reason = (
                f"{operation} cannot continue because a generated path exceeds the "
                f"portable path budget ({path_length} UTF-16 code units; limit {budget})."
            )
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                reason,
                message_params={
                    "operation": operation,
                    "path": normalized,
                    "path_length": path_length,
                    "path_budget": budget,
                    "component": component,
                    "component_length": component_length,
                    "component_budget": PORTABLE_COMPONENT_BUDGET,
                },
                recoverable=True,
                suggested_action=(
                    "Choose a shorter workspace or output folder, then retry the operation."
                ),
            )


def create_sibling_temp_path(
    target: Path,
    *,
    suffix: str | None = None,
    operation: str = "write output",
) -> Path:
    """Create a short unique temporary file beside ``target``.

    The temporary component is independent of the destination basename, so a
    long logical filename does not become longer when an atomic writer adds a
    random suffix. The returned file exists and is closed for Windows replace.
    """

    target = Path(target)
    temp_suffix = suffix if suffix is not None else f".tmp{target.suffix}"
    sample = target.parent / f".tmp_12345678{temp_suffix}"
    ensure_path_budget((target.parent, target, sample), operation=operation)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(
        prefix=".tmp_",
        suffix=temp_suffix,
        dir=str(target.parent),
    )
    os.close(descriptor)
    return Path(name)
