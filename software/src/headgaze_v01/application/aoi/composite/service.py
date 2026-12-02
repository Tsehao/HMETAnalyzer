"""Composite AOI Mapping Service orchestrating Reference, Custom, and Pretrained strategies."""

from __future__ import annotations

import bisect
import hashlib
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Optional, Sequence

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.composite.artifacts import write_composite_bundle
from headgaze_v01.application.aoi.composite.contracts import (
    AoiExecutionPlan,
    AoiStrategyKind,
    CompositeFixationDecision,
    CompositeMappingConfig,
    CompositeMappingRun,
    CompositePreflight,
    StrategyFixationEvidence,
)
from headgaze_v01.application.aoi.composite.legacy_strategy_adapter import (
    apply_min_score_floor,
    run_reference_strategy,
)
from headgaze_v01.application.aoi.composite.photo_yolo_strategy import (
    PHOTO_MODEL_ASSET_ID,
    PhotoDetections,
    PhotoSample,
    detect_photo_objects,
    score_fixation,
)
from headgaze_v01.application.aoi.photo_yolo.contracts import PhotoModelManifest, PhotoModelRef
from headgaze_v01.application.aoi.photo_yolo.cuda_cache import release_cuda_cache
from headgaze_v01.application.aoi.photo_yolo.service import PhotoYoloService
from headgaze_v01.application.aoi.composite.model_registry import (
    PretrainedModelInfo,
    PretrainedYoloModelRegistry,
)
from headgaze_v01.application.aoi.composite.plan_service import AoiExecutionPlanner
from headgaze_v01.application.aoi.composite.pretrained_provider import (
    DetectedFrame,
    DetectedObject,
    PretrainedYoloProvider,
    build_detection_cache_key,
)
from headgaze_v01.application.aoi.composite.priority_resolver import (
    resolve_fixation_priority,
)
from headgaze_v01.application.aoi.composite.semantic_attribution import (
    SampleCandidateObject,
    aggregate_fixation_evidence,
    filtered_frame_objects,
    map_semantic_aoi,
    rank_sample_objects,
)
from headgaze_v01.application.aoi.composite.source_inputs import (
    CompositeSourceInputLoader,
    CompositeSourceInputs,
)
from headgaze_v01.application.aoi.fixation.weighted_service_v3 import WeightedMappingV3Service
from headgaze_v01.application.aoi.library_service import AoiLibraryService
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

logger = logging.getLogger(__name__)


def _is_cancellation_requested(cancellation: Any | None) -> bool:
    """Evaluate the token's cancellation flag correctly.

    ``CancellationToken.is_cancelled`` is a bound *method*; fetching it with
    ``getattr(...) or False`` would always be truthy and instantly cancel
    every run. Call callable flags, honor plain boolean attributes.
    """
    if cancellation is None:
        return False
    for flag_name in ("is_cancel_requested", "is_cancelled"):
        value = getattr(cancellation, flag_name, None)
        if value is None:
            continue
        return bool(value()) if callable(value) else bool(value)
    return False


def _nearest_detected_frame(kept: Sequence[int], frame_idx: int) -> int:
    """Nearest frame in the sorted ``kept`` list; equal distances resolve to the earlier frame."""
    pos = bisect.bisect_left(kept, frame_idx)
    candidates = []
    if pos < len(kept):
        candidates.append(kept[pos])
    if pos > 0:
        candidates.append(kept[pos - 1])
    return min(candidates, key=lambda f: (abs(f - frame_idx), f))


def _plan_detection_frames(
    inputs: CompositeSourceInputs,
    fixation_ids: Sequence[str],
    scope_sample_ids: Collection[str],
    frame_stride: int,
) -> dict[str, int]:
    """Map each in-scope sample to the frame whose detections it reads.

    Within each fixation the distinct sample frames are thinned to every
    ``frame_stride``-th frame, always keeping the first and last one. A sample
    reads the detections of the nearest kept frame of its own fixation. Samples
    that belong to no fixation read their own frame. With stride 1 every sample
    maps to its own frame.
    """
    detect_for: dict[str, int] = {}
    for fixation_id in fixation_ids:
        sids = [
            sid
            for sid in inputs.fixation_to_samples.get(fixation_id, ())
            if sid in scope_sample_ids and sid in inputs.samples_by_id and sid not in detect_for
        ]
        distinct = sorted({inputs.samples_by_id[sid].frame_idx for sid in sids})
        if not distinct:
            continue
        kept = sorted(set(distinct[::frame_stride]) | {distinct[-1]})
        for sid in sids:
            detect_for[sid] = _nearest_detected_frame(kept, inputs.samples_by_id[sid].frame_idx)
    for sid in scope_sample_ids:
        if sid not in detect_for and sid in inputs.samples_by_id:
            detect_for[sid] = inputs.samples_by_id[sid].frame_idx
    return detect_for


