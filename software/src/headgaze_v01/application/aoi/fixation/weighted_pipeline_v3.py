"""Model execution helpers for the stable YOLO V3 fixation pipeline.

The source-boundary loader supplies each candidate as ``(candidate, roi_meta,
roi_image)``. ``candidate`` exposes ``frame_index`` and ``rank``; ``roi_meta``
exposes ``local_gaze_x`` and ``local_gaze_y`` in the resized working ROI's
coordinates; and ``roi_image`` is an RGB uint8 image in that same coordinate
space (the stable loader caps the long side at 960 px). This module does not
decode video, resolve sources, write artifacts, or import Test_Mapping.

All per-run decisions use the explicit ``WeightedMappingV3Config`` and
``WeightedMappingV3Runtime`` supplied by the caller. It emits mapping-shaped
hypotheses so application services can serialize and adapt them without
depending on the Test_Mapping dataclasses.
"""
from __future__ import annotations

import time
from contextlib import nullcontext
from collections import defaultdict
from math import hypot
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np

from headgaze_v01.application.aoi.fixation.contracts import WeightedMappingV3Config
from headgaze_v01.application.aoi.fixation.custom_yolo_provider import rgb_to_yolo_input
from headgaze_v01.application.aoi.fixation.weighted_core_v3 import (
    ContinuousSaliencyField,
    _signed_mask_distance_v3,
    audit_library_identity,
    build_candidate_evidence_route,
    derive_saliency_weighted_geometry,
    evaluate_saliency_weighted_matches,
    generate_focus_view,
    geometry_labels,
    normalize_retrieval_evidence,
    plan_bounded_deferred_rescue,
    should_escalate_geometry_to_context,
)
from headgaze_v01.application.aoi.fixation.weighted_runtime_v3 import (
    WeightedMappingV3Runtime,
    _image_to_lightglue_tensor,
)
from headgaze_v01.application.cuda_memory_policy import CudaMemoryPlan
from headgaze_v01.infrastructure.cuda_memory import is_cuda_oom, release_cuda_temporaries


LIGHTGLUE_REPROJECTION_THRESHOLD = 4.0
CONTEXT_PADDING_RATIO = 0.20


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _frame_index(candidate: Any) -> int:
    value = _field(candidate, "frame_index")
    if value is None:
        raise ValueError("candidate must expose frame_index")
    return int(value)


def _candidate_rank(candidate: Any) -> int:
    return int(_field(candidate, "rank", 0))


def _roi_gaze(roi_meta: Any) -> tuple[float, float]:
    x = _field(roi_meta, "local_gaze_x")
    y = _field(roi_meta, "local_gaze_y")
    if x is None or y is None:
        raise ValueError("roi_meta must expose local_gaze_x and local_gaze_y")
    return float(x), float(y)


def _notify_progress(
    progress: Any | None,
    label: str,
    fixation_id: str,
    completed: int,
    total: int,
) -> None:
    if progress is not None:
        complete = getattr(progress, "complete_unit", None)
        if callable(complete):
            complete(label, fixation_id, completed=completed, total=total)


def _gaussian_gaze_probability_map(
    roi_shape: tuple[int, int], gaze_xy: tuple[float, float], sigma_px: float
) -> np.ndarray:
    height, width = roi_shape
    gx, gy = gaze_xy
    ys = np.arange(height, dtype=np.float32)[:, None]
    xs = np.arange(width, dtype=np.float32)[None, :]
    dist_sq = (xs - gx) ** 2 + (ys - gy) ** 2
    result = np.exp(-0.5 * dist_sq / max(float(sigma_px) ** 2, 1e-6))
    total = float(result.sum())
    return result / total if total > 0.0 else result


def _build_gaze_core_mask(
    roi_shape: tuple[int, int], gaze_xy: tuple[float, float], radius_px: float
) -> np.ndarray:
    height, width = roi_shape
    gx, gy = (int(round(float(value))) for value in gaze_xy)
    radius = max(1, int(round(float(radius_px))))
    mask = np.zeros((height, width), dtype=np.uint8)
    cv2.circle(mask, (gx, gy), radius, 1, -1)
    return mask > 0


def _padded_bbox(
    bbox_xywh: Sequence[int], roi_shape: tuple[int, int], padding_ratio: float
) -> tuple[int, int, int, int]:
    roi_h, roi_w = roi_shape
    x, y, width, height = (int(value) for value in bbox_xywh)
    pad_x = int(round(width * padding_ratio))
    pad_y = int(round(height * padding_ratio))
    x0 = max(0, x - pad_x)
    y0 = max(0, y - pad_y)
    x1 = min(roi_w, x + width + pad_x)
    y1 = min(roi_h, y + height + pad_y)
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


def _mask_iou(mask: np.ndarray, other: np.ndarray) -> float:
    intersection = int(np.logical_and(mask, other).sum())
    union = int(np.logical_or(mask, other).sum())
    return float(intersection / union) if union else 0.0


def _mask_array(value: Any, shape: tuple[int, int], runtime: WeightedMappingV3Runtime) -> np.ndarray:
    """Resize YOLO masks with Torch bilinear interpolation, as the stable path does."""
    if hasattr(value, "unsqueeze"):
        if tuple(value.shape[-2:]) != tuple(shape):
            interpolate = runtime.torch.nn.functional.interpolate
            value = interpolate(
                value.unsqueeze(1).float(),
                size=shape,
                mode="bilinear",
                align_corners=False,
            ).squeeze(1)
        return (value > 0.5).detach().cpu().numpy().astype(bool, copy=False)

    arrays = np.asarray(value)
    if arrays.ndim == 2:
        arrays = arrays[None, ...]
    if arrays.ndim != 3:
        raise ValueError(f"YOLO masks must have [N,H,W] shape, got {arrays.shape}")
    output = []
    for mask in arrays:
        if mask.shape != shape:
            mask = cv2.resize(
                np.asarray(mask, dtype=np.float32),
                (shape[1], shape[0]),
                interpolation=cv2.INTER_LINEAR,
            )
        output.append(np.asarray(mask) > 0.5)
    return np.asarray(output, dtype=bool)


def _tensor_item(value: Any) -> Any:
    item = getattr(value, "item", None)
    return item() if callable(item) else value


def _tensor_list(value: Any) -> list[float]:
    cpu = getattr(value, "cpu", None)
    if callable(cpu):
        value = cpu()
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        return list(tolist())
    return list(value)


def _region_record(
    *,
    region_id: str,
    proposal_source: str,
    prompt_type: str,
    frame_index: int,
    mask: np.ndarray,
    bbox: tuple[int, int, int, int],
    mask_area_px: int,
    roi_shape: tuple[int, int],
    centroid_xy_norm: tuple[float, float],
    gaze_inside: bool,
    signed_distance_px: float,
    signed_distance_norm: float,
    gaze_mass: float,
    core_coverage: float,
    object_core: float,
    core_iou: float,
    gaze_xy: tuple[float, float],
    aspect_ratio: float,
    object_id: int,
) -> dict[str, Any]:
    height, width = roi_shape
    x, y, box_w, box_h = bbox
    area_ratio = float(mask_area_px / max(1, height * width))
    return {
        "region_id": region_id,
        "source_proposal_id": region_id,
        "proposal_source": proposal_source,
        "prompt_type": prompt_type,
        "frame_index": frame_index,
        "mask": mask,
        "bbox": bbox,
        "mask_area_px": mask_area_px,
        "mask_area_ratio": area_ratio,
        "bbox_area_ratio": float((box_w * box_h) / max(1, height * width)),
        "centroid_x_norm": centroid_xy_norm[0],
        "centroid_y_norm": centroid_xy_norm[1],
        "gaze_inside_mask": gaze_inside,
        "signed_mask_distance_norm": signed_distance_norm,
        "signed_mask_distance_px": signed_distance_px,
        "gaze_mask_mass": gaze_mass,
        "core_coverage_ratio": core_coverage,
        "object_core_ratio": object_core,
        "core_iou": core_iou,
        "existing_phase4_parent_id": None,
        "existing_phase4_child_ids": [],
        "near_duplicate_cluster_id": None,
        "geometric_overlap_ids": [],
        "geometric_containment_ids": [],
        "roi_shape": roi_shape,
        "gaze_xy": gaze_xy,
        "aspect_ratio": aspect_ratio,
        "object_id": object_id,
    }


DEFAULT_YOLO_BATCH_SIZE = 8


def _validated_roi_rgb(roi_image: Any) -> np.ndarray:
    image = np.asarray(roi_image)
    if image.ndim != 3 or image.shape[2] < 3 or not image.shape[0] or not image.shape[1]:
        raise ValueError("roi_image must be a non-empty HxWxRGB image")
    return image[..., :3]


def _predict_yolo_chunk(
    yolo: Any,
    yolo_inputs: Sequence[np.ndarray],
    *,
    conf: float,
    device: str,
) -> list[list[Any]]:
    """Run YOLO over a chunk of ROIs and return one ``predict`` row list per ROI.

    A batched call is used when the model returns exactly one result per input.
    Models that only accept a single ndarray (rejecting a list with TypeError or
    AttributeError) or return a different number of results fall back to one
    call per ROI, which is the legacy behaviour.
    """
    predict_kwargs = {"conf": conf, "device": device, "verbose": False}
    try:
        batch_results = list(yolo.predict(list(yolo_inputs), **predict_kwargs))
    except (TypeError, AttributeError):
        batch_results = None
    if batch_results is not None and len(batch_results) == len(yolo_inputs):
        return [[result] for result in batch_results]
    return [yolo.predict(image, **predict_kwargs) for image in yolo_inputs]


