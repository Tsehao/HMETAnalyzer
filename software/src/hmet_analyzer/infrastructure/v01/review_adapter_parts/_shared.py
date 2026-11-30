"""Module-level helpers shared by the V01ReviewAdapter mixins.

Moved verbatim from review_adapter.py; re-imported there so existing
``from ...review_adapter import X`` imports keep working.
"""

from __future__ import annotations
from pathlib import Path
from headgaze_v01 import HeadGazeEngine


def _read_run_manifest(path: Path) -> object:
    """Parse a run manifest once per file version (cache lives in Core)."""
    return HeadGazeEngine.read_review_run_manifest(path)