# Rough cost of each pass per fixation, used only for progress and time left.
# Measured on one 2,962-fixation recording (RTX 3070 Ti): reference matching
# took about 1.06 s per fixation; YOLO detection took about 4 minutes in all.
# The custom model uses the same V3 pipeline as reference matching, but its own
# cost has not been measured.
_PASS_PROGRESS_WEIGHTS: dict[AoiStrategyKind, float] = {
    AoiStrategyKind.REFERENCE_V3: 1.0,
    AoiStrategyKind.CUSTOM_YOLO_SEG: 0.08,
    AoiStrategyKind.PRETRAINED_YOLO: 0.08,
}


def _fixation_progress_units(
    pass_index: int,
    fraction: float,
    fixation_count: int,
    pass_weights: Sequence[float],
) -> tuple[int, int]:
    """Map a pass-local fraction onto cumulative progress units across all passes.

    Each pass fills a share of the total given by its weight. Returns
    ``(done_units, total_units)`` where ``total_units`` is
    ``fixation_count * len(pass_weights)`` (at least 1).
    """
    weights = tuple(float(value) for value in pass_weights) or (1.0,)
    total_units = max(1, max(0, int(fixation_count)) * len(weights))
    clamped = min(1.0, max(0.0, float(fraction)))
    if fixation_count <= 0:
        return 0, total_units
    done_weight = sum(weights[:pass_index]) + weights[pass_index] * clamped
    done_units = int(round(done_weight / sum(weights) * total_units))
    return min(max(0, done_units), total_units), total_units


def _photo_model_info(ref: PhotoModelRef) -> PretrainedModelInfo:
    """Snapshot entry for the photo model used by one run (never registered as a generic model)."""
    return PretrainedModelInfo(
        asset_id=PHOTO_MODEL_ASSET_ID,
        name=f"Photo YOLO {ref.revision_id}",
        task="segment",
        revision=ref.revision_id,
        checkpoint_rel_path="",
        class_names=tuple(sorted(ref.class_ids)),
        description=f"Trained on this project's photo AOIs ({ref.method_version})",
    )


def _photo_detected_frames(detections: PhotoDetections) -> list[DetectedFrame]:
    """frame_objects entries for the photo detections; a frame can also appear for the generic detector."""
    frames: list[DetectedFrame] = []
    for frame_idx in sorted(detections.objects_by_frame):
        objects = detections.objects_by_frame[frame_idx]
        if not objects:
            continue
        frames.append(
            DetectedFrame(
                frame_idx=frame_idx,
                objects=tuple(
                    DetectedObject(
                        object_id=obj.object_id,
                        class_name=obj.aoi_id,
                        class_id=obj.class_id,
                        confidence=obj.confidence,
                        bbox_xyxy=obj.bbox_xyxy or (0.0, 0.0, 0.0, 0.0),
                        geometry_kind="MASK",
                        mask_rle=obj.mask_rle,
                    )
                    for obj in objects
                ),
            )
        )
    return frames