def run_phase3_yolo_proposals(
    rois: Sequence[tuple[Any, Any, np.ndarray]],
    runtime: WeightedMappingV3Runtime,
    config: WeightedMappingV3Config,
    progress_callback: Callable[[int, int, int], Any] | None = None,
    custom_yolo_provider: Any | None = None,
    custom_yolo_targets: Sequence[Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run stable YOLO-seg proposals and gaze-conditioned SAM fallback on ROIs."""
    phase4_results: list[dict[str, Any]] = []
    stats = {"yolo_detection_count": 0, "sam_fallback_count": 0, "total_proposals": 0}
    roi_list = list(rois)
    yolo_batch_size = max(1, int(getattr(config, "yolo_batch_size", DEFAULT_YOLO_BATCH_SIZE)))
    yolo_rows_by_roi: dict[int, list[Any]] = {}

    for completed, (candidate, roi_meta, roi_image) in enumerate(roi_list, start=1):
        image = _validated_roi_rgb(roi_image)
        height, width = image.shape[:2]
        frame = _frame_index(candidate)
        gx, gy = _roi_gaze(roi_meta)
        roi_diag = float(hypot(width, height))
        core_radius_px = config.saliency_core_radius_ratio * roi_diag
        gmap = _gaussian_gaze_probability_map((height, width), (gx, gy), core_radius_px)
        core_disk = _build_gaze_core_mask((height, width), (gx, gy), core_radius_px)
        saliency = ContinuousSaliencyField((height, width), (gx, gy), config)
        focus_roi_image = generate_focus_view(image, saliency, config)

        roi_index = completed - 1
        if roi_index not in yolo_rows_by_roi:
            if runtime.yolo is None:
                raise RuntimeError("YOLO model is not initialized in the V3 runtime")
            chunk = roi_list[roi_index : roi_index + yolo_batch_size]
            chunk_inputs = [rgb_to_yolo_input(_validated_roi_rgb(item[2])) for item in chunk]
            chunk_rows = _predict_yolo_chunk(
                runtime.yolo,
                chunk_inputs,
                conf=config.conf_threshold,
                device=str(runtime.device),
            )
            for offset, rows in enumerate(chunk_rows):
                yolo_rows_by_roi[roi_index + offset] = rows
        prediction_rows = yolo_rows_by_roi.pop(roi_index)
        if not prediction_rows:
            raise RuntimeError("YOLO predict returned no result for an ROI")
        prediction = prediction_rows[0]
        masks = _field(prediction, "masks")
        has_masks = masks is not None and len(masks) > 0
        resized_masks = _mask_array(_field(masks, "data"), (height, width), runtime) if has_masks else None
        boxes = _field(prediction, "boxes")
        detection_count = len(boxes) if boxes is not None else 0
        stats["yolo_detection_count"] += detection_count
        names = _field(prediction, "names", {}) or {}
        closest_gaze_dist = float("inf")
        raw_proposals: list[dict[str, Any]] = []

        for index in range(detection_count):
            class_id = int(_tensor_item(boxes.cls[index]))
            class_name = names.get(class_id, f"cls_{class_id}") if isinstance(names, Mapping) else (
                names[class_id] if class_id < len(names) else f"cls_{class_id}"
            )
            confidence = float(_tensor_item(boxes.conf[index]))
            x1, y1, x2, y2 = (int(value) for value in _tensor_list(boxes.xyxy[index]))
            x0 = max(0, min(width - 1, x1))
            y0 = max(0, min(height - 1, y1))
            right = max(x0 + 1, min(width, x2))
            bottom = max(y0 + 1, min(height, y2))
            box_w, box_h = right - x0, bottom - y0

            if resized_masks is not None and index < len(resized_masks):
                mask = resized_masks[index].copy()
                area = int(mask.sum())
                if area <= 0:
                    mask = np.zeros((height, width), dtype=bool)
                    mask[y0:bottom, x0:right] = True
                    area = box_w * box_h
            else:
                mask = np.zeros((height, width), dtype=bool)
                mask[y0:bottom, x0:right] = True
                area = box_w * box_h

            proposal_id = f"Y{index:02d}"
            signed_distance, _, _ = _signed_mask_distance_v3((gx, gy), mask, (x0, y0, box_w, box_h))
            closest_gaze_dist = min(closest_gaze_dist, abs(signed_distance) / max(1.0, roi_diag))
            mask_valid = bool(resized_masks is not None and index < len(resized_masks) and int(resized_masks[index].sum()) > 0)
            geometry_kind = "POLYGON_SEGMENTATION" if mask_valid else "BBOX_FALLBACK"
            offset_x = int(getattr(roi_meta, "bbox_x0", 0))
            offset_y = int(getattr(roi_meta, "bbox_y0", 0))
            raw_proposals.append(
                {
                    "proposal_id": proposal_id,
                    "source_proposal_id": proposal_id,
                    "proposal_source": "YOLO_SEG",
                    "prompt_type": "YOLO",
                    "mask": mask,
                    "bbox": [x0, y0, box_w, box_h],
                    "scene_bbox": [offset_x + x0, offset_y + y0, box_w, box_h],
                    "area_px": area,
                    "class_name": class_name,
                    "confidence": confidence,
                    "mask_valid": mask_valid,
                    "geometry_kind": geometry_kind,
                }
            )

        if custom_yolo_provider is not None and custom_yolo_targets:
            custom_props = custom_yolo_provider.predict_roi_proposals(
                image=image,
                roi_meta=roi_meta,
                targets=custom_yolo_targets,
            )
            for custom_prop in custom_props:
                cx0, cy0, cbw, cbh = custom_prop["bbox"]
                cmask = custom_prop["mask"]
                signed_distance, _, _ = _signed_mask_distance_v3((gx, gy), cmask, (cx0, cy0, cbw, cbh))
                closest_gaze_dist = min(closest_gaze_dist, abs(signed_distance) / max(1.0, roi_diag))
                raw_proposals.append(custom_prop)
                stats["custom_yolo_detection_count"] = stats.get("custom_yolo_detection_count", 0) + 1

        need_sam = bool(
            config.enable_sam_fallback
            and (not raw_proposals or closest_gaze_dist > config.gaze_fallback_distance_ratio)
        )
        if need_sam:
            plan = getattr(runtime, "memory_plan", None)
            residency = getattr(runtime, "component_residency", {})
            sam_allowed = (
                (plan.sam_fallback_allowed if plan is not None else True)
                and (
                    not isinstance(residency, Mapping)
                    or residency.get("sam2") not in {"skip_low_vram", "unloaded_after_oom", "skipped_after_oom"}
                )
            )
            if not sam_allowed:
                stats["sam_fallback_skipped_low_vram"] = int(stats.get("sam_fallback_skipped_low_vram", 0)) + 1
            else:
                stats["sam_fallback_count"] += 1
                predictor = runtime.get_sam_predictor()
                predictor.set_image(image)
                masks_sam, scores_sam, _ = predictor.predict(
                    point_coords=np.asarray([[gx, gy]], dtype=np.float32),
                    point_labels=np.asarray([1], dtype=np.int32),
                    multimask_output=True,
                )
                best_index = int(np.argmax(scores_sam))
                mask = np.asarray(masks_sam[best_index], dtype=bool)
                area = int(mask.sum())
                if area > 0:
                    ys, xs = np.where(mask)
                    x0, y0 = int(xs.min()), int(ys.min())
                    x1, y1 = int(xs.max()) + 1, int(ys.max()) + 1
                    proposal_id = f"GM{len(raw_proposals):02d}"
                    raw_proposals.append(
                        {
                            "proposal_id": proposal_id,
                            "source_proposal_id": proposal_id,
                            "proposal_source": "GAZE_CONDITIONED_POINT",
                            "prompt_type": "POINT",
                            "mask": mask,
                            "bbox": [x0, y0, x1 - x0, y1 - y0],
                            "scene_bbox": [
                                int(getattr(roi_meta, "bbox_x0", 0)) + x0,
                                int(getattr(roi_meta, "bbox_y0", 0)) + y0,
                                x1 - x0,
                                y1 - y0,
                            ],
                            "area_px": area,
                            "class_name": "unknown",
                            "confidence": float(scores_sam[best_index]),
                            "mask_valid": True,
                            "geometry_kind": "POLYGON_SEGMENTATION",
                        }
                    )

        hypotheses: list[dict[str, Any]] = []
        for object_id, proposal in enumerate(raw_proposals):
            mask = np.asarray(proposal["mask"], dtype=bool)
            area = int(proposal["area_px"])
            bx, by, bw, bh = (int(value) for value in proposal["bbox"])
            proposal_id = str(proposal["proposal_id"])
            x0 = max(0, min(width - 1, bx))
            y0 = max(0, min(height - 1, by))
            x1 = max(x0 + 1, min(width, bx + bw))
            y1 = max(y0 + 1, min(height, by + bh))
            actual_w, actual_h = x1 - x0, y1 - y0

            coords = np.argwhere(mask)
            if len(coords):
                cy_px, cx_px = coords.mean(axis=0)
                cx_norm, cy_norm = float(cx_px / width), float(cy_px / height)
            else:
                cx_norm = float((bx + bw / 2) / width)
                cy_norm = float((by + bh / 2) / height)

            signed_distance, boundary_distance, inside = _signed_mask_distance_v3(
                (gx, gy), mask, (bx, by, bw, bh)
            )
            signed_norm = float(signed_distance / roi_diag)
            gaze_mass = float(gmap[mask].sum()) if area > 0 else 0.0
            core_coverage = float((mask & core_disk).sum() / max(1, int(core_disk.sum())))
            object_core = float((mask & core_disk).sum() / max(1, area))
            core_iou = _mask_iou(mask, core_disk)

            bbox_crop = image[y0:y1, x0:x1].copy()
            mask_crop = bbox_crop.copy()
            local_mask = mask[y0:y1, x0:x1]
            mask_crop[~local_mask] = 0
            ctx_x, ctx_y, ctx_w, ctx_h = _padded_bbox(
                (x0, y0, actual_w, actual_h), (height, width), CONTEXT_PADDING_RATIO
            )
            context_crop = image[ctx_y : ctx_y + ctx_h, ctx_x : ctx_x + ctx_w].copy()
            aspect_ratio = round(max(actual_w, actual_h) / max(1, min(actual_w, actual_h)), 2)
            saliency_stats = saliency.compute_mask_saliency_stats(
                mask, (x0, y0, actual_w, actual_h)
            )
            record = _region_record(
                region_id=proposal_id,
                proposal_source=str(proposal["proposal_source"]),
                prompt_type=str(proposal["prompt_type"]),
                frame_index=frame,
                mask=mask,
                bbox=(x0, y0, actual_w, actual_h),
                mask_area_px=area,
                roi_shape=(height, width),
                centroid_xy_norm=(round(cx_norm, 4), round(cy_norm, 4)),
                gaze_inside=inside,
                signed_distance_px=round(signed_distance, 2),
                signed_distance_norm=round(signed_norm, 4),
                gaze_mass=round(gaze_mass, 4),
                core_coverage=round(core_coverage, 4),
                object_core=round(object_core, 4),
                core_iou=round(core_iou, 4),
                gaze_xy=(gx, gy),
                aspect_ratio=aspect_ratio,
                object_id=object_id,
            )
            area_ratio = float(area / max(1, height * width))
            bbox_ratio = float((actual_w * actual_h) / max(1, height * width))
            hypotheses.append(
                {
                    "object_id": object_id,
                    "region_id": proposal_id,
                    "source_proposal_id": proposal_id,
                    "proposal_source": proposal["proposal_source"],
                    "prompt_type": proposal["prompt_type"],
                    "group_id": object_id,
                    "member_mask_ids": [proposal_id],
                    "group_size": 1,
                    "near_duplicate_cluster_id": None,
                    "mask": mask,
                    "raw_representative_mask": mask,
                    "refined_mask": mask,
                    "raw_bbox": [x0, y0, actual_w, actual_h],
                    "refined_bbox": [x0, y0, actual_w, actual_h],
                    "bbox": [x0, y0, actual_w, actual_h],
                    "group_bbox": [x0, y0, x1, y1],
                    "padded_group_bbox": [ctx_x, ctx_y, ctx_x + ctx_w, ctx_y + ctx_h],
                    "mask_crop": mask_crop,
                    "bbox_crop": bbox_crop,
                    "context_crop": context_crop,
                    "focus_bbox_crop": focus_roi_image[y0 : y0 + actual_h, x0 : x0 + actual_w],
                    "focus_context_crop": focus_roi_image[ctx_y : ctx_y + ctx_h, ctx_x : ctx_x + ctx_w],
                    "saliency_stats": saliency_stats,
                    "peak_saliency": saliency_stats["peak_saliency"],
                    "mean_saliency": saliency_stats["mean_saliency"],
                    "mask_area_px": area,
                    "refined_area": area,
                    "raw_area_ratio": area_ratio,
                    "refined_area_ratio": area_ratio,
                    "mask_area_ratio": area_ratio,
                    "bbox_area_ratio": bbox_ratio,
                    "aspect_ratio": aspect_ratio,
                    "structure_status": "PASS",
                    "refinement_status": "PASS",
                    "context_bbox": [ctx_x, ctx_y, ctx_x + ctx_w, ctx_y + ctx_h],
                    "gaze_inside_mask": inside,
                    "signed_mask_distance_px": round(signed_distance, 2),
                    "signed_mask_distance_norm": round(signed_norm, 4),
                    "gaze_mask_mass": round(gaze_mass, 4),
                    "core_coverage_ratio": round(core_coverage, 4),
                    "object_core_ratio": round(object_core, 4),
                    "core_iou": round(core_iou, 4),
                    "geometric_overlap_ids": [],
                    "geometric_containment_ids": [],
                    "centroid_x_norm": round(cx_norm, 4),
                    "centroid_y_norm": round(cy_norm, 4),
                    "record": record,
                    "mask_valid": proposal.get("mask_valid", True),
                    "geometry_kind": proposal.get("geometry_kind", "POLYGON_SEGMENTATION"),
                    "target_aoi_id": proposal.get("target_aoi_id"),
                    "model_revision_id": proposal.get("model_revision_id"),
                    "model_sha256": proposal.get("model_sha256"),
                    "scene_bbox": proposal.get("scene_bbox"),
                    "yolo_class_name": proposal.get("class_name"),
                    "yolo_confidence": proposal.get("confidence"),
                }
            )

        stats["total_proposals"] += len(hypotheses)
        phase4_results.append(
            {
                "candidate": candidate,
                "roi_meta": roi_meta,
                "roi_image": image,
                "focus_roi_image": focus_roi_image,
                "saliency_field": saliency,
                "phase3_mask_count": len(hypotheses),
                "phase3G_proposal_count": 0,
                "deduped_masks": [hypothesis["refined_mask"] for hypothesis in hypotheses],
                "groups": [],
                "hypotheses": hypotheses,
            }
        )
        if progress_callback is not None:
            progress_callback(completed, len(rois), frame)

    return phase4_results, stats


# Minimum ring pixel count; smaller rings are dropped instead of producing
# degenerate crops.  The core ring is always kept, shrinking to a small
# gaze-centered box when the fixation sits at an ROI edge.
_SALIENCY_RING_MIN_AREA_PX = 32
_SALIENCY_CORE_MIN_SIDE_PX = 12
_SALIENCY_RING_DEFS = (
    ("CORE", 0.0, 1.0),
    ("MID", 1.0, 2.0),
    ("OUTER", 2.0, float("inf")),
)


def _saliency_ring_masks(
    dist_px: np.ndarray,
    core_radius_px: float,
) -> list[tuple[str, np.ndarray, float, float]]:
    """Build gaze-centered concentric rings with decaying weight.

    Returns ``(name, mask, ring_radius)`` tuples ordered from the fixation
    core outward; ``weight`` decays with ring radius by the underlying
    Gaussian saliency so the gaze center always carries the highest weight.
    """
    rings: list[tuple[str, np.ndarray, float, float]] = []
    for name, r_lo, r_hi in _SALIENCY_RING_DEFS:
        inner = dist_px > core_radius_px * r_lo if r_lo > 0 else np.ones_like(dist_px, dtype=bool)
        outer = dist_px <= core_radius_px * r_hi if np.isfinite(r_hi) else np.ones_like(dist_px, dtype=bool)
        mask = inner & outer
        if not mask.any():
            continue
        ring_radius = core_radius_px * (r_hi if np.isfinite(r_hi) else max(r_lo + 1.0, 3.0))
        ring_weight = float(np.exp(-0.5 * (ring_radius / max(core_radius_px, 1.0)) ** 2))
        rings.append((name, mask, ring_radius, ring_weight))
    return rings


def run_saliency_proposals(
    rois: Sequence[tuple[Any, Any, np.ndarray]],
    config: WeightedMappingV3Config,
    progress_callback: Callable[[int, int, int], Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Historical Frame-AOI candidate generation: gaze-centered saliency rings.

    No detector model is involved.  Each ROI yields concentric ring
    hypotheses whose weight decays outward from the fixation point; the rings
    feed the same DINO retrieval and LightGlue matching stages that YOLO
    proposals would, so downstream scoring is unchanged.
    """
    phase4_results: list[dict[str, Any]] = []
    stats: dict[str, Any] = {
        "yolo_detection_count": 0,
        "sam_fallback_count": 0,
        "total_proposals": 0,
        "reference_candidate_mode": "saliency",
    }

    for completed, (candidate, roi_meta, roi_image) in enumerate(rois, start=1):
        image = np.asarray(roi_image)
        if image.ndim != 3 or image.shape[2] < 3 or not image.shape[0] or not image.shape[1]:
            raise ValueError("roi_image must be a non-empty HxWxRGB image")
        image = image[..., :3]
        height, width = image.shape[:2]
        frame = _frame_index(candidate)
        gx, gy = _roi_gaze(roi_meta)
        roi_diag = float(hypot(width, height))
        saliency = ContinuousSaliencyField((height, width), (gx, gy), config)
        focus_roi_image = generate_focus_view(image, saliency, config)

        rings = _saliency_ring_masks(saliency.dist_px, saliency.core_radius_px)
        # Guarantee a core candidate even when the gaze sits at an ROI edge
        # and the Gaussian core collapses below the usable size.
        if not rings or int(rings[0][1].sum()) < _SALIENCY_RING_MIN_AREA_PX:
            core_half = max(
                _SALIENCY_CORE_MIN_SIDE_PX / 2.0,
                float(saliency.core_radius_px),
            )
            cx0 = int(max(0, min(width - 1, gx - core_half)))
            cx1 = int(max(cx0 + 1, min(width, gx + core_half)))
            cy0 = int(max(0, min(height - 1, gy - core_half)))
            cy1 = int(max(cy0 + 1, min(height, gy + core_half)))
            core_mask = np.zeros((height, width), dtype=bool)
            core_mask[cy0:cy1, cx0:cx1] = True
            rings = [("CORE", core_mask, core_half, 1.0)] + [
                (name, mask, radius, weight) for name, mask, radius, weight in rings[1:]
            ]

        hypotheses: list[dict[str, Any]] = []
        for object_id, (ring_name, mask, ring_radius, ring_weight) in enumerate(rings):
            if int(mask.sum()) < _SALIENCY_RING_MIN_AREA_PX and ring_name != "CORE":
                continue
            coords = np.argwhere(mask)
            ys, xs = coords[:, 0], coords[:, 1]
            x0, y0 = int(xs.min()), int(ys.min())
            x1, y1 = int(xs.max()) + 1, int(ys.max()) + 1
            actual_w, actual_h = x1 - x0, y1 - y0
            area = int(mask.sum())
            proposal_id = f"S{object_id:02d}_{ring_name}"

            cx_norm = float((x0 + actual_w / 2) / width)
            cy_norm = float((y0 + actual_h / 2) / height)
            signed_distance, _boundary, inside = _signed_mask_distance_v3(
                (gx, gy), mask, (x0, y0, actual_w, actual_h)
            )
            signed_norm = float(signed_distance / roi_diag)
            gaze_mass = float(saliency.S[mask].sum())
            core_coverage = float((mask & saliency.core_mask).sum() / max(1, int(saliency.core_mask.sum())))
            object_core = float((mask & saliency.core_mask).sum() / max(1, area))
            core_iou = _mask_iou(mask, saliency.core_mask)

            bbox_crop = image[y0:y1, x0:x1].copy()
            mask_crop = bbox_crop.copy()
            local_mask = mask[y0:y1, x0:x1]
            mask_crop[~local_mask] = 0
            ctx_x, ctx_y, ctx_w, ctx_h = _padded_bbox(
                (x0, y0, actual_w, actual_h), (height, width), CONTEXT_PADDING_RATIO
            )
            context_crop = image[ctx_y : ctx_y + ctx_h, ctx_x : ctx_x + ctx_w].copy()
            aspect_ratio = round(max(actual_w, actual_h) / max(1, min(actual_w, actual_h)), 2)
            saliency_stats = saliency.compute_mask_saliency_stats(
                mask, (x0, y0, actual_w, actual_h)
            )
            record = _region_record(
                region_id=proposal_id,
                proposal_source="GAZE_SALIENCY",
                prompt_type="SALIENCY_RING",
                frame_index=frame,
                mask=mask,
                bbox=(x0, y0, actual_w, actual_h),
                mask_area_px=area,
                roi_shape=(height, width),
                centroid_xy_norm=(round(cx_norm, 4), round(cy_norm, 4)),
                gaze_inside=inside,
                signed_distance_px=round(signed_distance, 2),
                signed_distance_norm=round(signed_norm, 4),
                gaze_mass=round(gaze_mass, 4),
                core_coverage=round(core_coverage, 4),
                object_core=round(object_core, 4),
                core_iou=round(core_iou, 4),
                gaze_xy=(gx, gy),
                aspect_ratio=aspect_ratio,
                object_id=object_id,
            )
            area_ratio = float(area / max(1, height * width))
            bbox_ratio = float((actual_w * actual_h) / max(1, height * width))
            hypotheses.append(
                {
                    "object_id": object_id,
                    "region_id": proposal_id,
                    "source_proposal_id": proposal_id,
                    "proposal_source": "GAZE_SALIENCY",
                    "prompt_type": "SALIENCY_RING",
                    "group_id": object_id,
                    "member_mask_ids": [proposal_id],
                    "group_size": 1,
                    "near_duplicate_cluster_id": None,
                    "mask": mask,
                    "raw_representative_mask": mask,
                    "refined_mask": mask,
                    "raw_bbox": [x0, y0, actual_w, actual_h],
                    "refined_bbox": [x0, y0, actual_w, actual_h],
                    "bbox": [x0, y0, actual_w, actual_h],
                    "group_bbox": [x0, y0, x1, y1],
                    "padded_group_bbox": [ctx_x, ctx_y, ctx_x + ctx_w, ctx_y + ctx_h],
                    "mask_crop": mask_crop,
                    "bbox_crop": bbox_crop,
                    "context_crop": context_crop,
                    "focus_bbox_crop": focus_roi_image[y0 : y0 + actual_h, x0 : x0 + actual_w],
                    "focus_context_crop": focus_roi_image[ctx_y : ctx_y + ctx_h, ctx_x : ctx_x + ctx_w],
                    "saliency_stats": saliency_stats,
                    "peak_saliency": saliency_stats["peak_saliency"],
                    "mean_saliency": saliency_stats["mean_saliency"],
                    "mask_area_px": area,
                    "refined_area": area,
                    "raw_area_ratio": area_ratio,
                    "refined_area_ratio": area_ratio,
                    "mask_area_ratio": area_ratio,
                    "bbox_area_ratio": bbox_ratio,
                    "aspect_ratio": aspect_ratio,
                    "structure_status": "PASS",
                    "refinement_status": "PASS",
                    "context_bbox": [ctx_x, ctx_y, ctx_x + ctx_w, ctx_y + ctx_h],
                    "gaze_inside_mask": inside,
                    "signed_mask_distance_px": round(signed_distance, 2),
                    "signed_mask_distance_norm": round(signed_norm, 4),
                    "gaze_mask_mass": round(gaze_mass, 4),
                    "core_coverage_ratio": round(core_coverage, 4),
                    "object_core_ratio": round(object_core, 4),
                    "core_iou": round(core_iou, 4),
                    "geometric_overlap_ids": [],
                    "geometric_containment_ids": [],
                    "centroid_x_norm": round(cx_norm, 4),
                    "centroid_y_norm": round(cy_norm, 4),
                    "record": record,
                    "mask_valid": True,
                    "geometry_kind": "POLYGON_SEGMENTATION",
                    "target_aoi_id": None,
                    "model_revision_id": None,
                    "model_sha256": None,
                    "scene_bbox": [
                        int(getattr(roi_meta, "bbox_x0", 0)) + x0,
                        int(getattr(roi_meta, "bbox_y0", 0)) + y0,
                        actual_w,
                        actual_h,
                    ],
                    "yolo_class_name": "unknown",
                    "yolo_confidence": round(ring_weight, 4),
                }
            )

        stats["total_proposals"] += len(hypotheses)
        phase4_results.append(
            {
                "candidate": candidate,
                "roi_meta": roi_meta,
                "roi_image": image,
                "focus_roi_image": focus_roi_image,
                "saliency_field": saliency,
                "phase3_mask_count": len(hypotheses),
                "phase3G_proposal_count": 0,
                "deduped_masks": [hypothesis["refined_mask"] for hypothesis in hypotheses],
                "groups": [],
                "hypotheses": hypotheses,
            }
        )
        if progress_callback is not None:
            progress_callback(completed, len(rois), frame)

    return phase4_results, stats


def _empty_dino_view() -> dict[str, Any]:
    return {
        "top_aoi": None,
        "top_cosine": None,
        "runner_up_aoi": None,
        "runner_up_cosine": None,
        "margin": None,
        "ranking": [],
    }


def _format_dino_retrieval(retrieval: Mapping[str, Any]) -> dict[str, Any]:
    aoi_ranking = retrieval.get("aoi_ranking", [])
    return {
        "top_aoi": retrieval.get("top1_aoi"),
        "top_cosine": (
            float(retrieval["top1_aoi_cosine"])
            if retrieval.get("top1_aoi_cosine") is not None
            else None
        ),
        "runner_up_aoi": retrieval.get("runner_up_aoi"),
        "runner_up_cosine": (
            float(retrieval["runner_up_aoi_cosine"])
            if retrieval.get("runner_up_aoi_cosine") is not None
            else None
        ),
        "margin": float(retrieval["aoi_margin"]) if retrieval.get("aoi_margin") is not None else None,
        "ranking": [
            {
                "aoi": str(row.get("aoi")),
                "aoi_id": str(row.get("aoi_id")) if row.get("aoi_id") is not None else None,
                "cosine_similarity": float(row.get("cosine_similarity", 0.0)),
                "similarity": float(row.get("similarity", 0.0)),
                "rank": int(row.get("rank", index + 1)),
            }
            for index, row in enumerate(aoi_ranking)
        ],
    }


def _rank_dino_single(matcher: Any, crop: np.ndarray | None) -> dict[str, Any]:
    if crop is None or not np.asarray(crop).size:
        return _empty_dino_view()
    rank_crop_references = getattr(matcher, "rank_crop_references", None)
    if callable(rank_crop_references):
        return _format_dino_retrieval(rank_crop_references(np.asarray(crop)))
    return _format_dino_retrieval(matcher.rank_crops_references([np.asarray(crop)])[0])


def _rank_dino_legacy(matcher: Any, crop: np.ndarray | None) -> dict[str, Any]:
    """Preserve the stable non-saliency label-level, first-reference ranking."""
    if crop is None or not np.asarray(crop).size:
        return _empty_dino_view()
    rank_crop = getattr(matcher, "rank_crop", None)
    if callable(rank_crop):
        return dict(rank_crop(np.asarray(crop)))
    records = getattr(matcher, "reference_records", None)
    embed = getattr(matcher, "_embed", None)
    if not isinstance(records, list) or not callable(embed):
        return _rank_dino_single(matcher, crop)
    query = np.asarray(embed([np.asarray(crop)])[0], dtype=np.float32)
    by_label: dict[str, np.ndarray] = {}
    for record in records:
        by_label.setdefault(str(record["aoi"]), np.asarray(record["embedding"], dtype=np.float32))
    if not by_label:
        return _empty_dino_view()
    scores = []
    query_norm = query / max(float(np.linalg.norm(query)), 1e-8)
    for label, embedding in by_label.items():
        reference_norm = embedding / max(float(np.linalg.norm(embedding)), 1e-8)
        cosine = float(np.clip(np.dot(query_norm, reference_norm), -1.0, 1.0))
        scores.append((label, cosine))
    scores.sort(key=lambda pair: (-pair[1], pair[0]))
    top_label, top_cosine = scores[0]
    runner_label, runner_cosine = scores[1] if len(scores) > 1 else (None, None)
    margin = float(top_cosine - runner_cosine) if runner_cosine is not None else None
    return {
        "top_aoi": top_label,
        "top_cosine": top_cosine,
        "runner_up_aoi": runner_label,
        "runner_up_cosine": runner_cosine,
        "margin": margin,
        "ranking": [
            {
                "aoi": label,
                "cosine_similarity": cosine,
                "similarity": float(np.clip((cosine + 1.0) / 2.0, 0.0, 1.0)),
            }
            for label, cosine in scores
        ],
    }


def _is_cuda_out_of_memory(matcher: Any, error: BaseException) -> bool:
    if not str(getattr(matcher, "device_name", "")).startswith("cuda"):
        return False
    return is_cuda_oom(error, torch_module=getattr(matcher, "torch", None))


_is_cuda_oom_error = _is_cuda_out_of_memory


def _clear_cuda_cache(matcher: Any) -> None:
    runtime_torch = getattr(matcher, "torch", None)
    release_cuda_temporaries(runtime_torch, device=getattr(matcher, "device_name", "cuda"))


def run_dino_coarse_v3(
    shortlisted: Sequence[dict[str, Any]],
    matcher: Any,
    config: WeightedMappingV3Config,
    *,
    memory_plan: CudaMemoryPlan | None = None,
    progress: Any | None = None,
    fixation_id: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rank stable bbox/context crops, batching DINO only in saliency mode."""
    if not config.enable_fixation_saliency:
        rows: list[dict[str, Any]] = []
        total = sum(len(item.get("p4s_hypotheses", [])) for item in shortlisted)
        completed = 0
        for item in shortlisted:
            candidate = item["candidate"]
            for hypothesis in item.get("p4s_hypotheses", []):
                views = {
                    view: _rank_dino_legacy(matcher, hypothesis.get(f"{view}_crop"))
                    for view in config.coarse_views
                }
                valid = [row for row in views.values() if row.get("top_cosine") is not None]
                best = max(
                    valid,
                    key=lambda row: (row["top_cosine"], row.get("margin") or -1.0),
                    default={},
                )
                rows.append(
                    {
                        "frame_index": _frame_index(candidate),
                        "candidate_rank": _candidate_rank(candidate),
                        "region_id": hypothesis["region_id"],
                        "object_id": hypothesis["object_id"],
                        "views": views,
                        "top_aoi": best.get("top_aoi", "none"),
                        "top_cosine": best.get("top_cosine"),
                        "runner_up_aoi": best.get("runner_up_aoi", "none"),
                        "margin": best.get("margin"),
                    }
                )
                completed += 1
                _notify_progress(progress, "P5C DINO", fixation_id, completed, total)
        return rows, {
            "requested_batch_size": 1,
            "crop_count": 0,
            "batch_calls": 0,
            "oom_fallback_chunks": 0,
        }

    crop_jobs: list[tuple[tuple[int, str, str], np.ndarray]] = []
    # The OUTER ring's bbox and context crops are the whole ROI: rank such a
    # pixel-identical view once and copy its result.
    same_as: dict[tuple[int, str, str], tuple[int, str, str]] = {}
    for item in shortlisted:
        frame = _frame_index(item["candidate"])
        for hypothesis in item.get("p4s_hypotheses", []):
            queued: list[tuple[tuple[int, str, str], np.ndarray]] = []
            for view in config.coarse_views:
                crop = hypothesis.get(f"focus_{view}_crop", hypothesis.get(f"{view}_crop"))
                if crop is not None and np.asarray(crop).size:
                    key = (frame, str(hypothesis["region_id"]), view)
                    crop = np.asarray(crop)
                    twin = next(
                        (k for k, c in queued if c.shape == crop.shape and np.array_equal(c, crop)),
                        None,
                    )
                    if twin is not None:
                        same_as[key] = twin
                        continue
                    queued.append((key, crop))
            crop_jobs.extend(queued)

    effective_batch_size = max(
        1,
        int(
            memory_plan.dino_effective_batch_size
            if memory_plan is not None
            else config.dino_batch_size
        ),
    )
    crop_results: dict[tuple[int, str, str], dict[str, Any]] = {}
    stats: dict[str, Any] = {
        "requested_batch_size": int(config.dino_batch_size),
        "effective_batch_size": int(effective_batch_size),
        "crop_count": len(crop_jobs),
        "reused_identical_crops": len(same_as),
        "batch_calls": 0,
        "oom_fallback_chunks": 0,
        "attempted_batch_sizes": [],
        "effective_batch_sizes": [],
        "fallback_scalar_crops": 0,
    }
    current_batch_size = effective_batch_size
    offset = 0
    while offset < len(crop_jobs):
        chunk = crop_jobs[offset : offset + current_batch_size]
        offset += len(chunk)
        crops = [crop for _, crop in chunk]
        stats["batch_calls"] += 1
        stats["attempted_batch_sizes"].append(len(chunk))
        if len(chunk) == 1 and current_batch_size == 1:
            try:
                ranked = [_rank_dino_single(matcher, crops[0])]
                stats["effective_batch_sizes"].append(1)
            except Exception as exc:
                if _is_cuda_out_of_memory(matcher, exc):
                    _clear_cuda_cache(matcher)
                raise
        else:
            try:
                raw_results = matcher.rank_crops_references(crops)
                if len(raw_results) != len(chunk):
                    raise RuntimeError(
                        f"DINO returned {len(raw_results)} rankings for {len(chunk)} crops"
                    )
                ranked = [_format_dino_retrieval(row) for row in raw_results]
                stats["effective_batch_sizes"].append(len(chunk))
            except Exception as exc:
                if not _is_cuda_out_of_memory(matcher, exc):
                    raise
                _clear_cuda_cache(matcher)
                if len(chunk) <= 1:
                    raise
                stats["oom_fallback_chunks"] += 1
                stats["fallback_scalar_crops"] += len(chunk)
                stats["effective_batch_sizes"].extend([1] * len(chunk))
                current_batch_size = 1
                effective_batch_size = 1
                stats["effective_batch_size"] = 1
                ranked = []
                for crop in crops:
                    try:
                        ranked.append(_rank_dino_single(matcher, crop))
                    except Exception as retry_exc:
                        if _is_cuda_out_of_memory(matcher, retry_exc):
                            _clear_cuda_cache(matcher)
                        raise
        for (key, _), result in zip(chunk, ranked, strict=True):
            crop_results[key] = result
    for key, twin in same_as.items():
        if twin in crop_results:
            crop_results[key] = crop_results[twin]

    rows = []
    total = sum(len(item.get("p4s_hypotheses", [])) for item in shortlisted)
    completed = 0
    for item in shortlisted:
        candidate = item["candidate"]
        frame = _frame_index(candidate)
        for hypothesis in item.get("p4s_hypotheses", []):
            views = {}
            for view in config.coarse_views:
                crop = hypothesis.get(f"focus_{view}_crop", hypothesis.get(f"{view}_crop"))
                key = (frame, str(hypothesis["region_id"]), view)
                views[view] = crop_results.get(key) or _rank_dino_single(matcher, crop)
            valid = [row for row in views.values() if row.get("top_cosine") is not None]
            best = max(
                valid,
                key=lambda row: (row["top_cosine"], row.get("margin") or -1.0),
                default={},
            )
            rows.append(
                {
                    "frame_index": frame,
                    "candidate_rank": _candidate_rank(candidate),
                    "region_id": hypothesis["region_id"],
                    "object_id": hypothesis["object_id"],
                    "views": views,
                    "top_aoi": best.get("top_aoi", "none"),
                    "top_cosine": best.get("top_cosine"),
                    "runner_up_aoi": best.get("runner_up_aoi", "none"),
                    "margin": best.get("margin"),
                    "raw_views": views,
                    "raw_top_aoi": best.get("top_aoi", "none"),
                    "raw_top_cosine": best.get("top_cosine"),
                    "raw_margin": best.get("margin"),
                }
            )
            completed += 1
            _notify_progress(progress, "P5C DINO", fixation_id, completed, total)
    return rows, stats


def _cuda_synchronize(runtime: WeightedMappingV3Runtime, enabled: bool) -> None:
    if not enabled or runtime.device_name != "cuda":
        return
    synchronize = getattr(getattr(runtime.torch, "cuda", None), "synchronize", None)
    if callable(synchronize):
        synchronize(runtime.device)


def _matches_to_numpy(value: Any) -> np.ndarray:
    detach = getattr(value, "detach", None)
    if callable(detach):
        value = detach()
    cpu = getattr(value, "cpu", None)
    if callable(cpu):
        value = cpu()
    return np.asarray(value)


def _verify_matches_with_homography(
    reference_points: np.ndarray,
    query_points: np.ndarray,
    raw_match_count: int,
    query_shape: tuple[int, int],
) -> tuple[int, float, float, str, np.ndarray]:
    if len(reference_points) < 4:
        return 0, 0.0, 0.0, "INSUFFICIENT_POINTS", np.zeros(raw_match_count, dtype=bool)
    homography, raw_inliers = cv2.findHomography(
        reference_points,
        query_points,
        cv2.RANSAC,
        LIGHTGLUE_REPROJECTION_THRESHOLD,
    )
    if homography is None or raw_inliers is None:
        return 0, 0.0, 0.0, "HOMOGRAPHY_FAILED", np.zeros(raw_match_count, dtype=bool)
    inlier_mask = raw_inliers.ravel() == 1
    inlier_count = int(np.sum(inlier_mask))
    inlier_ratio = float(inlier_count / max(raw_match_count, 1))
    status = "SUCCESS" if inlier_count >= 4 else "HOMOGRAPHY_FAILED"
    if inlier_count:
        inlier_points = query_points[inlier_mask]
        min_x, max_x = float(np.min(inlier_points[:, 0])), float(np.max(inlier_points[:, 0]))
        min_y, max_y = float(np.min(inlier_points[:, 1])), float(np.max(inlier_points[:, 1]))
        covered_area = max(0.0, max_x - min_x) * max(0.0, max_y - min_y)
        query_area = max(1.0, float(query_shape[0] * query_shape[1]))
        coverage = float(covered_area / query_area)
    else:
        coverage = 0.0
    return inlier_count, inlier_ratio, coverage, status, inlier_mask


def _match_local_features(
    query_features: Mapping[str, Any],
    query_shape: tuple[int, int],
    reference: Mapping[str, Any],
    matcher: Any,
    runtime: WeightedMappingV3Runtime,
    *,
    timing: dict[str, float] | None = None,
    profile_cuda: bool = False,
) -> dict[str, Any]:
    torch_runtime = runtime.torch
    inference_mode = getattr(torch_runtime, "inference_mode", None)
    context = inference_mode() if callable(inference_mode) else nullcontext()
    _cuda_synchronize(runtime, profile_cuda)
    started = time.perf_counter()
    with context:
        match_result = matcher(
            {"image0": reference["features"], "image1": query_features}
        )
    _cuda_synchronize(runtime, profile_cuda)
    if timing is not None:
        timing["lightglue_forward_s"] = timing.get("lightglue_forward_s", 0.0) + (
            time.perf_counter() - started
        )

    matches = match_result["matches"][0]
    scores = match_result["scores"][0]
    raw_match_count = len(matches)
    transfer_started = time.perf_counter()
    if raw_match_count:
        reference_keypoints = reference["features"]["keypoints"][0]
        query_keypoints = query_features["keypoints"][0]
        reference_points = _matches_to_numpy(reference_keypoints[matches[:, 0]])
        query_points = _matches_to_numpy(query_keypoints[matches[:, 1]])
        match_scores = _matches_to_numpy(scores)
        mean_confidence = float(np.mean(match_scores))
    else:
        reference_points = np.empty((0, 2), dtype=np.float32)
        query_points = np.empty((0, 2), dtype=np.float32)
        mean_confidence = 0.0
    if timing is not None:
        timing["match_output_transfer_s"] = timing.get("match_output_transfer_s", 0.0) + (
            time.perf_counter() - transfer_started
        )

    homography_started = time.perf_counter()
    count, ratio, coverage, status, inlier_mask = _verify_matches_with_homography(
        reference_points,
        query_points,
        raw_match_count,
        query_shape,
    )
    if timing is not None:
        timing["homography_s"] = timing.get("homography_s", 0.0) + (
            time.perf_counter() - homography_started
        )
    return {
        "aoi": reference["aoi"],
        "reference_id": reference["reference_id"],
        "reference_image": reference["image"],
        "reference_keypoint_count": reference["keypoint_count"],
        "query_keypoint_count": int(query_features["keypoints"].shape[1]),
        "raw_match_count": raw_match_count,
        "inlier_count": count,
        "inlier_ratio": ratio,
        "mean_match_confidence": mean_confidence,
        "match_coverage_ratio": coverage,
        "homography_status": status,
        "inlier_ref_pts": reference_points[inlier_mask] if len(reference_points) else np.empty((0, 2), dtype=np.float32),
        "inlier_query_pts": query_points[inlier_mask] if len(query_points) else np.empty((0, 2), dtype=np.float32),
    }


def _localize_legacy_matches(
    match_result: Mapping[str, Any],
    crop_origin: tuple[int, int],
    region_mask: np.ndarray | None,
    roi_shape: tuple[int, int],
    gaze_xy: tuple[float, float],
    config: WeightedMappingV3Config,
) -> dict[str, Any]:
    query_points = match_result.get("inlier_query_pts")
    if query_points is None or len(query_points) == 0:
        query_points = np.empty((0, 2), dtype=np.float32)
    else:
        query_points = np.asarray(query_points)
    reference_points = match_result.get("inlier_ref_pts")
    if reference_points is None or len(reference_points) == 0:
        reference_points = np.empty((0, 2), dtype=np.float32)
    else:
        reference_points = np.asarray(reference_points)
    raw_inlier_count = int(match_result.get("inlier_count", 0))
    raw_match_count = int(match_result.get("raw_match_count", 0))
    height, width = roi_shape
    origin_x, origin_y = crop_origin
    gaze_x, gaze_y = gaze_xy
    roi_diag = float(hypot(width, height))
    sigma_px = max(1.0, config.saliency_core_radius_ratio * roi_diag)
    local_mask: list[bool] = []
    roi_query_points: list[tuple[float, float]] = []
    gaze_weights: list[float] = []
    for point in query_points:
        roi_x = origin_x + float(point[0])
        roi_y = origin_y + float(point[1])
        roi_query_points.append((roi_x, roi_y))
        ix, iy = int(round(roi_x)), int(round(roi_y))
        inside = bool(
            region_mask is not None
            and 0 <= ix < width
            and 0 <= iy < height
            and region_mask[iy, ix]
        )
        local_mask.append(inside)
        distance = float(hypot(roi_x - gaze_x, roi_y - gaze_y))
        gaze_weights.append(float(np.exp(-0.5 * (distance / sigma_px) ** 2)))
    local_mask_array = np.asarray(local_mask, dtype=bool)
    roi_query_array = np.asarray(roi_query_points, dtype=np.float32).reshape((-1, 2))
    gaze_weight_array = np.asarray(gaze_weights, dtype=np.float32)
    local_count = int(np.sum(local_mask_array))
    outside_count = raw_inlier_count - local_count
    denominator = max(1, raw_match_count)
    weighted_local = float(np.sum(gaze_weight_array[local_mask_array])) if len(gaze_weight_array) else 0.0
    total_weight = float(np.sum(gaze_weight_array)) if len(gaze_weight_array) else 0.0
    weighted_ratio = weighted_local / max(1e-6, total_weight) if total_weight else 0.0
    result = dict(match_result)
    result.update(
        raw_inlier_count=raw_inlier_count,
        raw_inlier_ratio=match_result.get("inlier_ratio", 0.0),
        region_local_inlier_count=local_count,
        region_local_inlier_ratio=float(local_count / denominator),
        outside_region_inlier_count=outside_count,
        outside_region_inlier_ratio=float(outside_count / denominator),
        gaze_density_weighted_inliers=weighted_local,
        gaze_density_weighted_ratio=weighted_ratio,
        inlier_inside_mask=local_mask_array,
        roi_query_pts=roi_query_array,
        inlier_ref_pts_local=reference_points[local_mask_array] if len(reference_points) else np.empty((0, 2), dtype=np.float32),
        inlier_query_pts_local=query_points[local_mask_array] if len(query_points) else np.empty((0, 2), dtype=np.float32),
        inlier_ref_pts_outside=reference_points[~local_mask_array] if len(reference_points) else np.empty((0, 2), dtype=np.float32),
        inlier_query_pts_outside=query_points[~local_mask_array] if len(query_points) else np.empty((0, 2), dtype=np.float32),
        crop_origin_xy=crop_origin,
    )
    return result


def _derive_legacy_lightglue_geometry(
    matches: Sequence[Mapping[str, Any]], config: WeightedMappingV3Config
) -> dict[str, Any]:
    """V2 geometry summary with its threshold supplied by the V3 config."""
    by_aoi: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for match in matches:
        by_aoi[str(match["aoi"])].append(match)
    best_by_aoi = {
        label: max(
            rows,
            key=lambda row: (
                int(row["region_local_inlier_count"]),
                float(row["region_local_inlier_ratio"]),
                int(row["raw_inlier_count"]),
            ),
        )
        for label, rows in by_aoi.items()
    }
    verified = [
        {"aoi": label, **dict(row)}
        for label, row in best_by_aoi.items()
        if int(row["region_local_inlier_count"]) >= config.visual_weak_inliers
    ]
    verified.sort(
        key=lambda row: (
            int(row["region_local_inlier_count"]),
            float(row["region_local_inlier_ratio"]),
            int(row["raw_inlier_count"]),
        ),
        reverse=True,
    )
    if not matches:
        return {
            "geometry_status": "UNAVAILABLE",
            "verified_aoi": "none",
            "verified_inlier_count": 0,
            "verified_inlier_ratio": 0.0,
            "verified_aois": [],
            "best_by_aoi": {},
        }
    if not verified:
        return {
            "geometry_status": "INSUFFICIENT",
            "verified_aoi": "none",
            "verified_inlier_count": 0,
            "verified_inlier_ratio": 0.0,
            "verified_aois": [],
            "best_by_aoi": best_by_aoi,
        }
    winner = verified[0]
    winner_key = (
        winner["region_local_inlier_count"],
        winner["region_local_inlier_ratio"],
        winner["raw_inlier_count"],
    )
    tied = [
        row
        for row in verified
        if (
            row["region_local_inlier_count"],
            row["region_local_inlier_ratio"],
            row["raw_inlier_count"],
        )
        == winner_key
    ]
    if len(tied) > 1:
        return {
            "geometry_status": "CONFLICT",
            "verified_aoi": "conflict",
            "verified_inlier_count": int(winner["region_local_inlier_count"]),
            "verified_inlier_ratio": float(winner["region_local_inlier_ratio"]),
            "verified_aois": tied,
            "best_by_aoi": best_by_aoi,
        }
    return {
        "geometry_status": "VERIFIED",
        "verified_aoi": winner["aoi"],
        "verified_inlier_count": int(winner["region_local_inlier_count"]),
        "verified_inlier_ratio": float(winner["region_local_inlier_ratio"]),
        "verified_aois": verified,
        "best_by_aoi": best_by_aoi,
    }


def verify_candidate_geometry_v3(
    item: dict[str, Any],
    hypothesis: dict[str, Any],
    route: dict[str, Any],
    dino_row: dict[str, Any],
    runtime: WeightedMappingV3Runtime,
    config: WeightedMappingV3Config,
) -> dict[str, Any]:
    """Evaluate a routed candidate bbox-first, escalating to context if needed."""
    candidate = item["candidate"]
    frame = _frame_index(candidate)
    region_id = str(hypothesis["region_id"])
    row: dict[str, Any] = {
        "frame_index": frame,
        "region_id": region_id,
        "routing_action": route["routing_action"],
        "reason": route["reason"],
        "routing": route,
        "scheduled_aois": [],
        "evaluated_aois": [],
        "deferred_aois": [],
        "missing_aois": [],
        "truncated_aois": [],
        "matches": [],
        "best": None,
        "view_history": [],
        "timing_s": {
            "bbox": 0.0,
            "context": 0.0,
            "input_prepare_s": 0.0,
            "superpoint_extract_s": 0.0,
            "lightglue_forward_s": 0.0,
            "match_output_transfer_s": 0.0,
            "homography_s": 0.0,
            "saliency_localization_s": 0.0,
        },
        "geometry_complete": False,
        "error_stage": None,
        **_derive_legacy_lightglue_geometry([], config),
    }
    labels = geometry_labels(dino_row, config)
    row["scheduled_aois"] = labels
    all_ranked_labels: list[str] = []
    for view in dino_row.get("views", {}).values():
        all_ranked_labels.extend(
            str(entry.get("aoi"))
            for entry in view.get("ranking", [])
            if entry.get("aoi") not in {None, "", "none"}
        )
    row["truncated_aois"] = sorted(set(all_ranked_labels) - set(labels))
    row["deferred_aois"] = list(row["truncated_aois"])

    references_by_aoi: dict[str, list[dict[str, Any]]] = defaultdict(list)
    reference_identity = {
        str(reference.get("reference_id")): reference
        for reference in runtime.references
        if reference.get("reference_id") is not None
    }
    for reference_feature in runtime.lightglue_features:
        references_by_aoi[str(reference_feature["aoi"])].append(reference_feature)
    row["missing_aois"] = [label for label in labels if label not in references_by_aoi]
    usable_labels = [label for label in labels if label in references_by_aoi]
    if not usable_labels:
        row.update(
            decision="UNAVAILABLE",
            reason="missing_candidate_references",
            error_stage="reference_resolution",
        )
        return row

    matches: list[dict[str, Any]] = []
    try:
        roi_meta, roi_image = item["roi_meta"], np.asarray(item["roi_image"])
        roi_shape = roi_image.shape[:2]
        gaze_xy = _roi_gaze(roi_meta)
        saliency = item.get("saliency_field")
        if saliency is None and config.enable_fixation_saliency:
            saliency = ContinuousSaliencyField(roi_shape, gaze_xy, config)

        bbox_cache: tuple[np.ndarray, tuple[int, ...], Any, dict[str, Any]] | None = None
        lightglue_device = getattr(runtime, "lightglue_device", runtime.device)
        for view_name in ("bbox", "context"):
            view_started = time.perf_counter()
            crop = hypothesis.get(f"{view_name}_crop")
            if crop is None or not np.asarray(crop).size:
                row["view_history"].append({"view": view_name, "status": "missing_crop"})
                row["timing_s"][view_name] = round(time.perf_counter() - view_started, 6)
                continue
            crop = np.asarray(crop)
            origin_value = (
                hypothesis["bbox"][:2]
                if view_name == "bbox"
                else hypothesis["context_bbox"][:2]
            )
            origin = tuple(int(value) for value in origin_value)

            # The context view of the OUTER ring is the bbox view again: same
            # pixels and origin give the same features and matches, so reuse them.
            reuse = (
                bbox_cache is not None
                and bbox_cache[1] == origin
                and bbox_cache[0].shape == crop.shape
                and np.array_equal(bbox_cache[0], crop)
            )
            if reuse:
                features = bbox_cache[2]
            else:
                prepare_started = time.perf_counter()
                tensor = _image_to_lightglue_tensor(crop, lightglue_device, runtime.torch)
                _cuda_synchronize(runtime, config.profile_lightglue_steps)
                row["timing_s"]["input_prepare_s"] += time.perf_counter() - prepare_started

                _cuda_synchronize(runtime, config.profile_lightglue_steps)
                extract_started = time.perf_counter()
                features = runtime.lightglue_extractor.extract(tensor)
                _cuda_synchronize(runtime, config.profile_lightglue_steps)
                row["timing_s"]["superpoint_extract_s"] += time.perf_counter() - extract_started
            raw_by_reference: dict[str, Any] = {}

            view_matches: list[dict[str, Any]] = []
            for label in usable_labels:
                for reference in references_by_aoi[label]:
                    match_timing: dict[str, float] = {}
                    reference_key = str(reference.get("reference_id"))
                    if reuse and reference_key in bbox_cache[3]:
                        raw = bbox_cache[3][reference_key]
                    else:
                        raw = _match_local_features(
                            features,
                            crop.shape[:2],
                            reference,
                            runtime.lightglue_matcher,
                            runtime,
                            timing=match_timing if config.profile_lightglue_steps else None,
                            profile_cuda=config.profile_lightglue_steps,
                        )
                    raw_by_reference[reference_key] = raw
                    for name, elapsed in match_timing.items():
                        row["timing_s"][name] += elapsed

                    localize_started = time.perf_counter()
                    if config.enable_fixation_saliency:
                        localized = evaluate_saliency_weighted_matches(
                            raw,
                            origin,
                            hypothesis.get("refined_mask"),
                            roi_shape,
                            saliency,
                            config,
                        )
                    else:
                        localized = _localize_legacy_matches(
                            raw,
                            origin,
                            hypothesis.get("refined_mask"),
                            roi_shape,
                            gaze_xy,
                            config,
                        )
                    if config.profile_lightglue_steps:
                        row["timing_s"]["saliency_localization_s"] += (
                            time.perf_counter() - localize_started
                        )
                    reference_id = str(reference.get("reference_id"))
                    reference_row = reference_identity.get(reference_id, {})
                    local_count = localized["region_local_inlier_count"]
                    local_ratio = localized["region_local_inlier_ratio"]
                    view_matches.append(
                        {
                            "aoi": label,
                            "view": view_name,
                            "reference_id": reference_id,
                            "reference_aoi_id": reference_row.get("aoi_id"),
                            "region_local_inlier_count": local_count,
                            "region_local_inlier_ratio": local_ratio,
                            "raw_inlier_count": localized["raw_inlier_count"],
                            "weighted_local_inlier_mass": localized.get(
                                "weighted_local_inlier_mass", float(local_count)
                            ),
                            "weighted_inlier_ratio": localized.get(
                                "weighted_inlier_ratio", float(local_ratio)
                            ),
                            "attribution_status": localized.get(
                                "attribution_status",
                                "VERIFIED" if local_count >= config.visual_weak_inliers else "INSUFFICIENT",
                            ),
                            "is_attribution_verified": localized.get(
                                "is_attribution_verified", local_count >= config.visual_weak_inliers
                            ),
                            "core_inlier_count": localized.get("core_inlier_count", local_count),
                            "peripheral_inlier_count": localized.get("peripheral_inlier_count", 0),
                        }
                    )

            matches.extend(view_matches)
            row["evaluated_aois"] = usable_labels
            geometry_fn = (
                derive_saliency_weighted_geometry
                if config.enable_fixation_saliency
                else lambda current, _config: _derive_legacy_lightglue_geometry(current, config)
            )
            bbox_state = geometry_fn(matches, config)
            row["view_history"].append(
                {
                    "view": view_name,
                    "status": bbox_state["geometry_status"],
                    "verified_aoi": bbox_state.get("verified_aoi"),
                    "match_count": len(view_matches),
                    "complete": not row["missing_aois"],
                }
            )
            row["timing_s"][view_name] = round(time.perf_counter() - view_started, 6)
            if view_name == "bbox":
                bbox_cache = (crop, origin, features, raw_by_reference)
            if not should_escalate_geometry_to_context(
                bbox_state,
                route,
                dino_row,
                missing_references=bool(row["missing_aois"]),
                config=config,
            ):
                break
            if (
                config.enable_fixation_saliency
                and view_name == "bbox"
                and bbox_state["geometry_status"] == "PERIPHERAL_ONLY"
            ):
                break

        geometry = (
            derive_saliency_weighted_geometry(matches, config)
            if config.enable_fixation_saliency
            else _derive_legacy_lightglue_geometry(matches, config)
        )
        verified_view_winners = {
            str(view.get("verified_aoi"))
            for view in row["view_history"]
            if view.get("status") == "VERIFIED"
            and view.get("verified_aoi") not in {None, "none"}
        }
        if len(verified_view_winners) > 1:
            geometry = {
                **geometry,
                "geometry_status": "CONFLICT",
                "verified_aoi": "conflict",
                "view_conflict_aois": sorted(verified_view_winners),
            }
            row["reason"] = "bbox_context_identity_conflict"
        row.update(matches=matches, **geometry)
        if config.enable_fixation_saliency:
            row["best"] = max(
                matches,
                key=lambda match: (
                    match.get("weighted_local_inlier_mass", 0.0),
                    match.get("region_local_inlier_count", 0),
                    match.get("weighted_inlier_ratio", 0.0),
                ),
                default=None,
            )
        else:
            row["best"] = max(
                matches,
                key=lambda match: (
                    match["region_local_inlier_count"],
                    match["region_local_inlier_ratio"],
                ),
                default=None,
            )
        row.update(decision="EVALUATED" if matches else "UNAVAILABLE")
        row["geometry_complete"] = bool(matches) and not row["missing_aois"] and not row.get("error_stage")
        if row["missing_aois"]:
            row["reason"] = "partial_reference_coverage"
            if row.get("geometry_status") == "VERIFIED":
                row["geometry_status"] = "INSUFFICIENT"
        if row.get("geometry_status") == "VERIFIED" and not row["geometry_complete"]:
            row["geometry_status"] = "INSUFFICIENT"
    except Exception as exc:
        row.update(
            matches=[],
            best=None,
            decision="UNAVAILABLE",
            reason="geometry_error",
            error_stage="geometry_execution",
            geometry_complete=False,
            error=f"{type(exc).__name__}: {exc}",
        )
    return row


def run_on_demand_lightglue_v3(
    p4s: Sequence[dict[str, Any]],
    audit: Sequence[dict[str, Any]],
    dino: Sequence[dict[str, Any]],
    runtime: WeightedMappingV3Runtime,
    config: WeightedMappingV3Config,
    *,
    progress: Any | None = None,
    fixation_id: str = "",
) -> list[dict[str, Any]]:
    """Route every retained object, running LightGlue for VERIFY rows."""
    key_fn = lambda row: (int(row["frame_index"]), str(row["region_id"]))
    dino_by_key = {key_fn(row): row for row in dino}
    spatial_by_key = {key_fn(row): row for row in audit}
    results: list[dict[str, Any]] = []
    total = sum(len(item.get("p4s_hypotheses", [])) for item in p4s)

    for item in p4s:
        frame = _frame_index(item["candidate"])
        for hypothesis in item.get("p4s_hypotheses", []):
            key = (frame, str(hypothesis["region_id"]))
            dino_row = dino_by_key.get(key, {})
            spatial_row = spatial_by_key.get(key, {})
            route_started = time.perf_counter()
            competitors: list[dict[str, Any]] = []
            for other_key, other_spatial in spatial_by_key.items():
                if other_key[0] != frame or other_key == key:
                    continue
                other_dino = normalize_retrieval_evidence(
                    dino_by_key.get(other_key, {}), kind="dino"
                )
                credible_identity = bool(
                    other_dino.get("valid")
                    and float(other_dino.get("absolute_support", -1.0)) >= config.defer_dino_cosine
                )
                competitors.append(
                    {
                        "region_id": other_key[1],
                        "spatial_support_score": other_spatial.get("spatial_support_score"),
                        "dino_aoi": other_dino.get("top_aoi"),
                        "credible_identity": credible_identity,
                        "dino_entry_id": other_dino.get("top_entry_id"),
                    }
                )
            current_dino = normalize_retrieval_evidence(dino_row, kind="dino")
            current_label = str(current_dino.get("top_aoi") or "none")
            identity = audit_library_identity(runtime.references, current_dino, current_label)
            route = build_candidate_evidence_route(
                dino_row,
                spatial_row,
                competitors,
                config,
                library_identity=identity,
                saliency_stats=hypothesis.get("saliency_stats"),
            )
            routing_elapsed = time.perf_counter() - route_started
            row: dict[str, Any] = {
                "frame_index": frame,
                "region_id": key[1],
                "scheduled_aois": [],
                "evaluated_aois": [],
                "deferred_aois": [],
                "missing_aois": [],
                "truncated_aois": [],
                "matches": [],
                "best": None,
                "view_history": [],
                "initial_routing_action": route["routing_action"],
                "initial_reason": route["reason"],
                "routing_action": route["routing_action"],
                "reason": route["reason"],
                "routing": route,
                **_derive_legacy_lightglue_geometry([], config),
            }
            unavailable = (
                "disabled"
                if not config.enable_lightglue
                else "missing_model"
                if runtime.lightglue_extractor is None or runtime.lightglue_matcher is None
                else "missing_references"
                if not runtime.lightglue_features
                else None
            )
            if unavailable:
                row.update(routing_action="UNAVAILABLE", decision="UNAVAILABLE", reason=unavailable)
                if runtime.lightglue_error:
                    row["error"] = runtime.lightglue_error
            elif route["routing_action"] != "VERIFY":
                row.update(
                    decision="SKIPPED",
                    geometry_status="SKIPPED",
                    deferred_aois=(
                        geometry_labels(dino_row, config)
                        if route["routing_action"] == "DEFER"
                        else []
                    ),
                )
            else:
                row = verify_candidate_geometry_v3(
                    item, hypothesis, route, dino_row, runtime, config
                )
            row.setdefault("initial_routing_action", route["routing_action"])
            row.setdefault("initial_reason", route["reason"])
            row.setdefault("timing_s", {})["routing"] = round(routing_elapsed, 6)
            results.append(row)
            _notify_progress(progress, "P5V LightGlue", fixation_id, len(results), total)
    return results


def run_bounded_deferred_rescue_v3(
    p4s: Sequence[dict[str, Any]],
    audit: Sequence[dict[str, Any]],
    dino: Sequence[dict[str, Any]],
    local: Sequence[dict[str, Any]],
    runtime: WeightedMappingV3Runtime,
    config: WeightedMappingV3Config,
    preliminary_fusion: Mapping[str, Any],
    *,
    fixation_id: str = "",
    progress: Any | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rerun geometry once for the stable, identity-DEFER rescue shortlist."""
    selected, plan_audit = plan_bounded_deferred_rescue(
        local, audit, dino, preliminary_fusion, config
    )
    if not selected:
        return list(local), plan_audit

    reserve = getattr(progress, "reserve_units", None) if progress is not None else None
    if callable(reserve):
        reserve_units = len(selected)
        reserve(reserve_units, "P5V Rescue", fixation_id)

    items_by_frame = {_frame_index(item["candidate"]): item for item in p4s}
    updated = {
        (int(row["frame_index"]), str(row["region_id"])): dict(row) for row in local
    }
    dino_by_key = {(int(row["frame_index"]), str(row["region_id"])): row for row in dino}
    rescue_results: list[dict[str, Any]] = []
    for completed, previous in enumerate(selected, start=1):
        key = (int(previous["frame_index"]), str(previous["region_id"]))
        item = items_by_frame.get(key[0])
        hypothesis = next(
            (
                row
                for row in (item or {}).get("p4s_hypotheses", [])
                if str(row["region_id"]) == key[1]
            ),
            None,
        )
        if item is None or hypothesis is None:
            rescue_results.append(
                {
                    "frame_index": key[0],
                    "region_id": key[1],
                    "status": "missing_retained_candidate",
                }
            )
        else:
            initial_action = previous.get("routing_action")
            initial_reason = previous.get("reason")
            route = dict(previous.get("routing", {}))
            route.update(
                routing_action="VERIFY",
                escalation_reason="bounded_deferred_rescue",
            )
            rescued = verify_candidate_geometry_v3(
                item,
                hypothesis,
                route,
                dino_by_key.get(key, {}),
                runtime,
                config,
            )
            rescued.update(
                initial_routing_action=initial_action,
                initial_reason=initial_reason,
                escalation_reason="bounded_deferred_rescue",
            )
            updated[key] = rescued
            rescue_results.append(
                {
                    "frame_index": key[0],
                    "region_id": key[1],
                    "status": rescued.get("geometry_status"),
                    "decision": rescued.get("decision"),
                }
            )
        _notify_progress(progress, "P5V Rescue", fixation_id, completed, len(selected))

    audit_result = dict(plan_audit)
    audit_result["selected"] = rescue_results
    return list(updated.values()), audit_result


__all__ = [
    "run_bounded_deferred_rescue_v3",
    "run_dino_coarse_v3",
    "run_on_demand_lightglue_v3",
    "run_phase3_yolo_proposals",
    "verify_candidate_geometry_v3",
]
