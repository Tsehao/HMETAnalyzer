"""AOI progress of one recording, judged from results that still exist.

``mapping_graph.json`` and ``published_mapping.json`` are history and pointer
files: both can outlive the results they describe, so their presence alone
never counts as progress.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from headgaze_v01.application.aoi.models import PUBLISHED_MAPPING_FILE_NAME

_COMPLETED_STATUSES = frozenset({"COMPLETED", "SUCCEEDED", "SUCCESS"})
_RUN_MANIFEST_PATTERNS = (
    "cmp_*/run.json",
    "v3_*/run.json",
    "weighted_evidence_fusion/*/run.json",
    "fixation_attribution/*/run.json",
    "fixation_attribution_runs/*/run.json",
    "aoi_matching/*/run.json",
    "tracking_runs/*/run.json",
    "runs/*.json",
)
_LEGACY_FLAT_RESULTS = ("track_state.parquet", "masks.parquet")


def _read_object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _aoi_roots(aoi_dir: Path) -> Iterator[Path]:
    yield aoi_dir
    sources = aoi_dir / "sources"
    if sources.is_dir():
        yield from (path for path in sources.iterdir() if path.is_dir())


def _completed_run_id(path: Path) -> str | None:
    """Apply the AOI Review rule: completed, and not a child of another run."""

    payload = _read_object(path)
    if not payload or str(payload.get("run_role") or "").strip().lower() == "child":
        return None
    status = str(payload.get("status") or "").strip().upper()
    execution = str(payload.get("execution_state") or "").strip().upper()
    if (status and status not in _COMPLETED_STATUSES) or execution not in {"", "COMPLETED"}:
        return None
    fallback = path.parent.name if path.name == "run.json" else path.stem
    return str(payload.get("run_id") or fallback).strip() or None


def _completed_run_ids(aoi_dir: Path) -> set[str]:
    return {
        run_id
        for root in _aoi_roots(aoi_dir)
        for pattern in _RUN_MANIFEST_PATTERNS
        for manifest in root.glob(pattern)
        if (run_id := _completed_run_id(manifest)) is not None
    }


def _has_version_files(recording_dir: Path, version: dict[str, Any]) -> bool:
    reference = str(version.get("artifact_ref") or "").strip()
    return bool(reference) and (recording_dir / reference).is_dir()


def aoi_mapping_state(recording_dir: Path) -> tuple[str, str | None]:
    """Return ``none``, ``mapped`` or ``published``, plus the publish time."""

    recording_dir = Path(recording_dir)
    aoi_dir = recording_dir / "derived" / "aoi"
    try:
        if not aoi_dir.is_dir():
            return "none", None
        graph = _read_object(aoi_dir / "review" / "mapping_graph.json")
        raw_versions = graph.get("versions")
        versions = [
            item
            for item in (raw_versions if isinstance(raw_versions, list) else [])
            if isinstance(item, dict)
        ]
        run_ids = _completed_run_ids(aoi_dir)
        has_flat_results = any((aoi_dir / name).is_file() for name in _LEGACY_FLAT_RESULTS)

        def has_results(version: dict[str, Any]) -> bool:
            if version.get("artifact_ref"):
                return _has_version_files(recording_dir, version)
            # An original version has no folder of its own: it is the mapping run.
            return str(version.get("mapping_run_id") or "") in run_ids or has_flat_results

        pointer = _read_object(aoi_dir / PUBLISHED_MAPPING_FILE_NAME)
        published_id = str(pointer.get("version_id") or "")
        if published_id and any(
            str(version.get("version_id") or "") == published_id
            and bool(version.get("approved_for_statistics"))
            and has_results(version)
            for version in versions
        ):
            return "published", str(pointer.get("published_at_utc") or "") or None
        if run_ids or has_flat_results or any(has_results(version) for version in versions):
            return "mapped", None
    except OSError:
        return "none", None
    return "none", None