class CompositeAoiMappingService:
    """Coordinates multi-strategy mapping execution with fail-closed transactions."""

    def __init__(
        self,
        store: FilesystemStore,
        library_service: AoiLibraryService,
        v3_service: Optional[WeightedMappingV3Service] = None,
        model_registry: Optional[PretrainedYoloModelRegistry] = None,
        pretrained_provider: Optional[PretrainedYoloProvider] = None,
        photo_service: Optional[PhotoYoloService] = None,
        photo_detector_factory: Optional[Callable[[PhotoModelManifest, Path], Any]] = None,
    ) -> None:
        self._store = store
        self._library_service = library_service
        self._v3_service = v3_service
        self._model_registry = model_registry or PretrainedYoloModelRegistry()
        self._pretrained_provider = pretrained_provider or PretrainedYoloProvider()
        self._photo_service = photo_service
        # Tests inject a fake detector here; production loads the trained model.
        self._photo_detector_factory = photo_detector_factory
        self._planner = AoiExecutionPlanner(store, library_service, photo_service)
        self._input_loader = CompositeSourceInputLoader(store)

    def prepare(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        event_run_id: Optional[str] = None,
        config: Optional[CompositeMappingConfig] = None,
        target_fixation_ids: Sequence[str] = (),
        video_identity_key: Optional[str] = None,
        check_model_files: bool = False,
        source_video_sha256: Optional[str] = None,
    ) -> tuple[AoiExecutionPlan, CompositePreflight]:
        """Produce frozen execution plan and preflight checks."""
        return self._planner.prepare(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            event_run_id=event_run_id,
            config=config,
            target_fixation_ids=target_fixation_ids,
            model_registry=self._model_registry,
            video_identity_key=video_identity_key,
            check_model_files=check_model_files,
            source_video_sha256=source_video_sha256,
        )

    def run(
        self,
        plan: AoiExecutionPlan,
        *,
        cancellation: Any | None = None,
        progress: Any | None = None,
        custom_inputs: Optional[CompositeSourceInputs] = None,
        frame_fetcher: Optional[Any] = None,
        image_size: Optional[tuple[int, int]] = None,
        detection_cache: Optional[tuple[Path, str]] = None,
    ) -> CompositeMappingRun:
        """Execute all required strategies and produce a single parent mapping run."""
        started_at = datetime.now(timezone.utc).isoformat()
        parent_run_id = f"cmp_{uuid.uuid4().hex[:10]}"

        # 1. Stale plan verification
        lib_file = (
            self._store.project_path(plan.project_id)
            / "derived"
            / "aoi_library"
            / "library.json"
        )
        current_hash = hashlib.sha256(lib_file.read_bytes()).hexdigest() if lib_file.is_file() else "MISSING"
        if plan.library_hash != current_hash:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "AOI Library changed after the execution plan was prepared. Re-prepare the plan.",
            )

        # 2. Load inputs and full fixation inventory
        inputs = custom_inputs or self._input_loader.load_composite_inputs(
            plan.project_id,
            plan.recording_id,
            analysis_source_id=plan.analysis_source_id,
            event_run_id=plan.event_run_id,
            image_size=image_size,
        )

        all_target_fixations = inputs.fixations
        if plan.target_fixation_ids:
            target_set = set(plan.target_fixation_ids)
            all_target_fixations = tuple(
                f
                for f in inputs.fixations
                if f.fixation_id in target_set
                or f.fixation_id.rsplit(":", 1)[-1] in target_set
            )

        v3_mappable_target_ids: Optional[tuple[str, ...]] = None
        if plan.target_fixation_ids:
            v3_mappable_target_ids = tuple(
                f.fixation_id
                for f in all_target_fixations
                if f.has_valid_gaze
            )

        # Fail closed if the plan requires V3 execution but no V3 service was provided.
        if AoiStrategyKind.REFERENCE_V3 in plan.strategies and self._v3_service is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "WeightedMappingV3Service is required to execute REFERENCE_V3 strategies.",
            )
        if AoiStrategyKind.CUSTOM_YOLO_SEG in plan.strategies and plan.photo_model is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "The plan has photo AOIs but no frozen photo model revision. Prepare the plan again.",
            )

        # Progress is reported in fixation units across every pass that will run.
        fixation_total = len(all_target_fixations)
        pass_kinds: list[AoiStrategyKind] = []
        if AoiStrategyKind.REFERENCE_V3 in plan.strategies:
            pass_kinds.append(AoiStrategyKind.REFERENCE_V3)
        if AoiStrategyKind.CUSTOM_YOLO_SEG in plan.strategies:
            pass_kinds.append(AoiStrategyKind.CUSTOM_YOLO_SEG)
        if AoiStrategyKind.PRETRAINED_YOLO in plan.strategies:
            pass_kinds.append(AoiStrategyKind.PRETRAINED_YOLO)
        pass_index_by_kind = {kind: idx for idx, kind in enumerate(pass_kinds)}
        pass_weights = tuple(_PASS_PROGRESS_WEIGHTS[kind] for kind in pass_kinds)
        total_units = max(1, fixation_total * max(1, len(pass_kinds)))

        def _report(pass_index: int, fraction: float, label: str) -> None:
            if not callable(progress) or fixation_total <= 0:
                return
            clamped = min(1.0, max(0.0, float(fraction)))
            done_units, units_total = _fixation_progress_units(
                pass_index, clamped, fixation_total, pass_weights
            )
            fixation_done = int(round(clamped * fixation_total))
            progress(done_units, units_total, f"{label} · fixation {fixation_done}/{fixation_total}")

        def _pass_progress(pass_index: int, prefix: str) -> Any | None:
            if not callable(progress):
                return None
            return lambda done, total, label: _report(
                pass_index, done / max(1, total), f"{prefix} {label}"
            )

        child_runs: dict[str, Any] = {}
        strategy_evidences_by_fixation: dict[str, list[StrategyFixationEvidence]] = {
            f.fixation_id: [] for f in all_target_fixations
        }
        all_evidences: list[StrategyFixationEvidence] = []
        all_sample_candidates: list[SampleCandidateObject] = []
        filtered_objects: list[dict[str, Any]] = []
        detected_frames_list: list[DetectedFrame] = []

        # 3. Strategy execution
        # A) Reference Strategy
        if AoiStrategyKind.REFERENCE_V3 in plan.strategies and self._v3_service is not None:
            if _is_cancellation_requested(cancellation):
                raise HeadGazeError(ErrorCode.JOB_CANCELLED, "Mapping was cancelled.")
            ref_result = run_reference_strategy(
                self._v3_service,
                plan.project_id,
                plan.recording_id,
                plan,
                parent_run_id,
                target_fixation_ids=v3_mappable_target_ids,
                cancellation=cancellation,
                progress=_pass_progress(pass_index_by_kind[AoiStrategyKind.REFERENCE_V3], CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Reference image matching"))),
            )
            if ref_result.child_run_id:
                child_runs["REFERENCE_V3"] = {
                    "run_id": ref_result.child_run_id,
                    "strategy": "REFERENCE_V3",
                    "status": "COMPLETED",
                }
            for ev in ref_result.evidences:
                ev = apply_min_score_floor(ev, plan.config.reference_min_score)
                fid = ev.fixation_key[3]
                strategy_evidences_by_fixation.setdefault(fid, []).append(ev)
                all_evidences.append(ev)

        # B) Photo YOLO strategy (CUSTOM_YOLO_SEG bindings)
        photo_detections: Optional[PhotoDetections] = None
        if AoiStrategyKind.CUSTOM_YOLO_SEG in plan.strategies:
            if _is_cancellation_requested(cancellation):
                raise HeadGazeError(ErrorCode.JOB_CANCELLED, "Mapping was cancelled.")
            photo_evidences, photo_detections = self._run_photo_pass(
                plan,
                inputs,
                all_target_fixations,
                frame_fetcher=frame_fetcher,
                cancellation=cancellation,
                progress=_pass_progress(
                    pass_index_by_kind[AoiStrategyKind.CUSTOM_YOLO_SEG],
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO detection")),
                ),
            )
            for ev in photo_evidences:
                fid = ev.fixation_key[3]
                strategy_evidences_by_fixation.setdefault(fid, []).append(ev)
                all_evidences.append(ev)

        # C) Pretrained YOLO Strategy
        if AoiStrategyKind.PRETRAINED_YOLO in plan.strategies:
            if _is_cancellation_requested(cancellation):
                raise HeadGazeError(ErrorCode.JOB_CANCELLED, "Mapping was cancelled.")

            semantic_bindings = [
                b for b in plan.bindings if b.strategy_kind == AoiStrategyKind.PRETRAINED_YOLO
            ]
            cfg = plan.config
            asset_id = cfg.pretrained_asset_id
            conf = cfg.pretrained_conf
            imgsz = cfg.pretrained_imgsz
            batch_size = cfg.pretrained_batch_size

            # Scope: explicit targets limit detection and ranking to their fixations' samples.
            if plan.target_fixation_ids:
                scope_fixation_ids: tuple[str, ...] = tuple(
                    f.fixation_id for f in all_target_fixations
                )
                scope_sample_ids: set[str] = {
                    sid
                    for fid in scope_fixation_ids
                    for sid in inputs.fixation_to_samples.get(fid, ())
                    if sid in inputs.samples_by_id
                }
            else:
                scope_fixation_ids = tuple(inputs.fixation_to_samples.keys())
                scope_sample_ids = set(inputs.samples_by_id.keys())
            detect_frame_by_sample = _plan_detection_frames(
                inputs, scope_fixation_ids, scope_sample_ids, cfg.pretrained_frame_stride
            )
            frames_to_predict = sorted(set(detect_frame_by_sample.values()))

            # Persistent detection cache: loaded before inference and saved afterwards,
            # including after a cancelled run so completed chunks are not lost.
            self._pretrained_provider.clear_cache()  # in-memory detections are per recording
            cache_path: Optional[Path] = None
            cache_key: Optional[str] = None
            if detection_cache is not None:
                cache_path = Path(detection_cache[0])
                cache_key = build_detection_cache_key(
                    model_asset_id=asset_id,
                    conf_threshold=conf,
                    imgsz=imgsz,
                    video_identity=detection_cache[1],
                )
                self._pretrained_provider.load_cache(cache_path, cache_key, model_asset_id=asset_id)

            total_frames = len(frames_to_predict)
            try:
                for start in range(0, total_frames, batch_size):
                    if _is_cancellation_requested(cancellation):
                        raise HeadGazeError(ErrorCode.JOB_CANCELLED, "Mapping was cancelled.")
                    chunk = frames_to_predict[start:start + batch_size]
                    uncached = [
                        f_idx for f_idx in chunk
                        if self._pretrained_provider.cached_frame(asset_id, f_idx) is None
                    ]
                    batch_by_frame: dict[int, DetectedFrame] = {}
                    if uncached:
                        frames = [
                            (
                                f_idx,
                                frame_fetcher(f_idx) if frame_fetcher is not None else np.zeros((1080, 1920, 3), dtype=np.uint8),
                            )
                            for f_idx in uncached
                        ]
                        batch_by_frame = {
                            det.frame_idx: det
                            for det in self._pretrained_provider.predict_frames_batched(
                                frames,
                                model_asset_id=asset_id,
                                conf_threshold=conf,
                                imgsz=imgsz,
                                batch_size=batch_size,
                            )
                        }
                    for f_idx in chunk:
                        det_frame = batch_by_frame.get(f_idx)
                        if det_frame is None:
                            det_frame = self._pretrained_provider.cached_frame(asset_id, f_idx)
                        if det_frame is None:
                            raise RuntimeError(f"No detections available for frame {f_idx}")
                        detected_frames_list.append(det_frame)
                    _report(
                        pass_index_by_kind[AoiStrategyKind.PRETRAINED_YOLO],
                        min(start + len(chunk), total_frames) / max(1, total_frames),
                        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "YOLO semantic detection")),
                    )
            finally:
                if cache_path is not None and cache_key is not None:
                    self._pretrained_provider.save_cache(cache_path, cache_key, model_asset_id=asset_id)

            detected_by_frame = {f.frame_idx: f.objects for f in detected_frames_list}
            image_w = int(getattr(inputs, "image_size", (0, 0))[0] or 0)
            image_h = int(getattr(inputs, "image_size", (0, 0))[1] or 0)
            if image_w <= 0 or image_h <= 0:
                logger.warning(
                    "aoi_composite_image_size_unknown recording=%s source=%s: "
                    "box plausibility rules and Gaussian gaze support are disabled "
                    "(legacy point-in-box matching)",
                    plan.recording_id,
                    plan.analysis_source_id,
                )
            filtered_objects = filtered_frame_objects(
                [(f.frame_idx, f.objects) for f in detected_frames_list],
                plan.config,
                image_w,
                image_h,
            )

            # Sample-level candidate ranking (samples read the detections of their substitute frame)
            candidates_by_sample: dict[str, list[SampleCandidateObject]] = {}
            for s_id, sample in inputs.samples_by_id.items():
                if s_id not in scope_sample_ids:
                    continue
                detect_frame = detect_frame_by_sample.get(s_id, sample.frame_idx)
                frame_objs = detected_by_frame.get(detect_frame, ())
                cands = rank_sample_objects(
                    sample,
                    frame_objs,
                    plan.config,
                    image_width=image_w,
                    image_height=image_h,
                )
                candidates_by_sample[s_id] = list(cands)
                all_sample_candidates.extend(cands)

            # Fixation-level aggregation and semantic mapping
            for fix_item in all_target_fixations:
                sample_ids = inputs.fixation_to_samples.get(fix_item.fixation_id, ())
                fix_samples = [inputs.samples_by_id[sid] for sid in sample_ids if sid in inputs.samples_by_id]
                raw_evs = aggregate_fixation_evidence(
                    fix_item.fixation_id,
                    fix_samples,
                    candidates_by_sample,
                    plan.config,
                )
                fix_key = (
                    plan.recording_id,
                    plan.analysis_source_id,
                    plan.event_run_id or "default",
                    fix_item.fixation_id,
                )
                sem_evidences = map_semantic_aoi(
                    fix_key,
                    raw_evs,
                    semantic_bindings,
                    plan.config,
                )
                for ev in sem_evidences:
                    strategy_evidences_by_fixation.setdefault(fix_item.fixation_id, []).append(ev)
                    all_evidences.append(ev)

        # 4. Strict multi-tier priority arbitration per target fixation
        # Build parent map for hierarchical labels
        aoi_parent_map = {b.aoi_id: b.parent_aoi_id for b in plan.bindings if b.parent_aoi_id}
        decisions: list[CompositeFixationDecision] = []

        for fix_item in all_target_fixations:
            fix_key = (
                plan.recording_id,
                plan.analysis_source_id,
                plan.event_run_id or "default",
                fix_item.fixation_id,
            )
            evs = strategy_evidences_by_fixation.get(fix_item.fixation_id, [])
            decision = resolve_fixation_priority(
                fix_key,
                evs,
                aoi_parent_map=aoi_parent_map,
            )
            decisions.append(decision)

        # 5. Summary counts and manifest
        counts: dict[str, int] = {
            "total_fixations": len(all_target_fixations),
            "matched_count": sum(1 for d in decisions if d.assignment_status == "MATCHED"),
            "ambiguous_count": sum(1 for d in decisions if d.assignment_status == "AMBIGUOUS"),
            "unmapped_count": sum(1 for d in decisions if d.assignment_status == "UNMAPPED"),
            "unavailable_count": sum(1 for d in decisions if d.assignment_status == "UNAVAILABLE"),
        }

        completed_at = datetime.now(timezone.utc).isoformat()
        run_manifest = CompositeMappingRun(
            run_id=parent_run_id,
            project_id=plan.project_id,
            recording_id=plan.recording_id,
            analysis_source_id=plan.analysis_source_id,
            event_run_id=plan.event_run_id,
            status="COMPLETED",
            created_at_utc=started_at,
            completed_at_utc=completed_at,
            plan_hash=plan.library_hash,
            child_run_ids={k: v.get("run_id", "") for k, v in child_runs.items()},
            summary_counts=counts,
        )

        # Mean gaze position per fixation (source-video pixels): Review anchors
        # its result card here; the bundle carries no other fixation position.
        fixation_positions: dict[str, tuple[float, float]] = {}
        for fix_item in all_target_fixations:
            points = [
                (sample.x_px, sample.y_px)
                for sid in inputs.fixation_to_samples.get(fix_item.fixation_id, ())
                if (sample := inputs.samples_by_id.get(sid)) is not None
                and sample.gaze_valid
                and sample.in_bounds
            ]
            if points:
                fixation_positions[fix_item.fixation_id] = (
                    sum(p[0] for p in points) / len(points),
                    sum(p[1] for p in points) / len(points),
                )

        # 6. Atomic write of parent bundle
        rec_dir = self._store.project_path(plan.project_id) / "recordings" / plan.recording_id
        models_snapshot = list(self._model_registry.list_models())
        frames_for_bundle = list(detected_frames_list)
        if photo_detections is not None and plan.photo_model is not None:
            # Photo detections stay out of the generic registry; they only appear in this run's snapshot.
            models_snapshot.append(_photo_model_info(plan.photo_model))
            frames_for_bundle.extend(_photo_detected_frames(photo_detections))
        write_composite_bundle(
            recording_dir=rec_dir,
            analysis_source_id=plan.analysis_source_id,
            run=run_manifest,
            plan=plan,
            models=models_snapshot,
            child_runs=child_runs,
            decisions=decisions,
            evidences=all_evidences,
            sample_candidates=all_sample_candidates,
            filtered_objects=filtered_objects,
            detected_frames=frames_for_bundle,
            fixation_items=all_target_fixations,
            fixation_positions=fixation_positions,
        )

        if callable(progress):
            progress(total_units, total_units, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Done")))
        return run_manifest

    def _run_photo_pass(
        self,
        plan: AoiExecutionPlan,
        inputs: CompositeSourceInputs,
        fixations: Sequence[Any],
        *,
        frame_fetcher: Optional[Any],
        cancellation: Any | None,
        progress: Any | None,
    ) -> tuple[list[StrategyFixationEvidence], PhotoDetections]:
        """Run the frozen photo model over the target samples and score every target fixation."""
        if frame_fetcher is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO needs the video frames, but no frame fetcher was given.")),
            )
        ref = plan.photo_model
        if ref is None or self._photo_service is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO needs the photo model service and a frozen model revision.")),
            )
        manifest, weights = self._photo_service.open_for_plan(plan.project_id, ref)
        factory = self._photo_detector_factory or self._photo_service.load_detector

        frames: set[int] = set()
        points_by_frame: dict[int, list[tuple[float, float]]] = {}
        samples_by_fixation: dict[str, list[PhotoSample]] = {}
        for fixation in fixations:
            items: list[PhotoSample] = []
            for sid in inputs.fixation_to_samples.get(fixation.fixation_id, ()):
                sample = inputs.samples_by_id.get(sid)
                if sample is None:
                    continue
                valid = bool(sample.gaze_valid and sample.in_bounds)
                items.append(
                    PhotoSample(
                        frame_idx=sample.frame_idx,
                        t_us=sample.t_session_us,
                        x=sample.x_px,
                        y=sample.y_px,
                        valid=valid,
                    )
                )
                if valid:
                    frames.add(sample.frame_idx)
                    points_by_frame.setdefault(sample.frame_idx, []).append((sample.x_px, sample.y_px))
            samples_by_fixation[fixation.fixation_id] = items

        class_to_aoi = {class_id: aoi_id for aoi_id, class_id in ref.class_ids.items()}
        source_size = tuple(getattr(inputs, "image_size", (0, 0)) or (0, 0))
        frame_progress = None
        if callable(progress):
            frame_progress = lambda done, total: progress(done, max(1, total), f"frame {done}/{total}")  # noqa: E731

        detector = factory(manifest, weights)
        try:
            detections = detect_photo_objects(
                frame_indices=sorted(frames),
                frame_fetcher=frame_fetcher,
                detector=detector,
                revision_id=ref.revision_id,
                class_to_aoi=class_to_aoi,
                points_by_frame=points_by_frame,
                source_size=source_size if source_size[0] > 0 and source_size[1] > 0 else None,
                cancellation_check=lambda: _is_cancellation_requested(cancellation),
                progress=frame_progress,
            )
        finally:
            # Drop the only reference, then release unused cache blocks.
            del detector
            release_cuda_cache()

        logger.info(
            "photo_yolo_pass recording=%s frames=%d unreadable_frames=%d",
            plan.recording_id,
            len(frames),
            len(detections.unreadable_frames),
        )
        # Parent links of the whole library: a disabled or out-of-scope middle AOI still makes a chain.
        parent_of = {
            aoi.aoi_id: aoi.parent_aoi_id
            for aoi in self._library_service.list_aois(plan.project_id)
        }
        evidences: list[StrategyFixationEvidence] = []
        for fixation in fixations:
            evidences.extend(
                score_fixation(
                    samples_by_fixation[fixation.fixation_id],
                    hit_at=detections.hits_at,
                    unreadable_frames=detections.unreadable_frames,
                    parent_of=parent_of,
                    cutoff=plan.config.photo_yolo_min_score,
                    fixation_key=(
                        plan.recording_id,
                        plan.analysis_source_id,
                        plan.event_run_id or "default",
                        fixation.fixation_id,
                    ),
                    revision_id=ref.revision_id,
                )
            )
        return evidences, detections


