"""Core read, parse and mask helpers for AOI Review artifacts.

The functions here were previously implemented inside the app bridge
(``hmet_analyzer.infrastructure.v01.review_adapter``).  They return plain
Python data (rows, tuples, arrays, dataclasses) and keep the exact cache kinds,
caching semantics, exception types and user-facing messages of the original
code.  The bridge reaches them through static ``HeadGazeEngine`` methods.
"""

from __future__ import annotations

import copy
import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pyarrow.parquet as pq

from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.review_revision_service import ReviewRevisionValidationError
from headgaze_v01.application.aoi.rle import decode_mask, encode_mask
from headgaze_v01.application.aoi.v3_review_artifacts import (
    V3ReviewArtifactError,
    locate_v3_indexed_artifact,
    read_v3_artifact_index,
    read_v3_verified_csv,
)
from headgaze_v01.infrastructure.artifact_read_cache import cached_read, copy_rows

# Cache kinds for parsed run artifacts.  Each names the parser, so the same
# file may be cached under different interpretations without collisions.
MAPPING_CSV_KIND = "review_mapping_csv/v1"
RUN_MANIFEST_KIND = "review_run_manifest_json/v1"
V3_INDEX_KIND = "review_v3_index/v1"
V3_VERIFIED_CSV_KIND = "review_v3_verified_csv/v1"

_MASK_ROW_COLUMNS = ("frame_idx", "aoi_id", "is_active", "rle_counts", "mask_width", "mask_height")
_CANONICAL_ROW_COLUMNS = (
    "frame_idx",
    "aoi_id",
    "mask_ref",
    "mask_available",
    "overlay_state",
    "mask_source",
    "propagation_confidence",
    "reason",
    "propagation_reason",
    "rle_counts",
    "mask_width",
    "mask_height",
)


@dataclass(frozen=True)
class ReviewMaskMeasurement:
    """Encoded binary mask plus its bounding box, centroid and area."""

    mask_height: int
    mask_width: int
    rle_counts: str
    bbox_x: Optional[int]
    bbox_y: Optional[int]
    bbox_w: Optional[int]
    bbox_h: Optional[int]
    centroid_x: Optional[float]
    centroid_y: Optional[float]
    area: int


# ---------------------------------------------------------------------------
# JSON / CSV artifacts
# ---------------------------------------------------------------------------


