"""Deterministic filesystem namespaces for source-pinned AOI artifacts.

The original scene keeps its historical flat ``derived/aoi`` layout for
backward compatibility.  Every derived analysis source gets a separate,
fingerprinted namespace so a source-specific fixation/matching/tracking run
cannot overwrite or be discovered as an original-scene artifact.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from headgaze_v01.infrastructure.path_policy import ensure_path_budget


ORIGINAL_ANALYSIS_SOURCE_ID = "original_scene"


def source_namespace_name(analysis_source_id: str | None) -> str | None:
    """Return a compact deterministic directory key for one analysis source.

    ``None``, an empty ID, and ``original_scene`` intentionally return
    ``None`` so callers retain the existing original-scene paths.  The
    complete source identity remains in source manifests; this path key uses
    80 digest bits and is independent of the source ID's length.
    """

    source_id = str(analysis_source_id or ORIGINAL_ANALYSIS_SOURCE_ID).strip()
    if not source_id or source_id == ORIGINAL_ANALYSIS_SOURCE_ID:
        return None
    digest = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:20]
    return f"src_{digest}"


def legacy_source_namespace_name(analysis_source_id: str | None) -> str | None:
    """Return the previous readable-prefix namespace for compatibility."""

    source_id = str(analysis_source_id or ORIGINAL_ANALYSIS_SOURCE_ID).strip()
    if not source_id or source_id == ORIGINAL_ANALYSIS_SOURCE_ID:
        return None
    prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_id).strip("._-")[:48] or "external"
    digest = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _validate_compact_namespace(path: Path, source_id: str) -> bool:
    """Validate an existing compact root; return whether its manifest exists."""

    if not path.exists():
        return False
    metadata_path = path / "source_namespace.json"
    if metadata_path.is_file():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as error:
            raise ValueError(f"AOI source namespace metadata is unreadable: {metadata_path}") from error
        if not isinstance(metadata, dict):
            raise ValueError(f"AOI source namespace metadata is invalid: {metadata_path}")
        if str(metadata.get("analysis_source_id") or "") != source_id:
            raise ValueError(f"AOI source namespace key collision at {path}")
        return True
    try:
        has_entries = next(path.iterdir(), None) is not None
    except OSError as error:
        raise ValueError(f"AOI source namespace path is not a directory: {path}") from error
    if has_entries:
        raise ValueError(f"AOI source namespace has files but no identity metadata: {path}")
    return False


def source_aoi_dirs(recording_dir: Path, analysis_source_id: str | None) -> tuple[Path, ...]:
    """Return trusted AOI roots, preferring compact artifacts with identity metadata."""

    root = Path(recording_dir) / "derived" / "aoi"
    namespace = source_namespace_name(analysis_source_id)
    if namespace is None:
        return (root,)
    sources_root = root / "sources"
    compact = sources_root / namespace
    legacy_namespace = legacy_source_namespace_name(analysis_source_id)
    legacy = sources_root / str(legacy_namespace)
    source_id = str(analysis_source_id or "").strip()
    has_compact_identity = _validate_compact_namespace(compact, source_id)
    if compact.exists() and not has_compact_identity and legacy.exists():
        # A partially-created empty compact folder must not mask old artifacts.
        return (legacy, compact)
    return (compact,) if compact == legacy else (compact, legacy)


def source_aoi_dir(recording_dir: Path, analysis_source_id: str | None) -> Path:
    """Resolve the existing AOI root for reads, preferring the compact path."""

    candidates = source_aoi_dirs(recording_dir, analysis_source_id)
    return next((path for path in candidates if path.exists()), candidates[0])


def source_aoi_path(
    recording_dir: Path,
    analysis_source_id: str | None,
    *relative_parts: str,
) -> Path:
    """Resolve a specific existing source artifact across new and legacy roots."""

    candidates = source_aoi_dirs(recording_dir, analysis_source_id)
    paths = tuple(root.joinpath(*relative_parts) for root in candidates)
    return next((path for path in paths if path.exists()), paths[0])


def source_aoi_write_dir(
    recording_dir: Path,
    analysis_source_id: str | None,
    *,
    create: bool = True,
) -> Path:
    """Return the compact write root and persist its full source identity."""

    base_path = Path(recording_dir) / "derived" / "aoi"
    namespace = source_namespace_name(analysis_source_id)
    if namespace is None:
        ensure_path_budget((base_path,), operation="resolve AOI source artifact directory")
        return base_path
    source_id = str(analysis_source_id or "").strip()
    path = base_path / "sources" / namespace
    metadata_path = path / "source_namespace.json"
    ensure_path_budget(
        (base_path, path, metadata_path),
        operation="resolve AOI source namespace",
    )
    has_metadata = _validate_compact_namespace(path, source_id)
    if not create:
        return path
    path.mkdir(parents=True, exist_ok=True)
    metadata = {
        "schema_version": "aoi-source-namespace/v1",
        "namespace": namespace,
        "analysis_source_id": source_id,
        "analysis_source_id_sha256": hashlib.sha256(source_id.encode("utf-8")).hexdigest(),
    }
    if not has_metadata:
        try:
            with metadata_path.open("x", encoding="utf-8") as handle:
                json.dump(metadata, handle, ensure_ascii=False, indent=2)
        except FileExistsError:
            existing = json.loads(metadata_path.read_text(encoding="utf-8"))
            if not isinstance(existing, dict) or str(existing.get("analysis_source_id") or "") != source_id:
                raise ValueError(f"AOI source namespace key collision at {path}")
    return path
