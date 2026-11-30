"""Named indices for the Analysis workspace sub-pages.

The values must match the ``stack.addWidget`` order in
``AnalysisWorkspace.setup_ui`` (``analysis_workspace.py``). The test
``tests/unit/app/test_analysis_pages.py`` enforces that agreement.

``IntEnum`` members compare equal to plain ints, so existing int-based
callers and signals keep working unchanged. This module has no Qt imports.
"""

from __future__ import annotations

from enum import IntEnum


class AnalysisPage(IntEnum):
    """Stack index of each Analysis sub-page."""

    SUMMARY = 0
    EVENTS = 1
    SYNC = 2
    AOI_DEFINE = 3
    EXTERNAL_CAMERA = 4
    RUN_MONITOR = 5
    EPOCH = 6
    AOI_REVIEW = 7
    GPS_EPOCH = 8  # Entered from the Epoch header or left-nav; shares GPS context.
    EPOCH_REVIEW = 9
