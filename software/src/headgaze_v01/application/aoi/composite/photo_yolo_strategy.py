"""Photo YOLO mapping strategy: pure fixation scoring and the detection pass that feeds it.

The scoring (``score_fixation``) has no torch and no I/O.  ``detect_photo_objects``
runs the detector through an injected object, so tests can use a fake detector.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Collection, Mapping, Optional, Sequence

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.composite.contracts import StrategyFixationEvidence
from headgaze_v01.application.aoi.review_hint import SCORE_FLOOR_REASON_PREFIX
from headgaze_v01.application.aoi.rle import encode_mask
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

PHOTO_MODEL_ASSET_ID = "photo_yolo"
PHOTO_BATCH_SIZE = 8
MASK_THRESHOLD = 0.5
_NO_SAMPLES = "No valid gaze samples"
_NO_READABLE = "No readable video frames"
_NO_HIT = "Gaze was not inside a detected AOI"
_CONTAINS = "Contains the matched AOI"
_AMBIGUOUS = "Several overlapping AOIs reached the cutoff"


@dataclass(frozen=True)
class PhotoHit:
    """One detected mask that contains a gaze point."""

    aoi_id: str
    confidence: float
    object_id: str


@dataclass(frozen=True)
class PhotoSample:
    """A gaze sample in source-video pixels. ``valid`` is gaze_valid and in_bounds."""

    frame_idx: int
    t_us: int
    x: float
    y: float
    valid: bool


HitLookup = Callable[[int, float, float], Sequence[PhotoHit]]


def _ancestors(aoi_id: str, parent_of: Mapping[str, Optional[str]]) -> frozenset[str]:
    found: set[str] = set()
    current = parent_of.get(aoi_id)
    while current and current not in found and current != aoi_id:
        found.add(current)
        current = parent_of.get(current)
    return frozenset(found)


def _pixel_scale(source_size: Optional[tuple[int, int]], frame_size: tuple[int, int]) -> tuple[float, float]:
    """Scale factors from source-video pixels to detector frame pixels (height, width)."""
    if not source_size or source_size[0] <= 0 or source_size[1] <= 0:
        return 1.0, 1.0
    return frame_size[1] / float(source_size[0]), frame_size[0] / float(source_size[1])


def _floor_pixel(
    x: float,
    y: float,
    frame_size: tuple[int, int],
    source_size: Optional[tuple[int, int]],
) -> Optional[tuple[int, int]]:
    """Pixel of a source point in the frame, or None when it lies outside the frame."""
    sx, sy = _pixel_scale(source_size, frame_size)
    px = math.floor(x * sx)
    py = math.floor(y * sy)
    if 0 <= px < frame_size[1] and 0 <= py < frame_size[0]:
        return px, py
    return None


def score_fixation(
    samples: Sequence[PhotoSample],
    *,
    hit_at: HitLookup,
    unreadable_frames: Collection[int],
    parent_of: Mapping[str, Optional[str]],
    cutoff: float,
    fixation_key: tuple[str, str, str, str],
    revision_id: str,
) -> tuple[StrategyFixationEvidence, ...]:
    """Evidence rows of one target fixation for the photo YOLO strategy.

    ``samples`` belong to this fixation only.  Shared frames and samples are
    scored per fixation, so the caller never mixes samples across fixations.
    """
    evidence_base = dict(
        fixation_key=fixation_key,
        strategy_kind="CUSTOM_YOLO_SEG",
        geometry_kind="MASK",
        model_asset_id=PHOTO_MODEL_ASSET_ID,
        model_revision=revision_id,
        analysis_source_id=fixation_key[1],
    )

    def empty(reason: str) -> tuple[StrategyFixationEvidence, ...]:
        return (
            StrategyFixationEvidence(aoi_id="", native_status="NOT_MATCHED", reason=reason, **evidence_base),
        )

    valid = [s for s in samples if s.valid]
    if not valid:
        return empty(_NO_SAMPLES)
    usable = [s for s in valid if s.frame_idx not in unreadable_frames]
    if not usable:
        return empty(_NO_READABLE)

    by_frame: dict[int, list[PhotoSample]] = {}
    for sample in usable:
        by_frame.setdefault(sample.frame_idx, []).append(sample)

    frame_values: dict[str, dict[int, float]] = {}
    hit_objects: dict[str, set[str]] = {}
    for frame_idx, frame_samples in by_frame.items():
        per_aoi_sum: dict[str, float] = {}
        for sample in frame_samples:
            best: dict[str, float] = {}
            for hit in hit_at(frame_idx, sample.x, sample.y):
                best[hit.aoi_id] = max(best.get(hit.aoi_id, 0.0), float(hit.confidence))
                hit_objects.setdefault(hit.aoi_id, set()).add(hit.object_id)
            for aoi_id, conf in best.items():
                per_aoi_sum[aoi_id] = per_aoi_sum.get(aoi_id, 0.0) + conf
        for aoi_id, total in per_aoi_sum.items():
            frame_values.setdefault(aoi_id, {})[frame_idx] = total / len(frame_samples)

    # Frames without hits count in the mean, so the sum runs over every usable frame.
    frame_count = len(by_frame)
    scores = {aoi: sum(values.values()) / frame_count for aoi, values in frame_values.items()}
    ranked = sorted(
        (aoi for aoi, score in scores.items() if score > 0.0),
        key=lambda aoi: (-scores[aoi], aoi),
    )
    if not ranked:
        return empty(_NO_HIT)

    timestamps = [s.t_us for s in usable]
    duration_ms = float(max(timestamps) - min(timestamps)) / 1000.0 if len(usable) > 1 else 10.0

    def margin(aoi_id: str) -> float:
        excluded = _ancestors(aoi_id, parent_of) | {aoi_id}
        for other in ranked:
            if other not in excluded:
                return scores[aoi_id] - scores[other]
        return 1.0

    def evidence(aoi_id: str, status: str, reason: str = "") -> StrategyFixationEvidence:
        frames_hit = frame_values.get(aoi_id, {})
        return StrategyFixationEvidence(
            aoi_id=aoi_id,
            native_status=status,
            native_score=scores[aoi_id],
            native_margin=margin(aoi_id),
            support_frames=len(frames_hit),
            support_time_ms=duration_ms * (float(len(frames_hit)) / max(len(by_frame), 1)),
            candidate_object_ids=tuple(sorted(hit_objects.get(aoi_id, ()))),
            reason=reason,
            raw_class=aoi_id,
            **evidence_base,
        )

    above = [aoi for aoi in ranked if scores[aoi] >= cutoff]
    below = [aoi for aoi in ranked if scores[aoi] < cutoff]
    rows: list[StrategyFixationEvidence] = []
    for aoi in below:
        rows.append(evidence(aoi, "NOT_MATCHED", f"{SCORE_FLOOR_REASON_PREFIX}({scores[aoi]:.3f}<{cutoff:.2f})"))

    if len(above) == 1:
        rows.append(evidence(above[0], "MATCHED"))
    elif len(above) > 1:
        ancestors_of = {aoi: _ancestors(aoi, parent_of) for aoi in above}
        is_chain = all(
            a in ancestors_of[b] or b in ancestors_of[a]
            for i, a in enumerate(above)
            for b in above[i + 1:]
        )
        if is_chain:
            deepest = max(above, key=lambda aoi: (len(ancestors_of[aoi]), aoi))
            for aoi in above:
                if aoi == deepest:
                    rows.append(evidence(aoi, "MATCHED"))
                else:
                    rows.append(evidence(aoi, "NOT_MATCHED", _CONTAINS))
        else:
            for aoi in above:
                rows.append(evidence(aoi, "AMBIGUOUS", _AMBIGUOUS))

    # Keep the output in the same order as the scores (best first).
    order = {aoi: rank for rank, aoi in enumerate(ranked)}
    rows.sort(key=lambda row: order[row.aoi_id])
    return tuple(rows)


# ---------------------------------------------------------------- detection pass


@dataclass(frozen=True)
class PhotoObject:
    """One in-scope detection in one frame. ``mask`` is set only when a gaze point hits it."""

    object_id: str
    frame_idx: int
    aoi_id: str
    class_id: int
    confidence: float
    bbox_xyxy: Optional[tuple[float, float, float, float]]
    mask_rle: Optional[str] = None
    # Raw mask array, kept only by the preview (keep_all_masks); mapping keeps the RLE string only.
    mask: Optional[np.ndarray] = None


@dataclass
class PhotoDetections:
    """Detections of one photo-YOLO pass, indexed for point lookups."""

    revision_id: str
    source_size: Optional[tuple[int, int]]
    frame_sizes: dict[int, tuple[int, int]] = field(default_factory=dict)
    unreadable_frames: set[int] = field(default_factory=set)
    objects_by_frame: dict[int, list[PhotoObject]] = field(default_factory=dict)
    # frame -> frame pixel -> indices into objects_by_frame[frame]
    hits_by_frame: dict[int, dict[tuple[int, int], tuple[int, ...]]] = field(default_factory=dict)

    def hits_at(self, frame_idx: int, x: float, y: float) -> tuple[PhotoHit, ...]:
        """Masks that contain a source-video point of ``frame_idx``. Points on the frame edge are included."""
        size = self.frame_sizes.get(frame_idx)
        if size is None:
            return ()
        pixel = _floor_pixel(x, y, size, self.source_size)
        if pixel is None:
            return ()
        objects = self.objects_by_frame.get(frame_idx, [])
        return tuple(
            PhotoHit(aoi_id=objects[i].aoi_id, confidence=objects[i].confidence, object_id=objects[i].object_id)
            for i in self.hits_by_frame.get(frame_idx, {}).get(pixel, ())
        )


def _as_numpy(value: Any) -> np.ndarray:
    if hasattr(value, "detach"):
        value = value.detach()
    if hasattr(value, "cpu"):
        value = value.cpu()
    if hasattr(value, "numpy"):
        value = value.numpy()
    return np.asarray(value)


def _index_values(data: Any, values: Sequence[int]) -> Any:
    """Index for ``data``: an int64 tensor on data's device for tensors, else numpy.

    The index is never created through ``data``'s dtype: Ultralytics returns uint8 masks,
    and a uint8 conversion of coordinates above 255 overflows.
    """
    if type(data).__module__.split(".")[0] == "torch":
        import torch  # only reached with a tensor, so torch is already loaded

        return torch.as_tensor(np.asarray(list(values), dtype=np.int64), device=data.device)
    return np.asarray(list(values), dtype=np.intp)


def _frame_detections(
    frame_idx: int,
    result: Any,
    *,
    frame_size: tuple[int, int],
    class_to_aoi: Mapping[int, str],
    points: Sequence[tuple[float, float]],
    detections: PhotoDetections,
    keep_all_masks: bool = False,
) -> None:
    """Record the in-scope detections of one frame and index the points that they contain."""
    boxes = getattr(result, "boxes", None)
    masks = getattr(result, "masks", None)
    if boxes is None or masks is None or masks.data is None:
        return
    data = masks.data
    shape = tuple(int(v) for v in data.shape[1:])
    if shape != tuple(frame_size):
        raise HeadGazeError(
            ErrorCode.INTERNAL_ERROR,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO masks do not match the frame size.")),
        )
    classes = _as_numpy(boxes.cls).astype(int).tolist()
    confidences = _as_numpy(boxes.conf).astype(float).tolist()
    xyxy = _as_numpy(boxes.xyxy).astype(float).tolist()
    if not classes:
        return

    in_scope = [i for i, cls in enumerate(classes) if int(cls) in class_to_aoi]
    if not in_scope:
        return
    objects: list[PhotoObject] = []
    row_of_mask: dict[int, int] = {}
    for mask_idx in in_scope:
        row_of_mask[mask_idx] = len(objects)
        cls = int(classes[mask_idx])
        objects.append(
            PhotoObject(
                object_id=f"photo:{detections.revision_id}:{frame_idx}:{len(objects)}",
                frame_idx=frame_idx,
                aoi_id=class_to_aoi[cls],
                class_id=cls,
                confidence=float(confidences[mask_idx]),
                bbox_xyxy=tuple(xyxy[mask_idx]) if xyxy else None,
            )
        )

    pixels = [p for p in (_floor_pixel(x, y, frame_size, detections.source_size) for x, y in points) if p]
    hits_map: dict[tuple[int, int], list[int]] = {}
    inside_np = np.zeros((int(data.shape[0]), 0), dtype=bool)
    if pixels:
        ys = [p[1] for p in pixels]
        xs = [p[0] for p in pixels]
        inside = data[:, _index_values(data, ys), _index_values(data, xs)] > MASK_THRESHOLD
        inside_np = _as_numpy(inside)
        allowed = np.zeros(inside_np.shape[0], dtype=bool)
        allowed[in_scope] = True
        inside_np = inside_np & allowed[:, None]
    hit_rows = np.flatnonzero(inside_np.any(axis=1)).tolist() if pixels else []
    # Only masks with a hit leave the device, unless the caller asks for every mask (preview).
    copy_rows = in_scope if keep_all_masks else hit_rows
    for mask_idx in copy_rows:
        copied = _as_numpy(data[mask_idx] > MASK_THRESHOLD).astype(bool)
        objects[row_of_mask[mask_idx]] = _with_mask(objects[row_of_mask[mask_idx]], copied, keep_all_masks)
    for col, pixel in enumerate(pixels):
        for row in np.flatnonzero(inside_np[:, col]).tolist():
            hits_map.setdefault(pixel, []).append(row_of_mask[row])

    detections.objects_by_frame[frame_idx] = objects
    detections.hits_by_frame[frame_idx] = {pixel: tuple(sorted(set(idx))) for pixel, idx in hits_map.items()}


def _with_mask(obj: PhotoObject, mask: np.ndarray, keep_array: bool) -> PhotoObject:
    """Attach the hit mask: its RLE always, the raw array only for the preview."""
    return replace(
        obj,
        mask_rle=encode_mask(mask),
        mask=mask if keep_array else None,
    )


def detect_photo_objects(
    *,
    frame_indices: Sequence[int],
    frame_fetcher: Callable[[int], Any],
    detector: Any,
    revision_id: str,
    class_to_aoi: Mapping[int, str],
    points_by_frame: Mapping[int, Sequence[tuple[float, float]]],
    source_size: Optional[tuple[int, int]],
    batch_size: int = PHOTO_BATCH_SIZE,
    cancellation_check: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    keep_all_masks: bool = False,
) -> PhotoDetections:
    """Read frames, run the detector in batches and index the in-scope detections.

    Unreadable frames (``frame_fetcher.last_read_ok`` is False) are never sent to the
    detector and are listed in ``unreadable_frames``.  ``points_by_frame`` holds the
    raw gaze points per frame in source-video pixels.
    """
    detections = PhotoDetections(revision_id=revision_id, source_size=source_size)
    total = len(frame_indices)
    done = 0
    for start in range(0, total, batch_size):
        if cancellation_check is not None and cancellation_check():
            raise HeadGazeError(ErrorCode.JOB_CANCELLED, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Mapping was cancelled.")))
        chunk = list(frame_indices[start:start + batch_size])
        frames: list[tuple[int, Any]] = []
        for frame_idx in chunk:
            frame = frame_fetcher(frame_idx)
            if getattr(frame_fetcher, "last_read_ok", True) is False or frame is None:
                detections.unreadable_frames.add(frame_idx)
                continue
            detections.frame_sizes[frame_idx] = (int(frame.shape[0]), int(frame.shape[1]))
            frames.append((frame_idx, frame))
        if frames:
            results = detector.predict([frame for _, frame in frames])
            if len(results) != len(frames):
                raise HeadGazeError(
                    ErrorCode.INTERNAL_ERROR,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO returned a different number of results.")),
                )
            for (frame_idx, _), result in zip(frames, results):
                _frame_detections(
                    frame_idx,
                    result,
                    frame_size=detections.frame_sizes[frame_idx],
                    class_to_aoi=class_to_aoi,
                    points=points_by_frame.get(frame_idx, ()),
                    detections=detections,
                    keep_all_masks=keep_all_masks,
                )
        done += len(chunk)
        if progress is not None:
            progress(done, total)
    if len(detections.unreadable_frames) == total and total > 0:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No requested video frame could be read for the photo model.")),
            recoverable=True,
        )
    return detections
