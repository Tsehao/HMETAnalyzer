"""Photo-YOLO training data: classes, mask outlines and the exported YOLO-seg dataset.

``cv2`` is imported inside the functions that need it, so importing this module
stays light.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.application.aoi.models import (
    AoiDefinition,
    AoiPhotoBackend,
    AoiReference,
)
from headgaze_v01.application.aoi.photo_asset_validation import validate_photo_reference_assets
from headgaze_v01.application.aoi.photo_yolo.contracts import COMPLETE, UNKNOWN
from headgaze_v01.application.aoi.rle import decode_mask

_LOGGER = logging.getLogger(__name__)
# Share of the mask that the kept outlines must cover, in percent.
_COVERAGE_PERCENT = 95
# Two classes on one photo count as overlapping above this share of the smaller mask, in percent.
_OVERLAP_PERCENT = 5


@dataclass(frozen=True)
class PhotoClassSource:
    """One enabled photo-YOLO AOI and the saved photo references it trains on."""

    aoi_id: str
    name: str
    content_sha256: str
    references: tuple[AoiReference, ...]

    @property
    def photo_sha256s(self) -> frozenset[str]:
        return frozenset(item.photo_asset.normalized_source_sha256 for item in self.references)

    @property
    def photo_count(self) -> int:
        return len(self.photo_sha256s)


@dataclass(frozen=True)
class ExportedDataset:
    """Image count, per-image AOI states and the disjoint class pairs of one export."""

    image_count: int
    records: dict[str, dict[str, list[int]]]
    disjoint_pairs: tuple[tuple[str, str], ...]


def _content_sha256(aoi_id: str, references: Iterable[AoiReference]) -> str:
    photos = sorted(
        {(item.photo_asset.normalized_source_sha256, item.photo_asset.mask_sha256) for item in references}
    )
    payload = {"aoi_id": aoi_id, "photos": [list(item) for item in photos]}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def collect_classes(aois: Sequence[AoiDefinition]) -> tuple[PhotoClassSource, ...]:
    """Enabled AOIs with an active CUSTOM_YOLO_SEG variant, ordered by AOI id."""

    classes: list[PhotoClassSource] = []
    for aoi in sorted(aois, key=lambda item: item.aoi_id):
        if not aoi.enabled:
            continue
        variants = [
            variant
            for variant in aoi.variants
            if variant.active
            and variant.photo_reference_set is not None
            and variant.photo_reference_set.backend is AoiPhotoBackend.CUSTOM_YOLO_SEG
        ]
        if not variants:
            continue
        by_id = {reference.reference_id: reference for reference in aoi.references}
        references: list[AoiReference] = []
        seen: set[str] = set()
        for variant in variants:
            for reference_id in variant.photo_reference_set.reference_ids:
                if reference_id in seen:
                    continue
                seen.add(reference_id)
                reference = by_id.get(reference_id)
                if reference is None:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_FOUND,
                        CoreText(
                            QT_TRANSLATE_NOOP("HeadGazeCore", "Photo AOI '{name}' references a missing photo '{photo}'."),
                            name=aoi.name,
                            photo=reference_id,
                        ),
                    )
                if reference.photo_asset is None:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        CoreText(
                            QT_TRANSLATE_NOOP("HeadGazeCore", "Photo AOI '{name}' has a photo without asset provenance."),
                            name=aoi.name,
                        ),
                    )
                references.append(reference)
        classes.append(
            PhotoClassSource(
                aoi_id=aoi.aoi_id,
                name=aoi.name,
                content_sha256=_content_sha256(aoi.aoi_id, references),
                references=tuple(references),
            )
        )
    return tuple(classes)


def _filled(contour: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    import cv2

    canvas = np.zeros(shape, dtype=np.uint8)
    cv2.drawContours(canvas, [contour], -1, 1, thickness=-1)
    return canvas.astype(bool)


def mask_components(mask: np.ndarray) -> list[np.ndarray]:
    """Outlines of the largest parts of a mask that cover at least 95% of its pixels.

    Each outline is an (N, 2) integer array of pixel coordinates.  Parts with
    fewer than three points are unusable and are skipped.  Raises when the
    usable parts cannot reach 95% coverage.
    """

    import cv2

    binary = np.ascontiguousarray(np.asarray(mask) > 0, dtype=np.uint8)
    binary_bool = binary.astype(bool)
    total = int(binary_bool.sum())
    if total == 0:
        return []
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    scored: list[tuple[int, int, np.ndarray]] = []
    for index, contour in enumerate(contours):
        if len(contour) < 3:
            continue
        area = int(np.count_nonzero(_filled(contour, binary.shape) & binary_bool))
        scored.append((area, index, contour))
    scored.sort(key=lambda item: (-item[0], item[1]))

    covered = np.zeros(binary.shape, dtype=bool)
    covered_px = 0
    kept: list[np.ndarray] = []
    for _, _, contour in scored:
        if covered_px * 100 >= _COVERAGE_PERCENT * total:
            break
        kept.append(np.ascontiguousarray(contour.reshape(-1, 2)))
        covered |= _filled(contour, binary.shape)
        covered_px = int(np.count_nonzero(covered & binary_bool))
    if covered_px * 100 < _COVERAGE_PERCENT * total:
        raise HeadGazeError(
            ErrorCode.INVALID_ARGUMENT,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "A photo mask has too many tiny fragments to train on; refine the mask and save again.")),
        )
    return kept


def related_pairs(aois: Sequence[AoiDefinition]) -> set[frozenset[str]]:
    """Ancestor and descendant AOI pairs at any depth of the parent links."""

    by_id = {aoi.aoi_id: aoi for aoi in aois}
    pairs: set[frozenset[str]] = set()
    for aoi in aois:
        seen = {aoi.aoi_id}
        parent_id = aoi.parent_aoi_id
        while parent_id is not None and parent_id in by_id and parent_id not in seen:
            pairs.add(frozenset((aoi.aoi_id, parent_id)))
            seen.add(parent_id)
            parent_id = by_id[parent_id].parent_aoi_id
    return pairs


@dataclass
class _Photo:
    source_path: Path
    masks: dict[int, np.ndarray]


def export_dataset(
    project_dir: Path,
    classes: Sequence[PhotoClassSource],
    aois: Sequence[AoiDefinition],
    destination: Path,
    *,
    assume_no_overlap: bool,
    check_cancelled: Callable[[], None] | None = None,
) -> ExportedDataset:
    """Write ``images/`` and ``labels/`` for every distinct photo and return its records.

    Photos are grouped by their normalized source hash, so a photo shared by
    several AOIs is written once and labelled with every AOI it contains.
    ``check_cancelled`` runs before each reference and each written photo and
    may raise to stop the export.
    """

    project_dir = Path(project_dir)
    destination = Path(destination)
    photos: dict[str, _Photo] = {}
    for class_index, source in enumerate(classes):
        for reference in source.references:
            if check_cancelled is not None:
                check_cancelled()
            integrity = validate_photo_reference_assets(reference, project_dir)
            if integrity.status != "AVAILABLE":
                # The detail may name local paths, so it goes to the log only.
                _LOGGER.error("Photo AOI '%s' has damaged saved photo assets: %s", source.name, integrity.error)
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    CoreText(
                        QT_TRANSLATE_NOOP("HeadGazeCore", "Photo AOI '{name}' has damaged saved photo assets."),
                        name=source.name,
                    ),
                )
            key = reference.photo_asset.normalized_source_sha256
            mask = decode_mask(reference.mask_rle) > 0
            photo = photos.get(key)
            if photo is None:
                photo = photos[key] = _Photo(
                    source_path=project_dir / reference.metadata["source_image_rel_path"],
                    masks={},
                )
            previous = photo.masks.get(class_index)
            photo.masks[class_index] = mask if previous is None else previous | mask

    images_dir = destination / "images"
    labels_dir = destination / "labels"
    images_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)
    records: dict[str, dict[str, list[int]]] = {}
    for index, photo in enumerate(photos.values()):
        if check_cancelled is not None:
            check_cancelled()
        name = f"p{index:04d}"
        height, width = next(iter(photo.masks.values())).shape
        lines: list[str] = []
        objects = [0] * len(classes)
        for class_index in sorted(photo.masks):
            for outline in mask_components(photo.masks[class_index]):
                coordinates = (outline / np.array([width, height])).reshape(-1)
                lines.append(f"{class_index} " + " ".join(f"{value:.6f}" for value in coordinates))
                objects[class_index] += 1
        shutil.copyfile(photo.source_path, images_dir / f"{name}.png")
        (labels_dir / f"{name}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        records[f"{name}.png"] = {
            "state": [COMPLETE if class_index in photo.masks else UNKNOWN for class_index in range(len(classes))],
            "objects": objects,
        }

    return ExportedDataset(
        image_count=len(photos),
        records=records,
        disjoint_pairs=_disjoint_pairs(classes, aois, photos, assume_no_overlap=assume_no_overlap),
    )


def _disjoint_pairs(
    classes: Sequence[PhotoClassSource],
    aois: Sequence[AoiDefinition],
    photos: dict[str, _Photo],
    *,
    assume_no_overlap: bool,
) -> tuple[tuple[str, str], ...]:
    if not assume_no_overlap:
        return ()
    related = related_pairs(aois)
    pairs: list[tuple[str, str]] = []
    for first, second in itertools.combinations(range(len(classes)), 2):
        first_id, second_id = classes[first].aoi_id, classes[second].aoi_id
        if frozenset((first_id, second_id)) in related:
            continue
        if _masks_overlap(first, second, photos):
            continue
        pairs.append(tuple(sorted((first_id, second_id))))
    return tuple(sorted(pairs))


def _masks_overlap(first: int, second: int, photos: dict[str, _Photo]) -> bool:
    for photo in photos.values():
        if first not in photo.masks or second not in photo.masks:
            continue
        a, b = photo.masks[first], photo.masks[second]
        shared = int(np.count_nonzero(a & b))
        smaller = min(int(np.count_nonzero(a)), int(np.count_nonzero(b)))
        if shared * 100 > _OVERLAP_PERCENT * smaller:
            return True
    return False
