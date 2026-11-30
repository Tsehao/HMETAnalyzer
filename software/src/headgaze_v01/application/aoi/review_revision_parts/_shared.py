"""Module-level helpers and constants shared by ReviewRevisionService mixins.

Moved verbatim from review_revision_service.py; re-exported there."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import threading
from headgaze_v01.infrastructure.artifact_read_cache import cached_read
from headgaze_v01.application.aoi.review_revision_parts._types import _CompositeFrameObjectIndex


_FILE_SHA256_CACHE: dict[tuple[str, int, int], str] = {}


_FILE_SHA256_LOCK = threading.RLock()


_MAX_FILE_SHA256_ENTRIES = 256


_COMPOSITE_RUN_JSON_KIND = "review_composite_run_json/v1"


_COMPOSITE_FRAME_INDEX_KIND = "review_composite_frame_index/v1"


def _load_json_document(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_composite_run_manifest(path: Path) -> object:
    """Parse a Composite run manifest once per file version (private copy per call)."""
    return copy.deepcopy(
        cached_read(
            path,
            _COMPOSITE_RUN_JSON_KIND,
            lambda: _load_json_document(path),
            size_factor=3,
        )
    )


def _load_composite_frame_index(path: Path) -> tuple[str, object]:
    """Parse frame_objects.json and index it by frame.

    Read and parse failures raise, and are not cached, so the caller keeps
    returning no masks.  Index-build failures are cached as ``build_error`` and
    re-raised by the caller, matching the original single-pass loop.
    """
    frames_raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(frames_raw, list):
        return ("not_list", None)
    entries: list[tuple[int, object]] = []
    positions: dict[int, list[int]] = {}
    try:
        for frame_item in frames_raw:
            if not isinstance(frame_item, dict):
                continue
            frame_idx = int(frame_item.get("frame_idx") or 0)
            positions.setdefault(frame_idx, []).append(len(entries))
            entries.append((frame_idx, frame_item.get("objects", [])))
    except (ValueError, TypeError) as error:
        return ("build_error", error)
    return (
        "ok",
        _CompositeFrameObjectIndex(
            entries=tuple(entries),
            positions_by_frame={key: tuple(value) for key, value in positions.items()},
        ),
    )
