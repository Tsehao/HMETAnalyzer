"""Factory for creating a configured HeadGazeEngine instance.

This module is the **single entry point** where the GUI creates a V01
engine.  No other module in ``software/src/hmet_analyzer/`` may import from
``headgaze_v01`` directly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from headgaze_v01 import HeadGazeEngine


def create_engine(
    workspace_root: Path,
    *,
    model_asset_overrides: Mapping[str, str] | None = None,
) -> HeadGazeEngine:
    """Create and return a fully wired :class:`HeadGazeEngine`.

    Parameters
    ----------
    workspace_root:
        Root directory for V01 projects.  The engine creates
        ``projects/`` and ``recordings/`` sub-trees beneath this path.
    model_asset_overrides:
        Verified "model import" settings links (asset key -> local file).
        Empty/None keeps the stock resolution chain (environment variable ->
        packaged default) byte-for-byte.

    Returns
    -------
    HeadGazeEngine
        Ready-to-use engine facade.
    """
    return HeadGazeEngine(
        workspace_root,
        model_asset_overrides=model_asset_overrides,
    )