def load_json_document(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def read_run_manifest(path: Path) -> object:
    """Parse a run manifest once per file version.

    Callers get a private deep copy because manifest payloads flow into DTOs
    and entry dictionaries.  Read and parse errors raise, and are not cached,
    so callers keep their existing ``except`` handling.
    """
    return copy.deepcopy(
        cached_read(path, RUN_MANIFEST_KIND, lambda: load_json_document(path), size_factor=3)
    )


def parse_mapping_csv(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def read_mapping_csv(path: Path) -> list[dict[str, object]]:
    """Return fresh row dicts, parsing each file version at most once.

    Callers mutate rows in place (the Composite alias backfill does), so
    the cache keeps its own rows and every call receives copies.
    """
    rows = cached_read(
        path,
        MAPPING_CSV_KIND,
        lambda: parse_mapping_csv(path),
        size_factor=3,
    )
    return copy_rows(rows)


def read_v3_indexed_csv(
    run_dir: Path,
    artifact_name: str,
    *,
    expected_run_id: str | None = None,
) -> list[dict[str, object]]:
    """Read a V3 CSV through the shared index, containment and digest gate.

    The index is parsed once per index file version (keyed on its
    mtime/size and run id).  The digest-verified CSV rows are cached on the
    CSV's own mtime/size plus the index's content digest, so a rewritten
    index or CSV is re-verified.  Structural checks run on every call
    because they are cheap and depend on the caller's run id.
    """
    run_root = Path(run_dir).resolve()
    index, index_sha256 = cached_read(
        run_root / "artifact_index.json",
        f"{V3_INDEX_KIND}|{expected_run_id or ''}",
        lambda: read_v3_artifact_index(run_root, expected_run_id=expected_run_id),
    )
    csv_path, expected_sha256 = locate_v3_indexed_artifact(
        run_root,
        artifact_name,
        index_payload=index,
        expected_run_id=expected_run_id,
    )
    rows = cached_read(
        csv_path,
        f"{V3_VERIFIED_CSV_KIND}|{artifact_name}|{expected_sha256}|{index_sha256}",
        lambda: read_v3_verified_csv(csv_path, expected_sha256),
        size_factor=3,
    )
    return copy_rows(rows)


def read_v3_indexed_attributions(
    run_dir: Path,
    *,
    expected_run_id: str | None = None,
) -> list[dict[str, object]] | None:
    """Read a V3 Review CSV only when its run artifact index validates it."""
    try:
        return read_v3_indexed_csv(
            run_dir,
            "fixation_attributions.csv",
            expected_run_id=expected_run_id,
        )
    except (V3ReviewArtifactError, OSError, ValueError, TypeError, KeyError):
        return None


# ---------------------------------------------------------------------------
# Parquet reads
# ---------------------------------------------------------------------------


def read_frame_index_rows(frame_path: Path) -> list[dict[str, Any]]:
    """Return ``frame_idx`` and ``timestamp`` rows of a frame index Parquet."""
    return pq.read_table(frame_path, columns=["frame_idx", "timestamp"]).to_pylist()


def read_mapping_frame_mask_rows(path: Path, frame_index: int) -> list[dict[str, Any]]:
    """Return the ``masks.parquet`` rows of one frame (raises on read errors)."""
    table = pq.read_table(
        path,
        columns=list(_MASK_ROW_COLUMNS),
        filters=[("frame_idx", "=", int(frame_index))],
    )
    return table.to_pylist()


def read_canonical_frame_rows(path: Path | None, frame_index: int) -> list[dict[str, Any]] | None:
    """Read one frame from a canonical Parquet file.

    ``None`` means the canonical artifact is absent/unreadable, allowing
    the compatibility PNG path.  An empty list means the artifact was
    valid but contains no row for this frame; callers must preserve that
    distinction so a persisted UNAVAILABLE row blocks PNG fallback.
    """

    if path is None or not path.is_file():
        return None
    try:
        schema_names = set(pq.read_schema(path).names)
        if "frame_idx" not in schema_names:
            return None
        columns = [name for name in _CANONICAL_ROW_COLUMNS if name in schema_names]
        table = pq.read_table(
            path,
            columns=columns,
            filters=[("frame_idx", "=", int(frame_index))],
        )
        return [dict(row) for row in table.to_pylist()]
    except Exception:  # pyarrow exception classes vary by supported version.
        return None


# ---------------------------------------------------------------------------
# Mask decoding / encoding / geometry
# ---------------------------------------------------------------------------


def read_png_mask_rle(path: Path) -> Optional[tuple[int, int, str]]:
    """Encode a compatibility PNG mask as ``(width, height, rle_counts)``.

    Returns ``None`` when the file is missing, unreadable, not 2-D, or has no
    positive pixel.
    """
    if not path.is_file():
        return None
    try:
        from PIL import Image

        with Image.open(path) as image:
            mask = np.asarray(image.convert("L"), dtype=np.uint8)
    except (ImportError, OSError, ValueError):
        return None
    if mask.ndim != 2 or not bool(np.any(mask > 0)):
        return None
    height, width = (int(value) for value in mask.shape[:2])
    return width, height, encode_mask((mask > 0).astype(np.uint8))


def decode_review_reference_mask(reference) -> np.ndarray:
    """Decode an accepted Review reference mask and validate its dimensions."""
    try:
        mask = decode_mask(reference.mask_rle)
    except (TypeError, ValueError, OverflowError) as error:
        raise ReviewRevisionValidationError(
            f"accepted Review reference '{reference.reference_id}' is invalid"
        ) from error
    if mask.shape != (reference.frame_height, reference.frame_width) or not np.any(mask):
        raise ReviewRevisionValidationError(
            f"accepted Review reference '{reference.reference_id}' has invalid dimensions"
        )
    return mask


def decode_review_anchor_mask(rle_counts: str, *, frame_idx: int) -> np.ndarray:
    """Decode a local anchor mask used as a REBUILD seed."""
    try:
        return decode_mask(rle_counts)
    except (TypeError, ValueError, OverflowError) as error:
        raise ReviewRevisionValidationError(
            f"local anchor mask at frame {frame_idx} is invalid"
        ) from error


def require_review_seed_shape(
    seed_mask: np.ndarray,
    *,
    expected_shape: tuple[int, int],
    anchor_frame: int,
) -> None:
    """Reject a REBUILD seed whose dimensions differ from the reference frame."""
    if seed_mask.shape != tuple(expected_shape):
        raise ReviewRevisionValidationError(
            f"REBUILD anchor frame {anchor_frame} has unexpected mask dimensions"
        )


def review_mask_is_visible(mask) -> bool:
    """Return True when a propagated mask exists and contains a positive pixel."""
    return mask is not None and bool(np.any(mask > 0))


def measure_review_mask(
    mask,
    *,
    frame_idx: int,
    expected_shape: tuple[int, int],
) -> ReviewMaskMeasurement:
    """Binarize a propagated mask and return its RLE, bbox, centroid and area."""
    binary_mask = (np.asarray(mask) > 0).astype(np.uint8)
    if binary_mask.shape != tuple(expected_shape):
        raise ReviewRevisionValidationError(
            f"REBUILD result frame {frame_idx} has unexpected mask dimensions"
        )
    bbox = mask_to_bbox(binary_mask)
    centroid = mask_to_centroid(binary_mask)
    return ReviewMaskMeasurement(
        mask_height=int(binary_mask.shape[0]),
        mask_width=int(binary_mask.shape[1]),
        rle_counts=encode_mask(binary_mask),
        bbox_x=bbox[0],
        bbox_y=bbox[1],
        bbox_w=bbox[2],
        bbox_h=bbox[3],
        centroid_x=centroid[0],
        centroid_y=centroid[1],
        area=mask_area(binary_mask),
    )
