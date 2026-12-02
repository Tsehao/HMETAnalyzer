"""Atomic file replace shared by the store and the worker. Standard library only."""

from __future__ import annotations

import os
import time
from pathlib import Path

_ATTEMPTS = 40
_DELAY_SECONDS = 0.05


def replace_file(source: Path, target: Path) -> None:
    """``os.replace`` with a short retry: on Windows a reader holding the old file blocks it briefly."""

    for attempt in range(_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _ATTEMPTS - 1:
                raise
            time.sleep(_DELAY_SECONDS)
