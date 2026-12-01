"""Source-pinned application service for stable YOLO V3 AOI Mapping.

This service owns production source/AOI resolution, run-scoped model lifetime,
phase orchestration, cancellation checkpoints, and atomic result publication.
It deliberately does not import Test_Mapping or modify V1/V2 artifacts.
"""
from __future__ import annotations

from contextlib import ExitStack
import csv
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

import cv2
import numpy as np
import pandas as pd

from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.asset_paths import software_root
from headgaze_v01.application.model_asset_import_service import (
    ASSET_KEY_DINOV2_CHECKPOINT,
    ASSET_KEY_SAM2_CHECKPOINT,
    ASSET_KEY_YOLO_CHECKPOINT,
)
from headgaze_v01.application.cuda_memory_policy import (
    build_aoi_v3_cuda_workload,
    build_cuda_memory_plan,
    degrade_aoi_v3_memory_plan,
)
from headgaze_v01.application.aoi.fixation.contracts import (
    WeightedMappingV3Config,
    WeightedMappingV3FixationResult,
    WeightedMappingV3PreparedScope,
    WeightedMappingV3Request,
    WeightedMappingV3Run,
)
from headgaze_v01.application.aoi.fixation.custom_yolo_provider import (
    CustomYoloProvider,
    CustomYoloTarget,
)
from headgaze_v01.application.aoi.fixation.weighted_context_v3 import (
    WeightedMappingV3ContextFailure,
    WeightedMappingV3ContextLoader,
)
from headgaze_v01.application.aoi.fixation.weighted_core_v3 import (
    apply_sparse_geometry_confidence_v3,
    reconcile_and_fuse_v3,
)
from headgaze_v01.application.aoi.fixation.weighted_pipeline_v3 import (
    run_bounded_deferred_rescue_v3,
    run_dino_coarse_v3,
    run_on_demand_lightglue_v3,
    run_phase3_yolo_proposals,
    run_saliency_proposals,
)
from headgaze_v01.application.aoi.fixation.weighted_runtime_v3 import (
    WeightedMappingV3ModelAssets,
    WeightedMappingV3Runtime,
    WeightedMappingV3RuntimeFailure,
    resolve_weighted_mapping_v3_device,
)
from headgaze_v01.application.aoi.fixation.weighted_stages_v3 import (
    build_phase2_rois_v3,
    select_candidate_frames_v3,
    spatial_shortlist_v3,
)
from headgaze_v01.application.aoi.library_service import AoiLibraryService
from headgaze_v01.application.aoi.models import AoiPhotoBackend
from headgaze_v01.application.aoi.reference_resolution import frame_defined_source_ids
from headgaze_v01.application.aoi.photo_asset_validation import validate_photo_reference_assets
from headgaze_v01.application.aoi.rle import decode_mask
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_write_dir
from headgaze_v01.infrastructure.cuda_memory import (
    cuda_admission_slot,
    is_cuda_oom,
    probe_cuda_memory,
    record_cuda_stage,
    release_cuda_temporaries,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path, ensure_path_budget


logger = logging.getLogger(__name__)
ProgressCallback = Callable[[int, int, str], None]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_json(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _path_under(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (OSError, ValueError):
        return False


def _text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    result = str(value).strip()
    return "" if result.casefold() in {"nan", "none", "null"} else result


def _first_value(row: Mapping[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        if name in row:
            value = row[name]
            if _text(value):
                return value
    return None


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = create_sibling_temp_path(path, operation="write AOI Mapping V3 artifact")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _masked_reference_crop(image_rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    binary = np.asarray(mask) > 0
    image = np.asarray(image_rgb, dtype=np.uint8)[..., :3]
    if image.ndim != 3 or binary.ndim != 2 or image.shape[:2] != binary.shape:
        raise ValueError("AOI reference image and mask dimensions must match")
    ys, xs = np.where(binary)
    if not len(xs):
        raise ValueError("AOI reference mask is empty")
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    crop = image[y0:y1, x0:x1].copy()
    crop[~binary[y0:y1, x0:x1]] = 0
    return crop


def _safe_artifact_component(value: str) -> str:
    """Return a fixed-width artifact key; the complete ID stays in metadata."""
    return f"a_{hashlib.sha256(str(value).encode('utf-8')).hexdigest()[:20]}"


class WeightedMappingV3ModelAssetResolver:
    """Resolve V3 assets from explicit overrides, environment, or defaults.

    Lookup order is verified import links (settings "model import" page) →
    environment variables (advanced usage) → packaged default.  Overrides are
    injected at construction; the runtime never writes environment variables.
    """

    def __init__(
        self,
        repository_root: str | Path | None = None,
        overrides: Mapping[str, str | Path] | None = None,
    ) -> None:
        self._explicit_repository_root = repository_root is not None
        self.repository_root = Path(repository_root).resolve() if repository_root else self._find_root()
        # Keys are stable asset keys ("assets:checkpoints/..."); values are
        # hash-verified local file paths persisted in the settings links.
        self._overrides = {
            str(key): Path(str(value))
            for key, value in (overrides or {}).items()
        }

    @staticmethod
    def _find_root() -> Path:
        # Application construction must not depend on provisioned checkpoint
        # files. Runtime preflight reports missing assets as structured errors.
        return software_root()

    @staticmethod
    def _override(environment_key: str, default: Path) -> Path:
        value = os.environ.get(environment_key, "").strip()
        return Path(value).expanduser().resolve() if value else default.resolve()

    def _linked(self, asset_key: str, environment_key: str, default: Path) -> Path:
        override = self._overrides.get(asset_key)
        if override is not None and str(override).strip():
            return override.expanduser().resolve()
        return self._override(environment_key, default)

    def resolve(self, config: WeightedMappingV3Config) -> WeightedMappingV3ModelAssets:
        from headgaze_v01.application.asset_paths import third_party_path

        third_party = self.repository_root / "assets" / "third_party"
        checkpoints = self.repository_root / "assets" / "checkpoints" / "aoi_mapping_v3"
        dino_default = (
            third_party / "dinov2" / "facebookresearch_dinov2_main"
            if self._explicit_repository_root
            else third_party_path("dinov2", "facebookresearch_dinov2_main")
        )
        sam2 = self._linked(
            ASSET_KEY_SAM2_CHECKPOINT,
            "HMET_SAM2_V3_CHECKPOINT",
            checkpoints / "sam2" / "sam2.1_hiera_tiny.pt",
        )
        return WeightedMappingV3ModelAssets(
            yolo_checkpoint=self._linked(
                ASSET_KEY_YOLO_CHECKPOINT,
                "HMET_YOLO_V3_CHECKPOINT",
                checkpoints / "yolo" / "yolo26n-seg.pt",
            ),
            dinov2_repository=self._override(
                "HMET_DINOV2_V3_REPOSITORY", dino_default
            ),
            dinov2_checkpoint=self._linked(
                ASSET_KEY_DINOV2_CHECKPOINT,
                "HMET_DINOV2_V3_CHECKPOINT",
                checkpoints / "dinov2" / "dinov2_vitb14_pretrain.pth",
            ),
            sam2_checkpoint=sam2,
        )


# Progress steps per run. Whole percents moved only once every ~30 fixations.
_PROGRESS_SCALE = 10_000
_PROGRESS_BEFORE_SAVE = 9_900


class _RunProgress:
    """Adapt phase-style unit progress to the existing TaskRunner callback."""

    def __init__(self, callback: ProgressCallback | None) -> None:
        self._callback = callback
        self._fixations_done = 0
        self._fixations_total = 0
        self._last_units = 0

    def _fixation_suffix(self) -> str:
        if self._fixations_total > 0:
            return f" · fixation {self._fixations_done}/{self._fixations_total}"
        return ""

    def phase(self, label: str) -> None:
        if self._callback is not None:
            self._callback(self._last_units, _PROGRESS_SCALE, f"{label}{self._fixation_suffix()}")

    def reserve_units(self, count: int, phase: str, fixation_id: str = "") -> None:
        """Emit a phase label. Progress is driven only by finished fixations, so ``count`` is unused."""
        _ = count
        self.phase(f"{phase} {fixation_id}".strip())

    def complete_unit(
        self,
        phase: str,
        fixation_id: str,
        *,
        completed: int | None = None,
        total: int | None = None,
        frame_index: int | None = None,
        count: int = 1,
    ) -> None:
        _ = count
        if phase == "FIXATION_COMPLETED" and completed is not None and total is not None:
            self._fixations_done = int(completed)
            self._fixations_total = int(total)
            units = int(self._fixations_done * _PROGRESS_SCALE / max(1, self._fixations_total))
            self._last_units = max(self._last_units, min(_PROGRESS_BEFORE_SAVE, units))
        suffix = f" {fixation_id}" if fixation_id else ""
        if completed is not None and total is not None:
            suffix += f" {completed}/{total}"
        if frame_index is not None:
            suffix += f" frame {int(frame_index)}"
        if self._callback is not None:
            self._callback(
                self._last_units, _PROGRESS_SCALE, f"{phase}{suffix}{self._fixation_suffix()}"
            )

    def finish(self) -> None:
        self._last_units = _PROGRESS_SCALE
        if self._callback is not None:
            self._callback(_PROGRESS_SCALE, _PROGRESS_SCALE, "COMPLETED")


class WeightedMappingV3Service:
    """Orchestrate one source-pinned stable V3 mapping run."""

    pipeline_name = "weighted_evidence_fusion_v3"
    run_schema_version = "v3_weighted_evidence_phase8_v1"

    def __init__(
        self,
        store: FilesystemStore,
        *,
        analysis_source_service: Any | None = None,
        aoi_library_service: AoiLibraryService | None = None,
        model_asset_resolver: Any | None = None,
        runtime_factory: Callable[..., WeightedMappingV3Runtime] | None = None,
    ) -> None:
        self._store = store
        self._analysis_source_service = analysis_source_service
        self._aoi_library_service = aoi_library_service or AoiLibraryService(store)
        self._model_asset_resolver = model_asset_resolver or WeightedMappingV3ModelAssetResolver()
        self._runtime_factory = runtime_factory or WeightedMappingV3Runtime

    def prepare_weighted_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: WeightedMappingV3Config | Mapping[str, Any] | None = None,
        event_run_id: str | None = None,
        aoi_ids: Sequence[str] | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ) -> WeightedMappingV3PreparedScope:
        """Resolve and validate a V3 run scope without creating run artifacts."""
        if aoi_ids is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "V3 preparation requires explicit AOI IDs; an empty scope cannot expand to the whole library.",
                recoverable=True,
            )
        request = WeightedMappingV3Request(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            event_run_id=event_run_id,
            aoi_ids=tuple(aoi_ids),
            fixation_ids=tuple(fixation_ids) if fixation_ids is not None else None,
            frame_range=frame_range,
            config=config or WeightedMappingV3Config(),
        )
        if request.config.generate_overlay:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Stable V3 software output does not support overlay generation yet.",
                recoverable=True,
            )
        prepared, _source_bundle, _source_items = self._build_prepared_scope(request)
        return prepared

    def _build_prepared_scope(
        self,
        request: WeightedMappingV3Request,
    ) -> tuple[WeightedMappingV3PreparedScope, "_V3SourceBundle", list[dict[str, Any]]]:
        if request.aoi_ids is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "V3 preparation requires explicit AOI IDs.",
                recoverable=True,
            )
        source_bundle = self._resolve_source_bundle(request)
        source_items = self._scope_fixations(source_bundle.fixation_items, request)
        if not source_items:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "No source-pinned fixations remain in the requested V3 mapping scope.",
                recoverable=True,
            )
        _references, reference_records, _display_names = self._snapshot_aoi_references(
            request,
            source_bundle,
            None,
        )
        reference_aoi_ids = tuple(dict.fromkeys(
            str(row.get("aoi_id") or "") for row in reference_records
            if str(row.get("aoi_id") or "")
        ))
        try:
            device = resolve_weighted_mapping_v3_device(request.config.device)
        except WeightedMappingV3RuntimeFailure as exc:
            raise HeadGazeError(
                ErrorCode.FIXATION_ATTRIBUTION_UNAVAILABLE,
                f"YOLO V3 CUDA preflight failed: {exc.message}",
                recoverable=True,
                message_params={"v3_failure_code": exc.code, **dict(exc.details)},
            ) from exc
        prepared = WeightedMappingV3PreparedScope(
            project_id=request.project_id,
            recording_id=request.recording_id,
            analysis_source_id=source_bundle.analysis_source_id,
            analysis_source_kind=source_bundle.analysis_source_kind,
            source_video_sha256=source_bundle.source_video_sha256,
            event_run_id=source_bundle.event_run_id,
            transfer_run_id=source_bundle.transfer_run_id,
            alignment_id=source_bundle.alignment_id,
            event_projection_id=source_bundle.event_projection_id,
            aoi_ids=reference_aoi_ids,
            reference_count=len(reference_records),
            reference_scope_sha256=self._reference_scope_sha256(reference_records),
            fixation_count=len(source_items),
            device_resolved=device.resolved,
        )
        return prepared, source_bundle, source_items

    def run_weighted_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: WeightedMappingV3Config | Mapping[str, Any] | None = None,
        progress: ProgressCallback | None = None,
        cancellation: Any | None = None,
        event_run_id: str | None = None,
        aoi_ids: Sequence[str] | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
        prepared_scope: WeightedMappingV3PreparedScope | Mapping[str, Any] | None = None,
        child_execution_context: Any | None = None,
    ) -> WeightedMappingV3Run:
        expected_scope = self._coerce_prepared_scope(prepared_scope)
        pinned_event_run_id = event_run_id
        if expected_scope is not None and expected_scope.analysis_source_kind == "original_scene":
            pinned_event_run_id = expected_scope.event_run_id
        request = WeightedMappingV3Request(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            event_run_id=pinned_event_run_id,
            aoi_ids=tuple(aoi_ids) if aoi_ids is not None else None,
            fixation_ids=tuple(fixation_ids) if fixation_ids is not None else None,
            frame_range=frame_range,
            config=config or WeightedMappingV3Config(),
        )
        cfg = request.config
        if cfg.generate_overlay:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Stable V3 software output does not support overlay generation yet; disable generate_overlay and retry.",
                recoverable=True,
                suggested_action="Use the existing Review video overlay after the mapping run, or keep generate_overlay disabled.",
            )

        progress_state = _RunProgress(progress)
        with ExitStack() as admission_stack:
            admission_stack.enter_context(cuda_admission_slot("aoi_weighted_v3"))
            self._check_cancellation(cancellation)
            if expected_scope is not None:
                actual_scope, source_bundle, source_items = self._build_prepared_scope(request)
                if actual_scope.to_dict() != expected_scope.to_dict():
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        "AOI Mapping inputs changed after preparation. Inspect the inputs again before running.",
                        recoverable=True,
                        message_params={
                            "prepared_scope": expected_scope.to_dict(),
                            "current_scope": actual_scope.to_dict(),
                        },
                    )
                resolved_device_str = expected_scope.device_resolved
            else:
                source_bundle = self._resolve_source_bundle(request)
                source_items = self._scope_fixations(source_bundle.fixation_items, request)
                if not source_items:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_FOUND,
                        "No source-pinned fixations remain in the requested V3 mapping scope.",
                        recoverable=True,
                    )
                try:
                    resolved_device_str = resolve_weighted_mapping_v3_device(cfg.device).resolved
                except WeightedMappingV3RuntimeFailure as exc:
                    if self._runtime_factory is WeightedMappingV3Runtime:
                        raise self._translate_runtime_failure(exc) from exc
                    resolved_device_str = (
                        "cuda" if str(cfg.device).strip().lower().startswith("cuda") else "cpu"
                    )

            run_token = uuid.uuid4().hex[:12]
            run_id = f"weighted_v3_{run_token}"
            recording_dir = self._store.recording_path(request.project_id, request.recording_id)
            aoi_root = source_aoi_write_dir(
                recording_dir, request.analysis_source_id, create=False
            )
            # Keep the complete logical identity in run.json, while using a short
            # path-only leaf for Windows-safe V3 output storage.
            incomplete_dir = aoi_root / f"v3_{run_token}.tmp"
            final_dir = aoi_root / f"v3_{run_token}"
            sample_component = _safe_artifact_component("path-budget-preflight")
            planned_paths = [
                aoi_root / "source_namespace.json",
                incomplete_dir,
                final_dir,
                incomplete_dir / "ref" / f"{sample_component}.s.png",
                incomplete_dir / "ref" / f"{sample_component}.m.png",
                incomplete_dir / "fx" / f"{sample_component}.json",
                incomplete_dir / "fx" / ".tmp_12345678.tmp.json",
                final_dir / "ref" / f"{sample_component}.s.png",
                final_dir / "ref" / f"{sample_component}.m.png",
                final_dir / "fx" / f"{sample_component}.json",
            ]
            for leaf in (
                "results.csv",
                "results.json",
                "fixation_results.json",
                "frame_index.csv",
                "fixation_aoi_matches.csv",
                "fixation_attributions.csv",
                "reference_snapshot.json",
                "fixation_result_index.json",
                "artifact_index.json",
                "run.json",
                "manifest.json",
            ):
                target = incomplete_dir / leaf
                planned_paths.extend(
                    (
                        target,
                        target.parent / f".tmp_12345678.tmp{target.suffix}",
                        final_dir / leaf,
                    )
                )
            ensure_path_budget(planned_paths, operation="AOI Mapping V3 output preflight")

            assets = self._resolve_model_assets(cfg)
            initial_cuda_snapshot = probe_cuda_memory(
                resolved_device_str,
                requested_device=str(cfg.device),
            )
            cuda_workload = build_aoi_v3_cuda_workload(
                requested_device=str(cfg.device),
                resolved_device=str(resolved_device_str),
                fixation_count=len(source_items),
                requested_dino_batch_size=cfg.dino_batch_size,
                enable_lightglue=cfg.enable_lightglue,
                enable_sam_fallback=cfg.enable_sam_fallback,
            )
            initial_memory_plan = build_cuda_memory_plan(initial_cuda_snapshot, cuda_workload)
            current_memory_plan = initial_memory_plan
            cuda_stage_diagnostics: list[dict[str, Any]] = []
            if (
                str(resolved_device_str).startswith("cuda")
                and (
                    initial_cuda_snapshot.available
                    or self._runtime_factory is WeightedMappingV3Runtime
                    or initial_cuda_snapshot.status not in {"cuda_unavailable", "torch_missing", "cpu_selected"}
                )
                and not current_memory_plan.can_initialize_required
            ):
                raise HeadGazeError(
                    ErrorCode.FIXATION_ATTRIBUTION_UNAVAILABLE,
                    current_memory_plan.reason_message
                    or "Insufficient free CUDA VRAM for Stable YOLO V3 AOI Mapping.",
                    recoverable=True,
                    suggested_action="Close other GPU tasks, pause video preview, or switch device to CPU and retry.",
                    message_params={
                        "v3_failure_code": "CUDA_VRAM_INSUFFICIENT",
                        "cuda_memory_snapshot": initial_cuda_snapshot.to_dict(),
                        "cuda_memory_plan": current_memory_plan.to_dict(),
                    },
                )

            runtime: WeightedMappingV3Runtime | None = None
            context_loader: WeightedMappingV3ContextLoader | None = None
            source_aoi_write_dir(recording_dir, request.analysis_source_id)
            try:
                aoi_root.mkdir(parents=True, exist_ok=True)
                incomplete_dir.mkdir(parents=True, exist_ok=False)
            except OSError as error:
                if getattr(error, "winerror", None) == 206:
                    ensure_path_budget(planned_paths, operation="AOI Mapping V3 output preflight")
                raise
            started_at = _utc_now()
            started_timer = time.perf_counter()
            fixation_results: list[WeightedMappingV3FixationResult] = []
            fixation_artifact_records: list[dict[str, str]] = []
            timing_rows: list[dict[str, float]] = []
            stage_timing_summary = _new_stage_timing_summary()
            routing_count_totals = {
                action: 0 for action in ("USE_EXISTING", "VERIFY", "DEFER", "UNAVAILABLE")
            }
            reference_metadata: list[dict[str, Any]] = []
            excluded_aois: list[dict[str, Any]] = []
            source_input_manifest = source_bundle.to_manifest()
            status = "FAILED"

            try:
                self._check_cancellation(cancellation)
                references, reference_metadata, aoi_id_by_label = self._snapshot_aoi_references(
                    request,
                    source_bundle,
                    incomplete_dir,
                    excluded_sink=excluded_aois,
                )
                if (
                    expected_scope is not None
                    and self._reference_scope_sha256(reference_metadata)
                    != expected_scope.reference_scope_sha256
                ):
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        "AOI references changed after preparation. Inspect the inputs again before running.",
                        recoverable=True,
                    )
                reference_snapshot_sha = _sha256_json(reference_metadata)
                reference_snapshot_id = f"v3ref_{reference_snapshot_sha[:16]}"
                _atomic_json(
                    incomplete_dir / "reference_snapshot.json",
                    {
                        "reference_snapshot_id": reference_snapshot_id,
                        "reference_snapshot_sha256": reference_snapshot_sha,
                        "analysis_source_id": request.analysis_source_id,
                        "references": reference_metadata,
                    },
                )

                progress_state.phase("INITIALIZING_MODELS")
                init_stage_started = time.perf_counter()
                try:
                    runtime = self._runtime_factory(
                        cfg,
                        assets,
                        references=references,
                        memory_plan=current_memory_plan,
                    )
                except TypeError:
                    runtime = self._runtime_factory(cfg, assets, references=references)
                    if hasattr(runtime, "memory_plan"):
                        runtime.memory_plan = current_memory_plan
                runtime.initialize()
                after_init_snapshot = probe_cuda_memory(
                    getattr(runtime, "device", resolved_device_str),
                    requested_device=str(cfg.device),
                    torch_module=getattr(runtime, "torch", None),
                )
                cuda_stage_diagnostics.append(
                    record_cuda_stage(
                        "initialize_models",
                        before=initial_cuda_snapshot,
                        after=after_init_snapshot,
                        elapsed_sec=time.perf_counter() - init_stage_started,
                        input_meta={"component_residency": dict(getattr(runtime, "component_residency", {}))},
                    )
                )
                runtime_manifest = runtime.model_manifest()
                context_loader = WeightedMappingV3ContextLoader(
                    source_bundle.video_path,
                    source_items,
                    selected_fixation_ids=[row["short_id"] for row in source_items],
                    expected_source_size=source_bundle.expected_source_size,
                )
                progress_state.reserve_units(len(source_items) * 5, "V3 fixations")

                custom_yolo_targets = [
                    CustomYoloTarget(
                        aoi_id=str(ref["aoi_id"]),
                        aoi_name=str(ref["aoi"]),
                        model_weights_path=Path(ref["model_weights_path"]),
                        model_revision_id=str(ref["photo_model_revision_id"]),
                        model_sha256=ref.get("photo_model_sha256"),
                        conf_threshold=cfg.conf_threshold,
                        device=str(runtime.device) if runtime and hasattr(runtime, "device") else None,
                    )
                    for ref in references
                    if ref.get("photo_backend") == "CUSTOM_YOLO_SEG" and ref.get("model_weights_path")
                ]
                custom_yolo_provider = (
                    getattr(self, "_custom_yolo_provider", None) or CustomYoloProvider()
                    if custom_yolo_targets
                    else None
                )

                for fixation_number, source_row in enumerate(source_items, start=1):
                    self._check_cancellation(cancellation)
                    fixation_id = str(source_row["fixation_id"])
                    short_id = str(source_row["short_id"])
                    progress_state.phase(f"PROCESSING_FIXATION_{short_id}")
                    timings: dict[str, float] = {}

                    for attempt in range(2):
                        try:
                            self._check_cancellation(cancellation)
                            timings = {}

                            stage_started = time.perf_counter()
                            context = context_loader.build_fixation_context(short_id)
                            timings["P0"] = time.perf_counter() - stage_started
                            p0_metrics = dict(context_loader.last_fixation_diagnostics)

                            stage_started = time.perf_counter()
                            candidates = select_candidate_frames_v3(context, cfg)
                            timings["P1"] = time.perf_counter() - stage_started

                            stage_started = time.perf_counter()
                            rois = build_phase2_rois_v3(context, candidates, cfg)
                            timings["P2"] = time.perf_counter() - stage_started

                            def proposal_progress(done: int, total: int, frame_index: int) -> None:
                                self._check_cancellation(cancellation)
                                progress_state.complete_unit(
                                    "P3/P4 YOLO", short_id,
                                    completed=done, total=total, frame_index=frame_index,
                                )

                            stage_started = time.perf_counter()
                            if getattr(cfg, "reference_candidate_mode", "saliency") == "yolo_sam":
                                phase4, proposal_stats = run_phase3_yolo_proposals(
                                    rois,
                                    runtime,
                                    cfg,
                                    progress_callback=proposal_progress,
                                    custom_yolo_provider=custom_yolo_provider,
                                    custom_yolo_targets=custom_yolo_targets,
                                )
                            else:
                                # Historical Frame-AOI path: gaze-centered
                                # saliency rings, no detector model involved.
                                phase4, proposal_stats = run_saliency_proposals(
                                    rois,
                                    cfg,
                                    progress_callback=proposal_progress,
                                )
                            timings["P3_P4_YOLO"] = time.perf_counter() - stage_started
                            self._check_cancellation(cancellation)

                            stage_started = time.perf_counter()
                            p4s, p4s_audit = spatial_shortlist_v3(phase4, cfg)
                            timings["P4S"] = time.perf_counter() - stage_started

                            self._check_cancellation(cancellation)
                            progress_state.phase(f"P5C_DINO {short_id}")
                            stage_started = time.perf_counter()
                            try:
                                dino_rows, dino_stats = run_dino_coarse_v3(
                                    p4s, runtime.dino, cfg,
                                    memory_plan=current_memory_plan,
                                    progress=progress_state, fixation_id=short_id,
                                )
                            except TypeError:
                                dino_rows, dino_stats = run_dino_coarse_v3(
                                    p4s, runtime.dino, cfg,
                                    progress=progress_state, fixation_id=short_id,
                                )
                            if (
                                dino_stats.get("oom_fallback_chunks", 0) > 0
                                and current_memory_plan.dino_effective_batch_size > 1
                            ):
                                degraded_plan = degrade_aoi_v3_memory_plan(
                                    current_memory_plan,
                                    stage="dino_batch_oom",
                                    reason="dino_batch_oom",
                                )
                                if degraded_plan is not None:
                                    current_memory_plan = degraded_plan
                                if hasattr(runtime, "memory_plan"):
                                    runtime.memory_plan = current_memory_plan
                            timings["P5C_DINO"] = time.perf_counter() - stage_started

                            self._check_cancellation(cancellation)
                            progress_state.phase(f"P5V_LightGlue {short_id}")
                            stage_started = time.perf_counter()
                            local_rows = run_on_demand_lightglue_v3(
                                p4s,
                                p4s_audit,
                                dino_rows,
                                runtime,
                                cfg,
                                progress=progress_state,
                                fixation_id=short_id,
                            )
                            timings["P5V_Initial"] = time.perf_counter() - stage_started

                            stage_started = time.perf_counter()
                            frame_rows, preliminary_fusion = reconcile_and_fuse_v3(
                                p4s,
                                p4s_audit,
                                dino_rows,
                                local_rows,
                                cfg,
                                fixation_frame_count=len(context.frame_indices),
                            )
                            timings["P6_P7_InitialFusion"] = time.perf_counter() - stage_started

                            self._check_cancellation(cancellation)
                            stage_started = time.perf_counter()
                            local_rows, rescue_audit = run_bounded_deferred_rescue_v3(
                                p4s,
                                p4s_audit,
                                dino_rows,
                                local_rows,
                                runtime,
                                cfg,
                                preliminary_fusion,
                                fixation_id=short_id,
                                progress=progress_state,
                            )
                            timings["P5V_Rescue"] = time.perf_counter() - stage_started

                            stage_started = time.perf_counter()
                            frame_rows, fusion = reconcile_and_fuse_v3(
                                p4s,
                                p4s_audit,
                                dino_rows,
                                local_rows,
                                cfg,
                                fixation_frame_count=len(context.frame_indices),
                            )
                            fusion = apply_sparse_geometry_confidence_v3(
                                frame_rows, fusion, cfg, local_rows
                            )
                            timings["P6_P7_FinalFusion"] = time.perf_counter() - stage_started

                            fusion["evidence_scheduling_audit"] = {
                                "strategy_version": "v3_evidence_scheduling_v1",
                                "initial_final": preliminary_fusion.get("final", {}),
                                "rescue": rescue_audit,
                                "routing_counts": {
                                    action: sum(row.get("routing_action") == action for row in local_rows)
                                    for action in ("USE_EXISTING", "VERIFY", "DEFER", "UNAVAILABLE")
                                },
                            }
                            fixation_result = self._fixation_result(
                                request,
                                source_bundle,
                                fixation_id,
                                context.frame_start,
                                context.frame_end,
                                fusion,
                                aoi_id_by_label,
                            )
                            break
                        except Exception as exc:
                            runtime_device = str(getattr(runtime, "device_name", resolved_device_str))
                            runtime_torch = getattr(runtime, "torch", None)
                            if runtime_device.startswith("cuda") and is_cuda_oom(
                                exc, torch_module=runtime_torch
                            ):
                                before_oom_snap = probe_cuda_memory(
                                    getattr(runtime, "device", runtime_device),
                                    requested_device=str(cfg.device),
                                    torch_module=runtime_torch,
                                )
                                if attempt == 0:
                                    unloaded = (
                                        runtime.unload_optional_gpu_components(
                                            reason=f"fixation_{short_id}_cuda_oom"
                                        )
                                        if hasattr(runtime, "unload_optional_gpu_components")
                                        else []
                                    )
                                    release_cuda_temporaries(
                                        runtime_torch,
                                        device=getattr(runtime, "device", runtime_device),
                                    )
                                    degraded_plan = degrade_aoi_v3_memory_plan(
                                        current_memory_plan,
                                        stage="fixation_oom",
                                        reason=str(exc),
                                    )
                                    if degraded_plan is not None:
                                        current_memory_plan = degraded_plan
                                    if hasattr(runtime, "memory_plan"):
                                        runtime.memory_plan = current_memory_plan
                                    after_oom_snap = probe_cuda_memory(
                                        getattr(runtime, "device", runtime_device),
                                        requested_device=str(cfg.device),
                                        torch_module=runtime_torch,
                                    )
                                    cuda_stage_diagnostics.append(
                                        record_cuda_stage(
                                            f"fixation_{short_id}_oom_retry",
                                            before=before_oom_snap,
                                            after=after_oom_snap,
                                            elapsed_sec=0.0,
                                            input_meta={
                                                "fixation_id": fixation_id,
                                                "unloaded_components": list(unloaded),
                                            },
                                            degraded=True,
                                            retried=True,
                                            fallback_action="unload_optional_gpu_components",
                                            notes=str(exc),
                                        )
                                    )
                                    continue
                                release_cuda_temporaries(
                                    runtime_torch,
                                    device=getattr(runtime, "device", runtime_device),
                                )
                                after_oom_snap = probe_cuda_memory(
                                    getattr(runtime, "device", runtime_device),
                                    requested_device=str(cfg.device),
                                    torch_module=runtime_torch,
                                )
                                cuda_stage_diagnostics.append(
                                    record_cuda_stage(
                                        f"fixation_{short_id}_oom_fatal",
                                        before=before_oom_snap,
                                        after=after_oom_snap,
                                        elapsed_sec=0.0,
                                        input_meta={"fixation_id": fixation_id, "error": str(exc)},
                                        degraded=True,
                                        retried=False,
                                        fallback_action="abort_after_retry_oom",
                                        notes=str(exc),
                                    )
                                )
                                raise HeadGazeError(
                                    ErrorCode.FIXATION_ATTRIBUTION_UNAVAILABLE,
                                    f"CUDA out of memory while processing fixation {fixation_id} after unloading optional GPU models: {exc}",
                                    recoverable=True,
                                    suggested_action="Close other GPU tasks, pause video preview, or switch device to CPU and retry.",
                                    message_params={
                                        "v3_failure_code": "FIXATION_CUDA_OOM",
                                        "fixation_id": fixation_id,
                                        "cuda_memory_plan": current_memory_plan.to_dict(),
                                        "cuda_stage_diagnostics": list(cuda_stage_diagnostics),
                                    },
                                ) from exc
                            raise

                    fixation_results.append(fixation_result)
                    timing_rows.append(timings)
                    _accumulate_stage_timings(stage_timing_summary, timings)
                    _accumulate_proposal_counters(stage_timing_summary, proposal_stats)
                    for action in routing_count_totals:
                        routing_count_totals[action] += sum(
                            row.get("routing_action") == action for row in local_rows
                        )
                    fixation_artifact_records.append(self._write_fixation_artifact(
                        incomplete_dir,
                        fixation_result,
                        fusion,
                        frame_rows,
                        p0_metrics,
                        proposal_stats,
                        dino_stats,
                        local_rows,
                        timings if cfg.include_timing_details else None,
                        cfg.include_per_fixation_diagnostics,
                    ))
                    progress_state.complete_unit(
                        "FIXATION_COMPLETED", short_id,
                        completed=fixation_number, total=len(source_items),
                    )

                self._check_cancellation(cancellation)
                if hasattr(runtime, "model_manifest") and callable(runtime.model_manifest):
                    runtime_manifest = runtime.model_manifest()
                completed_at = _utc_now()
                runtime_seconds = time.perf_counter() - started_timer
                counts = self._run_counts(fixation_results, references, routing_count_totals)
                artifacts = self._write_run_artifacts(
                    incomplete_dir,
                    request,
                    source_bundle,
                    fixation_results,
                    fixation_artifact_records,
                    counts,
                    cfg,
                    runtime_manifest,
                    reference_snapshot_id,
                    reference_snapshot_sha,
                    started_at,
                    completed_at,
                    runtime_seconds,
                    timing_rows if cfg.include_timing_details else None,
                    run_id,
                    cuda_diagnostics={
                        "cuda_memory_snapshot_initial": initial_cuda_snapshot.to_dict(),
                        "cuda_memory_plan_initial": initial_memory_plan.to_dict(),
                        "cuda_memory_plan_final": current_memory_plan.to_dict(),
                        "cuda_stage_diagnostics": list(cuda_stage_diagnostics),
                    },
                    child_execution_context=child_execution_context,
                    stage_timing_summary=_stage_timing_summary_payload(
                        stage_timing_summary, routing_count_totals
                    ),
                    excluded_aois=excluded_aois,
                )
                incomplete_dir.replace(final_dir)
                status = "COMPLETED"
                progress_state.finish()
                return WeightedMappingV3Run(
                    run_id=run_id,
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    status=status,
                    output_dir=str(final_dir),
                    analysis_source_id=request.analysis_source_id,
                    analysis_source_kind=source_bundle.analysis_source_kind,
                    event_run_id=source_bundle.event_run_id,
                    total_fixations=len(source_bundle.fixation_items),
                    fixation_count=len(fixation_results),
                    matched_count=counts["matched_count"],
                    ambiguous_count=counts["ambiguous_count"],
                    not_matched_count=counts["not_matched_count"],
                    mean_geometry_score=counts["mean_geometry_score"],
                    high_confidence_count=counts["high_confidence_count"],
                    medium_confidence_count=counts["medium_confidence_count"],
                    low_confidence_count=counts["low_confidence_count"],
                    aoi_ids=tuple(reference["aoi_id"] for reference in references_by_aoi(references)),
                    per_aoi_counts=counts["per_aoi_counts"],
                    summary={
                        "status_counts": {
                            "MATCHED": counts["matched_count"],
                            "AMBIGUOUS": counts["ambiguous_count"],
                            "NOT_MATCHED": counts["not_matched_count"],
                        },
                        "source_scope": source_input_manifest,
                        "routing_counts": counts["routing_counts"],
                        "fixation_results": [result.to_dict() for result in fixation_results],
                        "excluded_aois": [dict(row) for row in excluded_aois],
                    },
                    runtime_seconds=runtime_seconds,
                    model_profile_id=cfg.model_profile_id,
                    device_resolved=runtime.device_name,
                    config_snapshot=cfg.to_dict(),
                    source_video_sha256=source_bundle.source_video_sha256,
                    transfer_run_id=source_bundle.transfer_run_id,
                    alignment_id=source_bundle.alignment_id,
                    event_projection_id=source_bundle.event_projection_id,
                    reference_snapshot_id=reference_snapshot_id,
                    reference_snapshot_sha256=reference_snapshot_sha,
                    results_csv_path=str(final_dir / artifacts["results_csv"]),
                    results_json_path=str(final_dir / artifacts["results_json"]),
                    fixation_results_path=str(final_dir / artifacts["fixation_results"]),
                    frame_index_csv_path=str(final_dir / artifacts["frame_index_csv"]),
                    matches_csv_path=str(final_dir / artifacts["matches_csv"]),
                    run_manifest_path=str(final_dir / "run.json"),
                    artifact_index_path=str(final_dir / "artifact_index.json"),
                    fixations=tuple(fixation_results),
                )
            except Exception as exc:
                cancelled = self._is_cancellation_requested(cancellation)
                status = "CANCELLED" if cancelled else "FAILED"
                if incomplete_dir.is_dir():
                    try:
                        _atomic_json(
                            incomplete_dir / "run.json",
                            {
                                "run_id": run_id,
                                "pipeline": self.pipeline_name,
                                "status": status,
                                "project_id": request.project_id,
                                "recording_id": request.recording_id,
                                "analysis_source_id": request.analysis_source_id,
                                "created_at_utc": started_at,
                                "failed_at_utc": _utc_now(),
                                "error_type": type(exc).__name__,
                                "error_code": getattr(exc, "code", None),
                                "error": str(exc),
                                "cuda_memory_snapshot_initial": initial_cuda_snapshot.to_dict(),
                                "cuda_memory_plan_initial": initial_memory_plan.to_dict(),
                                "cuda_memory_plan_final": current_memory_plan.to_dict(),
                                "cuda_stage_diagnostics": list(cuda_stage_diagnostics),
                            },
                        )
                    except Exception:
                        logger.exception("Failed to write V3 failure manifest for %s", run_id)
                translated = self._translate_runtime_failure(exc)
                if translated is exc:
                    raise
                raise translated from exc
            finally:
                if context_loader is not None:
                    context_loader.close()
                if runtime is not None:
                    runtime.close()

    def _resolve_model_assets(self, config: WeightedMappingV3Config) -> WeightedMappingV3ModelAssets:
        resolver = self._model_asset_resolver
        try:
            assets = resolver.resolve(config) if callable(getattr(resolver, "resolve", None)) else resolver(config)
        except Exception as exc:
            raise HeadGazeError(
                ErrorCode.FIXATION_ATTRIBUTION_UNAVAILABLE,
                f"V3 model assets could not be resolved: {type(exc).__name__}: {exc}",
                recoverable=True,
                suggested_action="Configure HMET_*_V3_CHECKPOINT paths or restore the Software model assets under software/assets.",
            ) from exc
        if not isinstance(assets, WeightedMappingV3ModelAssets):
            raise TypeError("V3 model asset resolver must return WeightedMappingV3ModelAssets")
        return assets

    @staticmethod
    def _coerce_prepared_scope(
        value: WeightedMappingV3PreparedScope | Mapping[str, Any] | None,
    ) -> WeightedMappingV3PreparedScope | None:
        if value is None:
            return None
        if isinstance(value, WeightedMappingV3PreparedScope):
            return value
        if not isinstance(value, Mapping):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Prepared V3 scope must be a validated preparation result.",
                recoverable=True,
            )
        try:
            return WeightedMappingV3PreparedScope(
                project_id=str(value["project_id"]),
                recording_id=str(value["recording_id"]),
                analysis_source_id=str(value["analysis_source_id"]),
                analysis_source_kind=str(value["analysis_source_kind"]),
                source_video_sha256=str(value["source_video_sha256"]),
                event_run_id=value.get("event_run_id"),
                transfer_run_id=value.get("transfer_run_id"),
                alignment_id=value.get("alignment_id"),
                event_projection_id=value.get("event_projection_id"),
                aoi_ids=tuple(value["aoi_ids"]),
                reference_count=int(value["reference_count"]),
                reference_scope_sha256=str(value["reference_scope_sha256"]),
                fixation_count=int(value["fixation_count"]),
                device_resolved=str(value["device_resolved"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Prepared V3 scope is incomplete or invalid: {exc}",
                recoverable=True,
            ) from exc

    @staticmethod
    def _reference_scope_sha256(records: Sequence[Mapping[str, Any]]) -> str:
        stable_fields = (
            "reference_id",
            "aoi_id",
            "aoi_label",
            "variant_id",
            "reference_type",
            "source_recording_id",
            "analysis_source_id",
            "analysis_source_kind",
            "transfer_run_id",
            "alignment_id",
            "event_projection_id",
            "source_sha256",
            "mask_sha256",
        )
        return _sha256_json([
            {name: row.get(name) for name in stable_fields}
            for row in records
        ])

    def _resolve_source_bundle(self, request: WeightedMappingV3Request) -> "_V3SourceBundle":
        if self._analysis_source_service is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "The analysis-source resolver is not configured for stable V3 mapping.",
                recoverable=True,
            )
        source = self._analysis_source_service.resolve_source(
            ResolveAnalysisSourceRequest(
                project_id=request.project_id,
                recording_id=request.recording_id,
                source_id=request.analysis_source_id,
            )
        )
        actual_source_id = str(getattr(source, "source_id", "") or "")
        actual_source_kind = str(getattr(source, "kind", "") or "")
        if actual_source_id != request.analysis_source_id:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "Resolved analysis source identity does not match the V3 request.",
                message_params={"requested_source_id": request.analysis_source_id, "resolved_source_id": actual_source_id},
            )
        if request.analysis_source_kind and request.analysis_source_kind != actual_source_kind:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Resolved analysis source kind does not match the V3 request.",
                message_params={"requested_source_kind": request.analysis_source_kind, "resolved_source_kind": actual_source_kind},
            )
        if actual_source_kind not in {"original_scene", "synced_external"}:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Stable V3 mapping does not support analysis source kind '{actual_source_kind}'.",
            )
        if int(getattr(source, "frame_index_base", 0) or 0) != 0:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Stable V3 requires zero-based source frame indices.",
                message_params={"frame_index_base": getattr(source, "frame_index_base", None)},
            )
        video_value = getattr(source, "video_path", None)
        video_path = Path(str(video_value or "")).expanduser().resolve()
        if not video_path.is_file() or video_path.is_symlink():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Resolved analysis-source video is missing or is a symlink: {video_path}",
                recoverable=True,
            )

        recording_dir = self._store.recording_path(request.project_id, request.recording_id)
        if actual_source_kind == "original_scene":
            event_run_id, fixation_items, source_inputs = self._resolve_original_event_inputs(
                recording_dir,
                request.event_run_id,
            )
        else:
            fixation_items, source_inputs = self._resolve_external_event_inputs(
                request.project_id,
                request.recording_id,
                request.analysis_source_id,
            )
            # The Sync source owns its event projection. A Page6 source ID is
            # not an event-run ID and must not be persisted as one.
            event_run_id = _text(getattr(source, "event_run_id", None)) or None

        if not fixation_items:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"No source-pinned fixation rows are available for source '{request.analysis_source_id}'.",
                recoverable=True,
            )
        source_sha = _text(getattr(source, "video_sha256", None)) or _sha256_file(video_path)
        expected_width = int(getattr(source, "width_px", 0) or 0)
        expected_height = int(getattr(source, "height_px", 0) or 0)
        expected_size = (expected_width, expected_height) if expected_width > 0 and expected_height > 0 else None
        return _V3SourceBundle(
            source=source,
            video_path=video_path,
            analysis_source_id=actual_source_id,
            analysis_source_kind=actual_source_kind,
            event_run_id=event_run_id,
            fixation_items=tuple(fixation_items),
            source_video_sha256=source_sha,
            expected_source_size=expected_size,
            transfer_run_id=_text(getattr(source, "transfer_run_id", None)) or None,
            alignment_id=_text(getattr(source, "alignment_id", None)) or None,
            event_projection_id=_text(getattr(source, "event_projection_id", None)) or None,
            source_inputs=source_inputs,
        )

    def _resolve_original_event_inputs(
        self,
        recording_dir: Path,
        requested_event_run_id: str | None,
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        events_root = Path(recording_dir) / "derived" / "events"
        if requested_event_run_id:
            event_run_id = str(requested_event_run_id).strip()
            event_dir = events_root / event_run_id
            if Path(event_run_id).name != event_run_id or event_run_id in {".", ".."}:
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "event_run_id must be a plain run ID.")
            candidates = [event_dir]
        else:
            candidates = []
            if events_root.is_dir():
                for candidate in events_root.iterdir():
                    if not candidate.is_dir() or candidate.name.startswith("."):
                        continue
                    manifest_path = candidate / "run.json"
                    try:
                        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError, TypeError):
                        continue
                    # Legacy runs (pre event_run/v2) carry no explicit
                    # status; treat a missing status as completed so they
                    # stay selectable. Artifact presence is still enforced
                    # below (fixations.csv + gaze_samples_labeled.parquet).
                    if str(manifest.get("status") or "completed").upper() in {"COMPLETED", "SUCCEEDED", "SUCCESS"}:
                        candidates.append(candidate)
            candidates.sort(
                key=lambda path: (
                    (path / "run.json").stat().st_mtime_ns if (path / "run.json").is_file() else 0,
                    path.name,
                ),
                reverse=True,
            )
        event_dir = next(
            (
                path for path in candidates
                if path.is_dir()
                and not path.is_symlink()
                and (path / "fixations.csv").is_file()
                and (path / "gaze_samples_labeled.parquet").is_file()
            ),
            None,
        )
        if event_dir is None:
            requested = str(requested_event_run_id or "latest completed event run")
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Source-pinned fixation/gaze artifacts are missing for {requested} under {events_root}.",
                recoverable=True,
                suggested_action="Run Event Detection for this recording or select an existing completed event run.",
            )
        event_run_id = event_dir.name
        try:
            fixation_df = pd.read_csv(event_dir / "fixations.csv")
        except Exception as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                f"Could not read source-pinned fixations.csv: {exc}",
                recoverable=True,
            ) from exc
        gaze_path = event_dir / "gaze_samples_labeled.parquet"
        raw_fixations = fixation_df.to_dict("records")
        has_frame_ranges = bool(raw_fixations) and all(
            _first_value(row, ("frame_start", "start_frame", "action_frame_start", "action_start_frame")) is not None
            and _first_value(row, ("frame_end", "end_frame", "action_frame_end", "action_end_frame")) is not None
            for row in raw_fixations
        )
        dropped_fixations: list[dict[str, Any]] = []
        out_of_video_diagnostics: dict[str, Any] | None = None
        if has_frame_ranges:
            fixation_items = self._normalize_fixation_table(raw_fixations)
            requested_frames = {
                frame
                for item in fixation_items
                for frame in range(item["frame_start"], item["frame_end"] + 1)
            }
            gaze_by_frame = self._read_parquet_gaze_map(
                gaze_path,
                requested_frames,
                frame_columns=("scene_frame_index", "action_frame_index", "frame_index"),
                x_columns=("gaze_x_processed_px", "action_gaze_x_px", "gaze_x_px", "action_gaze_x", "gaze_x"),
                y_columns=("gaze_y_processed_px", "action_gaze_y_px", "gaze_y_px", "action_gaze_y", "gaze_y"),
            )
            self._attach_gaze_map(fixation_items, gaze_by_frame)
        else:
            fixation_items = self._normalize_event_fixation_table(raw_fixations)
            self._attach_event_gaze_maps(fixation_items, gaze_path)
            # Fixations whose samples are all pre-video (negative scene frame
            # indices) have no mappable frames; exclude them from the mapping
            # scope and persist an aggregate diagnostic instead of failing.
            dropped_fixations = [item for item in fixation_items if not item.get("gaze_by_frame")]
            if dropped_fixations:
                fixation_items = [item for item in fixation_items if item.get("gaze_by_frame")]
                max_listed = 50
                listed = [
                    {
                        "fixation_id": item["fixation_id"],
                        "event_index": item["event_index"],
                        "pre_video_frames": int(
                            item.get("diagnostics", {}).get("dropped_pre_video_frames", 0)
                        ),
                        "gap_frames": int(
                            item.get("diagnostics", {}).get("dropped_gap_frames", 0)
                        ),
                    }
                    for item in dropped_fixations[:max_listed]
                ]
                out_of_video_diagnostics = {
                    "dropped_fixation_count": len(dropped_fixations),
                    "dropped_pre_video_frames_total": sum(
                        int(item.get("diagnostics", {}).get("dropped_pre_video_frames", 0))
                        for item in dropped_fixations
                    ),
                    "dropped_gap_frames_total": sum(
                        int(item.get("diagnostics", {}).get("dropped_gap_frames", 0))
                        for item in dropped_fixations
                    ),
                    "dropped_fixations": listed,
                }
                truncated_count = len(dropped_fixations) - len(listed)
                if truncated_count:
                    out_of_video_diagnostics["truncated_dropped_fixation_count"] = truncated_count
        source_inputs: dict[str, Any] = {
            "event_run_id": event_run_id,
            "fixations_path": str((event_dir / "fixations.csv").resolve()),
            "fixations_sha256": _sha256_file(event_dir / "fixations.csv"),
            "gaze_path": str(gaze_path.resolve()),
            "gaze_sha256": _sha256_file(gaze_path),
            "fixation_frame_binding": "explicit_frame_range" if has_frame_ranges else "event_index_to_scene_frame_index",
        }
        if out_of_video_diagnostics is not None:
            source_inputs["out_of_video_diagnostics"] = out_of_video_diagnostics
        return event_run_id, fixation_items, source_inputs

    @staticmethod
    def _normalize_event_fixation_table(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Normalize canonical EventService rows, which are time/event indexed.

        Canonical ``fixations.csv`` stores event intervals rather than video
        frame intervals. ``fixation_index`` joins the labeled gaze parquet's
        ``event_index`` and ``scene_frame_index`` supplies the source mapping.
        """
        result: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_indices: set[int] = set()
        for index, row in enumerate(rows):
            fixation_id = _text(_first_value(row, ("event_id", "fixation_id", "id")))
            raw_index = _first_value(row, ("fixation_index", "event_index"))
            try:
                event_index = int(float(raw_index))
                onset_us = int(float(_first_value(row, ("onset_us",))))
                offset_us = int(float(_first_value(row, ("offset_us",))))
            except (TypeError, ValueError, OverflowError) as exc:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    f"Canonical fixation row {index} has no event index or valid onset/offset timestamp.",
                    recoverable=True,
                    message_params={"row_index": index},
                ) from exc
            # A negative onset_us is a legitimate vendor interval that starts
            # before video frame 0; it flows through verbatim. Only the
            # interval direction and event identity are validated here.
            if not fixation_id or event_index < 1 or offset_us < onset_us:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    f"Canonical fixation row {index} has an invalid event identity or time interval.",
                    recoverable=True,
                    message_params={"row_index": index, "fixation_id": fixation_id, "event_index": event_index},
                )
            if fixation_id in seen_ids or event_index in seen_indices:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    "Canonical fixations.csv contains duplicate fixation IDs or event indices.",
                    recoverable=True,
                    message_params={"fixation_id": fixation_id, "event_index": event_index},
                )
            seen_ids.add(fixation_id)
            seen_indices.add(event_index)
            duration_ms = _finite(_first_value(row, ("duration_ms",)))
            result.append(
                {
                    "fixation_id": fixation_id,
                    "short_id": _short_id(fixation_id),
                    "event_index": event_index,
                    "onset_us": onset_us,
                    "offset_us": offset_us,
                    "duration_ms": duration_ms if duration_ms is not None else (offset_us - onset_us) / 1000.0,
                    "mean_x": _finite(_first_value(row, ("position_x", "mean_x"))),
                    "mean_y": _finite(_first_value(row, ("position_y", "mean_y"))),
                }
            )
        return result

    @staticmethod
    def _attach_event_gaze_maps(fixation_items: Sequence[dict[str, Any]], gaze_path: Path) -> None:
        """Bind canonical event rows to source-mapped gaze samples exactly once."""
        try:
            import pyarrow.parquet as pq

            available = set(pq.read_schema(gaze_path).names)
            event_type_column = "event_type" if "event_type" in available else None
            event_index_column = "event_index" if "event_index" in available else None
            frame_column = next((name for name in ("scene_frame_index", "frame_index") if name in available), None)
            x_column = next((name for name in ("gaze_x_processed_px", "gaze_x_px") if name in available), None)
            y_column = next((name for name in ("gaze_y_processed_px", "gaze_y_px") if name in available), None)
            valid_column = "preprocess_valid" if "preprocess_valid" in available else (
                "gaze_valid" if "gaze_valid" in available else None
            )
            required = (event_type_column, event_index_column, frame_column, x_column, y_column)
            if any(value is None for value in required):
                raise ValueError(f"required canonical columns are missing; available={sorted(available)}")
            columns = list(dict.fromkeys([*required, *([valid_column] if valid_column else [])]))
            rows = pq.read_table(gaze_path, columns=columns).to_pylist()
        except Exception as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                f"Could not read canonical event-to-frame gaze mapping from {gaze_path}: {exc}",
                recoverable=True,
            ) from exc

        by_event: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            if _text(row.get(event_type_column)).casefold() != "fixation":
                continue
            event_index = _finite(row.get(event_index_column))
            frame_index = _finite(row.get(frame_column))
            gaze_x = _finite(row.get(x_column))
            gaze_y = _finite(row.get(y_column))
            if event_index is None or frame_index is None or gaze_x is None or gaze_y is None:
                continue
            if valid_column is not None:
                valid_value = row.get(valid_column)
                if not (valid_value is True or valid_value == 1):
                    continue
            by_event.setdefault(int(event_index), []).append(
                {"frame_index": int(round(frame_index)), "gaze_x": gaze_x, "gaze_y": gaze_y}
            )

        for item in fixation_items:
            event_rows = by_event.get(int(item["event_index"]), [])
            # Vendor intervals may start before video frame 0. Those pre-video
            # samples carry negative scene frame indices and are outside the
            # video, so they are dropped from the mapping scope and recorded
            # as diagnostics instead of rejecting the fixation. The fixation's
            # onset_us/offset_us stay verbatim.
            pre_video_frames = sorted(
                {int(row["frame_index"]) for row in event_rows if int(row["frame_index"]) < 0}
            )
            if pre_video_frames:
                item["diagnostics"] = {"dropped_pre_video_frames": len(pre_video_frames)}
            in_video_rows = [row for row in event_rows if int(row["frame_index"]) >= 0]
            if not in_video_rows:
                # Entirely pre-video: the fixation has no mappable frames and
                # is excluded from the mapping scope by the caller.
                item["gaze_by_frame"] = {}
                continue
            requested = {int(row["frame_index"]) for row in in_video_rows}
            gaze_by_frame = WeightedMappingV3Service._group_gaze_rows(
                in_video_rows,
                requested,
                frame_columns=("frame_index",),
                x_columns=("gaze_x",),
                y_columns=("gaze_y",),
            )
            item["frame_start"] = min(gaze_by_frame)
            item["frame_end"] = max(gaze_by_frame)
            expected_frames = set(range(item["frame_start"], item["frame_end"] + 1))
            missing_frames = sorted(expected_frames.difference(gaze_by_frame))
            if missing_frames:
                # Device-native streams legitimately contain isolated invalid
                # gaze samples; a fixation losing one frame must not abort the
                # whole mapping run. Degrade like the pre-video case: exclude
                # this fixation from the mapping scope and record diagnostics.
                item["diagnostics"] = {
                    "dropped_gap_frames": len(missing_frames),
                    "missing_frame_indices": missing_frames[:50],
                }
                item["gaze_by_frame"] = {}
                continue
            item["gaze_by_frame"] = gaze_by_frame

    def _resolve_external_event_inputs(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        service = self._analysis_source_service
        fixation_rows = tuple(service.fixation_transfer_rows(project_id, recording_id, source_id))
        skipped: list[dict[str, Any]] = []
        fixation_items = self._normalize_fixation_table(fixation_rows, skipped=skipped)
        skipped_diagnostics = {
            # A synced source can carry fixations without an action-frame
            # range (e.g. outside the action video). They are excluded from
            # this run and reported instead of aborting the whole mapping.
            "skipped_fixation_row_count": len(skipped),
            "skipped_fixation_rows": skipped[:50],
        }
        if not fixation_items:
            return [], {
                "source_id": source_id,
                "fixation_transfer_row_count": len(fixation_rows),
                **skipped_diagnostics,
            }
        all_frames = {
            frame for item in fixation_items
            for frame in range(item["frame_start"], item["frame_end"] + 1)
        }
        min_frame, max_frame = min(all_frames), max(all_frames)
        gaze_rows = tuple(
            service.gaze_transfer_rows(
                project_id,
                recording_id,
                source_id,
                start_frame_index=min_frame,
                frame_count=max_frame - min_frame + 1,
            )
        )
        # A synced source is sampled at a different rate than the scene video,
        # so some frames legitimately have no gaze row. Gaps are repaired per
        # fixation (or the fixation is dropped) instead of aborting the run.
        gaze_by_frame = self._group_gaze_rows(
            gaze_rows,
            all_frames,
            frame_columns=("action_frame_index", "action_frame", "frame_index"),
            x_columns=("action_gaze_x_px", "action_gaze_x", "gaze_x_px", "gaze_x", "position_x"),
            y_columns=("action_gaze_y_px", "action_gaze_y", "gaze_y_px", "gaze_y", "position_y"),
            strict=False,
        )
        gaze_gap_diagnostics = self._attach_external_gaze_map(fixation_items, gaze_by_frame)
        return fixation_items, {
            "source_id": source_id,
            "fixation_transfer_row_count": len(fixation_rows),
            "gaze_transfer_row_count": len(gaze_rows),
            "requested_frame_count": len(all_frames),
            **skipped_diagnostics,
            "gaze_gap_diagnostics": gaze_gap_diagnostics,
        }

    @staticmethod
    def _normalize_fixation_table(
        rows: Sequence[Mapping[str, Any]],
        *,
        skipped: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Normalize fixation rows.

        With ``skipped`` (synced sources), rows without a usable action-frame
        range are excluded and recorded there instead of aborting the run.
        """
        result: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            fixation_id = _text(_first_value(row, ("event_id", "fixation_id", "transfer_fixation_id", "id", "fixation_index")))
            start_value = _first_value(row, ("frame_start", "start_frame", "action_frame_start", "action_start_frame"))
            end_value = _first_value(row, ("frame_end", "end_frame", "action_frame_end", "action_end_frame"))
            try:
                frame_start = int(float(start_value))
                frame_end = int(float(end_value))
                if not math.isfinite(float(start_value)) or not math.isfinite(float(end_value)):
                    raise ValueError("non-finite frame range")
            except (TypeError, ValueError, OverflowError) as exc:
                if skipped is not None:
                    skipped.append(
                        {
                            "row_index": index,
                            "fixation_id": fixation_id,
                            "reason": "missing_action_frame_range",
                            "mapping_status": _text(_first_value(row, ("mapping_status", "projection_status"))),
                            "mapping_reason": _text(_first_value(row, ("reason", "projection_reason", "mapping_reason"))),
                        }
                    )
                    continue
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    f"Fixation row {index} has no valid inclusive frame_start/frame_end range.",
                    recoverable=True,
                    message_params={"row_index": index},
                ) from exc
            if skipped is not None and fixation_id and (frame_start < 0 or frame_end < frame_start):
                skipped.append(
                    {
                        "row_index": index,
                        "fixation_id": fixation_id,
                        "reason": "invalid_action_frame_range",
                        "frame_start": frame_start,
                        "frame_end": frame_end,
                    }
                )
                continue
            if not fixation_id or frame_start < 0 or frame_end < frame_start:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    f"Fixation row {index} has an invalid ID or inclusive frame range.",
                    recoverable=True,
                    message_params={"row_index": index, "fixation_id": fixation_id, "frame_start": frame_start, "frame_end": frame_end},
                )
            short_id = _short_id(fixation_id)
            if not short_id:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    f"Fixation ID '{fixation_id}' has no stable short ID.",
                    recoverable=True,
                )
            raw_index = _first_value(row, ("fixation_index", "event_index"))
            try:
                fixation_index = int(float(raw_index)) if raw_index is not None else index + 1
            except (TypeError, ValueError, OverflowError):
                fixation_index = index + 1
            onset_us = _finite(_first_value(row, ("onset_us", "action_onset_us")))
            offset_us = _finite(_first_value(row, ("offset_us", "action_offset_us")))
            duration_ms = _finite(_first_value(row, ("duration_ms",)))
            if duration_ms is None and onset_us is not None and offset_us is not None:
                duration_ms = max(0.0, (offset_us - onset_us) / 1000.0)
            result.append(
                {
                    "fixation_id": fixation_id,
                    "short_id": short_id,
                    "fixation_index": fixation_index,
                    "onset_us": int(onset_us) if onset_us is not None else None,
                    "offset_us": int(offset_us) if offset_us is not None else None,
                    "duration_ms": duration_ms,
                    "mean_x": _finite(_first_value(row, ("action_gaze_x", "action_gaze_x_px", "position_x", "mean_x"))),
                    "mean_y": _finite(_first_value(row, ("action_gaze_y", "action_gaze_y_px", "position_y", "mean_y"))),
                    "transfer_fixation_id": _text(_first_value(row, ("transfer_fixation_id", "fixation_id"))) or None,
                    "frame_start": frame_start,
                    "frame_end": frame_end,
                }
            )
        return result

    @staticmethod
    def _read_parquet_gaze_map(
        path: Path,
        requested_frames: set[int],
        *,
        frame_columns: Sequence[str],
        x_columns: Sequence[str],
        y_columns: Sequence[str],
    ) -> dict[int, tuple[float, float]]:
        try:
            import pyarrow.parquet as pq

            available = set(pq.read_schema(path).names)
        except Exception as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Could not inspect source-pinned gaze parquet {path}: {exc}",
                recoverable=True,
            ) from exc
        frame_column = next((name for name in frame_columns if name in available), None)
        x_column = next((name for name in x_columns if name in available), None)
        y_column = next((name for name in y_columns if name in available), None)
        if frame_column is None or x_column is None or y_column is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                "Stable V3 needs source-mapped frame index and finite per-frame gaze x/y columns; it will not infer gaze from fixation centroids.",
                recoverable=True,
                message_params={
                    "path": str(path),
                    "available_columns": sorted(available),
                    "frame_columns": list(frame_columns),
                    "x_columns": list(x_columns),
                    "y_columns": list(y_columns),
                },
            )
        rows = pd.read_parquet(path, columns=[frame_column, x_column, y_column]).to_dict("records")
        return WeightedMappingV3Service._group_gaze_rows(
            rows,
            requested_frames,
            frame_columns=(frame_column,),
            x_columns=(x_column,),
            y_columns=(y_column,),
        )

    @staticmethod
    def _group_gaze_rows(
        rows: Sequence[Mapping[str, Any]],
        requested_frames: set[int],
        *,
        frame_columns: Sequence[str],
        x_columns: Sequence[str],
        y_columns: Sequence[str],
        strict: bool = True,
    ) -> dict[int, tuple[float, float]]:
        """Return the per-frame mean gaze map.

        With ``strict`` (default) every requested frame must have a gaze row or
        HeadGazeError is raised. With ``strict=False`` missing frames are left
        out of the returned map instead.
        """
        accum: dict[int, list[tuple[float, float]]] = {}
        for row in rows:
            frame_value = _finite(_first_value(row, frame_columns))
            gaze_x = _finite(_first_value(row, x_columns))
            gaze_y = _finite(_first_value(row, y_columns))
            if frame_value is None or gaze_x is None or gaze_y is None:
                continue
            frame_index = int(round(frame_value))
            if frame_index in requested_frames:
                accum.setdefault(frame_index, []).append((gaze_x, gaze_y))
        missing = sorted(requested_frames.difference(accum))
        if missing and strict:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                "Source gaze is missing one or more fixation frames; no centroid fill or alternate-source fallback is allowed.",
                recoverable=True,
                message_params={"missing_frame_indices": missing},
                suggested_action="Regenerate or repair the selected source's frame-mapped gaze artifact.",
            )
        return {
            frame: (
                float(np.mean([point[0] for point in points])),
                float(np.mean([point[1] for point in points])),
            )
            for frame, points in accum.items()
        }

    @staticmethod
    def _attach_external_gaze_map(
        fixation_items: list[dict[str, Any]],
        gaze_by_frame: Mapping[int, tuple[float, float]],
    ) -> dict[str, Any]:
        """Attach a complete per-frame gaze map to each fixation, in place.

        Missing frames inside a fixation are linearly interpolated between the
        nearest measured frames on each side (or take the nearest measured value
        at an edge). Fixations with no measured frame are removed from
        ``fixation_items``. Returns gap diagnostics.
        """
        filled_fixation_count = 0
        filled_gap_frames_total = 0
        dropped_ids: list[str] = []
        kept: list[dict[str, Any]] = []
        for item in fixation_items:
            frames = range(item["frame_start"], item["frame_end"] + 1)
            present = {frame: gaze_by_frame[frame] for frame in frames if frame in gaze_by_frame}
            if not present:
                item["gaze_by_frame"] = {}
                item["diagnostics"] = {"dropped_no_gaze": True}
                dropped_ids.append(item["fixation_id"])
                continue
            present_frames = sorted(present)
            complete: dict[int, tuple[float, float]] = dict(present)
            filled: list[int] = []
            for frame in frames:
                if frame in present:
                    continue
                before = max((p for p in present_frames if p < frame), default=None)
                after = min((p for p in present_frames if p > frame), default=None)
                if before is None:
                    complete[frame] = present[after]
                elif after is None:
                    complete[frame] = present[before]
                else:
                    t = (frame - before) / (after - before)
                    (bx, by), (ax, ay) = present[before], present[after]
                    complete[frame] = (bx + t * (ax - bx), by + t * (ay - by))
                filled.append(frame)
            item["gaze_by_frame"] = complete
            if filled:
                item["diagnostics"] = {
                    "filled_gap_frames": len(filled),
                    "filled_frame_indices": sorted(filled)[:50],
                }
                filled_fixation_count += 1
                filled_gap_frames_total += len(filled)
            kept.append(item)
        fixation_items[:] = kept
        return {
            "filled_fixation_count": filled_fixation_count,
            "filled_gap_frames_total": filled_gap_frames_total,
            "dropped_no_gaze_fixation_count": len(dropped_ids),
            "dropped_no_gaze_fixations": dropped_ids[:50],
        }

    @staticmethod
    def _attach_gaze_map(
        fixation_items: Sequence[dict[str, Any]],
        gaze_by_frame: Mapping[int, tuple[float, float]],
    ) -> None:
        for item in fixation_items:
            item["gaze_by_frame"] = {
                frame: gaze_by_frame[frame]
                for frame in range(item["frame_start"], item["frame_end"] + 1)
                if frame in gaze_by_frame
            }

    @staticmethod
    def _scope_fixations(
        items: Sequence[dict[str, Any]], request: WeightedMappingV3Request
    ) -> list[dict[str, Any]]:
        scoped = list(items)
        if request.frame_range is not None:
            start, end = request.frame_range
            scoped = [
                item for item in scoped
                if int(item["frame_start"]) <= end and int(item["frame_end"]) >= start
            ]
        if request.fixation_ids is not None:
            requested = {_short_id(value) for value in request.fixation_ids}
            requested.update(str(value).strip() for value in request.fixation_ids)
            scoped = [
                item for item in scoped
                if item["short_id"] in requested or item["fixation_id"] in requested
            ]
            found = {item["short_id"] for item in scoped}
            missing = [str(value) for value in request.fixation_ids if _short_id(value) not in found]
            if missing:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    "One or more requested fixation IDs are absent from the resolved source scope.",
                    recoverable=True,
                    message_params={"missing_fixation_ids": missing},
                )
            order = {_short_id(value): index for index, value in enumerate(request.fixation_ids)}
            scoped.sort(key=lambda item: (order.get(item["short_id"], len(order)), items.index(item)))
        return scoped

    def _snapshot_aoi_references(
        self,
        request: WeightedMappingV3Request,
        source_bundle: "_V3SourceBundle",
        output_dir: Path | None,
        *,
        excluded_sink: list[dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
        """Snapshot AOI references for the request's analysis source.

        Photo and semantic AOIs may be defined on another source and are used
        here (cross-source photo references are recorded as such).  Frame AOIs
        stay pinned to their own source; those with no reference for the request
        source are reported in *excluded_sink* instead of failing the run.
        """
        excluded: list[dict[str, Any]] = []
        project_dir = Path(self._store.project_path(request.project_id)).resolve()
        aoi_items = self._aoi_library_service.list_aois(request.project_id)
        by_id = {str(aoi.aoi_id): aoi for aoi in aoi_items}
        if request.aoi_ids is None:
            requested_ids = list(by_id)
        else:
            requested_ids = list(request.aoi_ids)
            unknown = [aoi_id for aoi_id in requested_ids if aoi_id not in by_id]
            if unknown:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    "One or more selected AOI IDs are absent from the AOI Library.",
                    recoverable=True,
                    message_params={"unknown_aoi_ids": unknown},
                )
        references: list[dict[str, Any]] = []
        snapshot_records: list[dict[str, Any]] = []
        display_names: dict[str, str] = {}
        references_dir = output_dir / "ref" if output_dir is not None else None
        if references_dir is not None:
            references_dir.mkdir(parents=True, exist_ok=True)

        # Frame AOIs drawn on a synced source stay valid for any rebuilt synced
        # source over the very same external video file.
        same_video_sha = (
            _text(source_bundle.source_video_sha256).lower()
            if str(source_bundle.analysis_source_kind) == "synced_external"
            else ""
        ) or None
        for aoi_id in requested_ids:
            aoi = by_id[aoi_id]
            try:
                resolved = self._aoi_library_service.resolve_reference(
                    request.project_id,
                    aoi_id,
                    request.recording_id,
                    request.analysis_source_id,
                    cross_source=True,
                    source_video_sha256=same_video_sha,
                )
            except Exception as exc:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI '{aoi_id}' source/reference resolution failed: {exc}",
                    recoverable=True,
                ) from exc
            if resolved is None:
                defined_source_ids = frame_defined_source_ids(
                    aoi,
                    request.recording_id,
                    request.analysis_source_id,
                    source_video_sha256=same_video_sha,
                )
                if defined_source_ids:
                    excluded.append(
                        {
                            "aoi_id": aoi_id,
                            "aoi_name": str(aoi.name),
                            "reason": "FRAME_AOI_NOT_DEFINED_FOR_SOURCE",
                            "defined_source_ids": list(defined_source_ids),
                        }
                    )
                    continue
                if request.aoi_ids is None:
                    continue
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Selected AOI '{aoi_id}' has no active reference for recording/source '{request.recording_id}/{request.analysis_source_id}'.",
                    recoverable=True,
                )
            reference = next(
                (entry for entry in aoi.references if entry.reference_id == resolved.reference_id),
                None,
            )
            if reference is None:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Resolved AOI reference '{resolved.reference_id}' is absent from library AOI '{aoi_id}'.",
                    recoverable=True,
                )
            reference_source_id = str(reference.analysis_source_id or "original_scene")
            photo_asset = getattr(reference, "photo_asset", None)
            cross_source_reference = reference_source_id != request.analysis_source_id
            reference_video_sha = _text(getattr(reference, "source_video_sha256", None)).lower()
            same_video_reference = bool(
                cross_source_reference and same_video_sha and reference_video_sha == same_video_sha
            )
            if cross_source_reference and not (
                photo_asset is not None or resolved.photo_backend is not None or same_video_reference
            ):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI reference '{resolved.reference_id}' is not pinned to source '{request.analysis_source_id}'.",
                    recoverable=True,
                )
            if photo_asset is not None:
                integrity = validate_photo_reference_assets(reference, project_dir)
                if integrity.status != "AVAILABLE":
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        f"Saved photo AOI reference '{reference.reference_id}' is damaged: {integrity.error}",
                        recoverable=True,
                        suggested_action="Restore the saved photo assets or create a new photo AOI reference.",
                    )
            model_weights_path: Path | None = None
            if resolved.photo_backend is AoiPhotoBackend.CUSTOM_YOLO_SEG:
                model_rev = resolved.photo_model_revision_id
                if not model_rev:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_FOUND,
                        f"Custom YOLO AOI '{aoi_id}' is missing model_revision_id.",
                        recoverable=True,
                    )
                model_weights_path = (project_dir / "derived" / "aoi_library" / aoi_id / "models" / model_rev / "weights" / "best.pt").resolve()
                if not model_weights_path.is_file() or not _path_under(model_weights_path, project_dir):
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        f"Custom YOLO model weights for AOI '{aoi_id}' (revision {model_rev}) are missing or unreadable at {model_weights_path}.",
                        recoverable=True,
                        suggested_action="Train or re-validate the custom YOLO model before running mapping.",
                    )
            if not cross_source_reference:
                self._validate_reference_lineage(reference, resolved, source_bundle)
            # A same-video frame reference was drawn on an earlier build of the
            # synced source: its pixels are identical (checked by video hash
            # above), while transfer/alignment lineage legitimately differs.
            if aoi.name in display_names and display_names[aoi.name] != aoi_id:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI display label '{aoi.name}' is shared by multiple AOI IDs; stable V3 label-based evidence would merge them.",
                    recoverable=True,
                    message_params={"aoi_ids": [display_names[aoi.name], aoi_id]},
                )
            display_names[aoi.name] = aoi_id

            image_rel = _text((reference.metadata or {}).get("source_image_rel_path"))
            image_rel = image_rel or str(Path("derived") / "aoi_library" / reference.image_rel_path)
            image_path = (project_dir / image_rel).resolve()
            if (
                image_path.is_symlink()
                or not image_path.is_file()
                or not _path_under(image_path, project_dir)
            ):
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    f"AOI reference source image is missing, unsafe or unreadable: {image_rel}",
                    recoverable=True,
                )
            image_bgr = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
            if image_bgr is None:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    f"AOI reference source image could not be decoded: {reference.reference_id}",
                    recoverable=True,
                )
            image_rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
            mask_rel = _text((reference.metadata or {}).get("mask_image_rel_path"))
            if mask_rel:
                mask_path = (project_dir / mask_rel).resolve()
                if (
                    mask_path.is_symlink()
                    or not mask_path.is_file()
                    or not _path_under(mask_path, project_dir)
                ):
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        f"AOI reference mask is missing or unsafe: {mask_rel}",
                        recoverable=True,
                    )
                mask_gray = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
                if mask_gray is None:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        f"AOI reference mask could not be decoded: {reference.reference_id}",
                        recoverable=True,
                    )
            elif reference.mask_rle:
                mask_path = None
                mask_gray = decode_mask(reference.mask_rle)
            else:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI reference '{reference.reference_id}' has no source mask; stable V3 requires image-and-mask reference pairs.",
                    recoverable=True,
                )
            if mask_gray.shape != image_rgb.shape[:2]:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI reference image/mask dimensions differ for '{reference.reference_id}'.",
                    recoverable=True,
                    message_params={"image_size": list(image_rgb.shape[:2]), "mask_size": list(mask_gray.shape)},
                )
            binary_mask = mask_gray > 0
            dino_image = _masked_reference_crop(image_rgb, binary_mask)

            key = f"{aoi_id}::{reference.reference_id}"
            source_copy: Path | None = None
            mask_copy: Path | None = None
            encoded_mask: bytes | None = None
            if references_dir is not None:
                snapshot_component = _safe_artifact_component(f"{aoi_id}_{reference.reference_id}")
                source_copy = references_dir / f"{snapshot_component}.s.png"
                mask_copy = references_dir / f"{snapshot_component}.m.png"
                shutil.copyfile(image_path, source_copy)
            if mask_path is not None and mask_copy is not None:
                shutil.copyfile(mask_path, mask_copy)
            elif mask_path is None:
                ok, encoded_mask = cv2.imencode(".png", (binary_mask.astype(np.uint8) * 255))
                if not ok:
                    raise HeadGazeError(ErrorCode.INTERNAL_ERROR, "Could not encode AOI mask into the immutable V3 reference snapshot.")
                encoded_mask = encoded_mask.tobytes()
                if mask_copy is not None:
                    mask_copy.write_bytes(encoded_mask)
            source_sha = _sha256_file(source_copy or image_path)
            mask_sha = (
                _sha256_file(mask_copy or mask_path)
                if (mask_copy or mask_path) is not None
                else hashlib.sha256(encoded_mask or b"").hexdigest()
            )
            if photo_asset is not None and (
                source_sha != str(photo_asset.normalized_source_sha256).lower()
                or mask_sha != str(photo_asset.mask_sha256).lower()
            ):
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    f"Saved photo AOI reference '{reference.reference_id}' changed while its V3 snapshot was being built.",
                    recoverable=True,
                    suggested_action="Retry after restoring the immutable photo reference assets.",
                )
            references.append(
                {
                    "reference_key": key,
                    "reference_id": str(reference.reference_id),
                    "aoi_id": aoi_id,
                    "aoi": str(aoi.name),
                    "label": str(aoi.name),
                    "source_path": str(source_copy or image_path),
                    "mask_path": str(mask_copy or mask_path or ""),
                    "source_sha256": source_sha,
                    "mask_sha256": mask_sha,
                    "dino_image": dino_image,
                    "photo_backend": str(resolved.photo_backend.value) if resolved.photo_backend is not None else None,
                    "photo_model_status": str(resolved.photo_model_status.value) if resolved.photo_model_status is not None else None,
                    "photo_model_revision_id": resolved.photo_model_revision_id,
                    "photo_model_sha256": resolved.photo_model_sha256,
                    "model_weights_path": str(model_weights_path) if model_weights_path is not None else None,
                }
            )
            snapshot_records.append(
                {
                    "reference_key": key,
                    "reference_id": str(reference.reference_id),
                    "aoi_id": aoi_id,
                    "aoi_label": str(aoi.name),
                    "variant_id": str(resolved.variant_id),
                    "reference_type": str(getattr(resolved.reference_type, "value", resolved.reference_type)),
                    "source_recording_id": resolved.source_recording_id,
                    "analysis_source_id": request.analysis_source_id,
                    "analysis_source_kind": source_bundle.analysis_source_kind,
                    "transfer_run_id": source_bundle.transfer_run_id,
                    "alignment_id": source_bundle.alignment_id,
                    "event_projection_id": source_bundle.event_projection_id,
                    "photo_backend": str(resolved.photo_backend.value) if resolved.photo_backend is not None else None,
                    "photo_model_status": str(resolved.photo_model_status.value) if resolved.photo_model_status is not None else None,
                    "photo_model_revision_id": resolved.photo_model_revision_id,
                    "photo_model_sha256": resolved.photo_model_sha256,
                    "model_weights_path": str(model_weights_path) if model_weights_path is not None else None,
                    "snapshot_source_path": (
                        source_copy.relative_to(output_dir).as_posix()
                        if output_dir is not None and source_copy is not None
                        else image_rel
                    ),
                    "snapshot_mask_path": (
                        mask_copy.relative_to(output_dir).as_posix()
                        if output_dir is not None and mask_copy is not None
                        else mask_rel or f"rle:{reference.reference_id}"
                    ),
                    "source_sha256": source_sha,
                    "mask_sha256": mask_sha,
                    **(
                        {
                            "cross_source_reference": True,
                            "reference_source_id": reference_source_id,
                        }
                        if cross_source_reference
                        else {}
                    ),
                }
            )

        if excluded_sink is not None:
            excluded_sink.extend(excluded)
        if not references and excluded:
            names = ", ".join(str(row["aoi_name"]) for row in excluded)
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"No AOI reference is available for analysis source '{request.analysis_source_id}'. "
                f"Frame AOIs defined only on other sources were skipped: {names}.",
                recoverable=True,
                suggested_action="Redefine frame AOIs on the selected source video, or use photo / semantic AOIs.",
                message_params={"excluded_aois": [dict(row) for row in excluded]},
            )
        if not references:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"No source-pinned visual AOI references were resolved for source '{request.analysis_source_id}'.",
                recoverable=True,
                suggested_action="Select AOIs with active masked references for this recording and analysis source.",
            )
        return references, snapshot_records, dict(display_names)

    @staticmethod
    def _validate_reference_lineage(reference: Any, resolved: Any, source: "_V3SourceBundle") -> None:
        for name in ("transfer_run_id", "alignment_id", "event_projection_id"):
            reference_value = _text(getattr(reference, name, None))
            source_value = _text(getattr(source, name, None))
            if reference_value and source_value and reference_value != source_value:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"AOI reference lineage mismatch for {name}.",
                    recoverable=True,
                    message_params={"reference_value": reference_value, "source_value": source_value},
                )
        reference_sha = _text(getattr(reference, "source_video_sha256", None)).lower()
        source_sha = _text(source.source_video_sha256).lower()
        if reference_sha and source_sha and reference_sha != source_sha:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "AOI reference video hash differs from the selected source video.",
                recoverable=True,
                message_params={"reference_video_sha256": reference_sha, "source_video_sha256": source_sha},
            )

    def _fixation_result(
        self,
        request: WeightedMappingV3Request,
        source: "_V3SourceBundle",
        fixation_id: str,
        frame_start: int,
        frame_end: int,
        fusion: Mapping[str, Any],
        aoi_id_by_label: Mapping[str, str],
    ) -> WeightedMappingV3FixationResult:
        final = fusion.get("final") if isinstance(fusion.get("final"), Mapping) else {}
        summaries = fusion.get("aoi_summary")
        summaries = summaries if isinstance(summaries, list) else []
        top = summaries[0] if summaries else {}
        runner = summaries[1] if len(summaries) > 1 else {}
        label = str(final.get("label") or "none")
        status = str(final.get("status") or "NOT_MATCHED").upper()
        if status not in {"MATCHED", "AMBIGUOUS", "NOT_MATCHED"}:
            status = "NOT_MATCHED"
        top_label = str(top.get("aoi") or "none")
        runner_label = str(runner.get("aoi") or "none")
        result_label = top_label if status == "AMBIGUOUS" else label
        result_aoi_id = None
        # Core evidence uses stable display labels. The source AOI snapshot was
        # checked for label ambiguity before the model runtime was started.
        if status in {"MATCHED", "AMBIGUOUS"}:
            result_aoi_id = aoi_id_by_label.get(result_label)
            if result_aoi_id is None:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"V3 decision label '{result_label}' cannot be mapped back to an AOI ID.",
                    recoverable=True,
                )
        display_label = label if status in {"MATCHED", "AMBIGUOUS"} else "none"
        if status == "NOT_MATCHED":
            result_aoi_id = None
        confidence = str(final.get("confidence") or "LOW").upper()
        if confidence not in {"HIGH", "MEDIUM", "LOW"}:
            confidence = "LOW"
        return WeightedMappingV3FixationResult(
            fixation_id=fixation_id,
            final_label=label,
            final_status=status,
            final_confidence=confidence,
            final_reason=str(final.get("reason") or "stable_v3_no_reason"),
            weighted_mean_score=float(top.get("mean_score") or 0.0),
            weighted_top_aoi=top_label,
            weighted_runner_up_aoi=runner_label,
            weighted_score_margin=float(fusion.get("margin", fusion.get("score_margin", 0.0)) or 0.0),
            weighted_support_frames=int(top.get("support_frames") or 0),
            mean_geometry_score=float(top.get("mean_geometry_score") or 0.0),
            median_geometry_score=float(top.get("median_geometry_score") or 0.0),
            max_geometry_score=float(top.get("max_geometry_score") or 0.0),
            geometry_support_frames=int(top.get("geometry_support_frames") or 0),
            strong_geometry_frame_count=int(top.get("strong_geometry_frames") or 0),
            frame_start=int(frame_start),
            frame_end=int(frame_end),
            duration_frames=int(frame_end - frame_start + 1),
            aoi_id=result_aoi_id,
            display_label=display_label,
            weighted_top_aoi_id=aoi_id_by_label.get(top_label) if top_label != "none" else None,
            weighted_runner_up_aoi_id=aoi_id_by_label.get(runner_label) if runner_label != "none" else None,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=source.analysis_source_kind,
            event_run_id=source.event_run_id,
        )

    @staticmethod
    def _write_fixation_artifact(
        output_dir: Path,
        result: WeightedMappingV3FixationResult,
        fusion: Mapping[str, Any],
        frame_rows: Sequence[Mapping[str, Any]],
        p0_metrics: Mapping[str, Any],
        proposal_stats: Mapping[str, Any],
        dino_stats: Mapping[str, Any],
        local_rows: Sequence[Mapping[str, Any]],
        timings: Mapping[str, float] | None,
        include_diagnostics: bool,
    ) -> dict[str, str]:
        relative_path = Path("fx") / f"{_safe_artifact_component(result.fixation_id)}.json"
        payload: dict[str, Any] = {
            **result.to_dict(),
            "artifact_path": relative_path.as_posix(),
            "frame_count": len(frame_rows),
            "p4s_object_count": sum(len(row.get("object_evidence", [])) for row in frame_rows),
            "evidence_scheduling_audit": fusion.get("evidence_scheduling_audit", {}),
            "sparse_geometry_confidence": fusion.get("sparse_geometry_confidence", {}),
        }
        if include_diagnostics:
            payload["diagnostics"] = {
                "p0_reader": dict(p0_metrics),
                "proposal_stats": dict(proposal_stats),
                "dino_batch_stats": dict(dino_stats),
                "routing_counts": {
                    action: sum(row.get("routing_action") == action for row in local_rows)
                    for action in ("USE_EXISTING", "VERIFY", "DEFER", "UNAVAILABLE")
                },
                "frame_evidence": _json_safe(frame_rows),
            }
        if timings is not None:
            payload["timings_s"] = {key: round(float(value), 6) for key, value in timings.items()}
        _atomic_json(output_dir / relative_path, payload)
        return {"fixation_id": result.fixation_id, "path": relative_path.as_posix()}

    def _write_run_artifacts(
        self,
        output_dir: Path,
        request: WeightedMappingV3Request,
        source: "_V3SourceBundle",
        results: Sequence[WeightedMappingV3FixationResult],
        fixation_artifact_records: Sequence[Mapping[str, str]],
        counts: Mapping[str, Any],
        config: WeightedMappingV3Config,
        runtime_manifest: Mapping[str, Any],
        reference_snapshot_id: str,
        reference_snapshot_sha: str,
        started_at: str,
        completed_at: str,
        runtime_seconds: float,
        timings: Sequence[Mapping[str, float]] | None,
        run_id: str = "weighted_v3_run",
        *,
        cuda_diagnostics: Mapping[str, Any] | None = None,
        child_execution_context: Any | None = None,
        stage_timing_summary: Mapping[str, Any] | None = None,
        excluded_aois: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, str]:
        matches_path = output_dir / "fixation_aoi_matches.csv"
        csv_fields = [
            "fixation_index", "event_id", "fixation_id", "frame_start", "frame_end",
            "duration_frames", "aoi_id", "aoi_name", "aoi_match_status", "semantic_status",
            "match_score", "geometry_score", "confidence", "source", "reason",
        ]
        with matches_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=csv_fields)
            writer.writeheader()
            source_by_id = {str(row["fixation_id"]): row for row in source.fixation_items}
            for result in results:
                source_row = source_by_id.get(result.fixation_id, {})
                fixation_index = source_row.get("event_index", source_row.get("fixation_index", result.fixation_id))
                writer.writerow(
                    {
                        "fixation_index": fixation_index,
                        "event_id": result.fixation_id,
                        "fixation_id": result.fixation_id,
                        "frame_start": result.frame_start,
                        "frame_end": result.frame_end,
                        "duration_frames": result.duration_frames,
                        "aoi_id": result.aoi_id or "",
                        "aoi_name": result.display_label,
                        "aoi_match_status": result.final_status,
                        "semantic_status": "CONFIRMED" if result.final_status == "MATCHED" else (
                            "OOD" if result.final_status == "NOT_MATCHED" else "OUT_OF_LIBRARY"
                        ),
                        "match_score": result.weighted_mean_score,
                        "geometry_score": result.mean_geometry_score,
                        "confidence": result.final_confidence,
                        "source": "AUTO_V3",
                        "reason": result.final_reason,
                    }
                )

        # Review's current artifact reader starts from fixation_attributions.csv.
        # These rows carry source event data and the V3 decision; unavailable
        # source coordinates/timestamps are left blank instead of fabricated.
        attribution_path = output_dir / "fixation_attributions.csv"
        attribution_fields = [
            "fixation_index", "event_id", "fixation_id", "frame_start", "frame_end",
            "duration_frames", "onset_us", "offset_us", "mean_x", "mean_y",
            "selected_candidate_id", "semantic_target_label", "attribution_label",
            "aoi_id", "aoi_match_status", "confidence", "match_score", "geometry_score",
            "selection_kind",
        ]
        with attribution_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=attribution_fields)
            writer.writeheader()
            source_by_id = {str(row["fixation_id"]): row for row in source.fixation_items}
            for result in results:
                source_row = source_by_id.get(result.fixation_id, {})
                fixation_index = source_row.get("event_index", source_row.get("fixation_index", result.fixation_id))
                writer.writerow(
                    {
                        "fixation_index": fixation_index,
                        "event_id": result.fixation_id,
                        "fixation_id": result.fixation_id,
                        "frame_start": result.frame_start,
                        "frame_end": result.frame_end,
                        "duration_frames": result.duration_frames,
                        "onset_us": source_row.get("onset_us", ""),
                        "offset_us": source_row.get("offset_us", ""),
                        "mean_x": source_row.get("mean_x", ""),
                        "mean_y": source_row.get("mean_y", ""),
                        "selected_candidate_id": "",
                        "semantic_target_label": result.display_label,
                        "attribution_label": result.display_label,
                        "aoi_id": result.aoi_id or "",
                        "aoi_match_status": result.final_status,
                        "confidence": result.final_confidence,
                        "match_score": result.weighted_mean_score,
                        "geometry_score": result.mean_geometry_score,
                        "selection_kind": "fixation_result",
                    }
                )

        result_fields = [
            "fixation_id", "aoi_id", "display_label", "final_status", "final_confidence",
            "final_reason", "weighted_mean_score", "weighted_score_margin",
            "mean_geometry_score", "geometry_support_frames", "frame_start", "frame_end",
            "duration_frames",
        ]
        results_csv = output_dir / "results.csv"
        with results_csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=result_fields)
            writer.writeheader()
            for result in results:
                writer.writerow({key: result.to_dict().get(key) for key in result_fields})

        results_payload = {
            "algorithm_version": config.ALGORITHM_VERSION,
            "config_schema_version": config.CONFIG_SCHEMA_VERSION,
            "results": [result.to_dict() for result in results],
        }
        results_json = output_dir / "results.json"
        _atomic_json(results_json, results_payload)
        fixation_results = output_dir / "fixation_results.json"
        _atomic_json(fixation_results, results_payload)

        frame_index_csv = output_dir / "frame_index.csv"
        with frame_index_csv.open("w", newline="", encoding="utf-8") as handle:
            fields = ["fixation_id", "frame_index", "decision_scope", "aoi_match_status", "aoi_name", "match_score", "geometry_score"]
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for result in results:
                # The first-class mapping decision is fixation-scoped. Frame
                # rows remain an index of the inclusive source event range.
                for frame_index in range(result.frame_start, result.frame_end + 1):
                    writer.writerow(
                        {
                            "fixation_id": result.fixation_id,
                            "frame_index": frame_index,
                            "decision_scope": "fixation_interval_projection",
                            "aoi_match_status": result.final_status,
                            "aoi_name": result.display_label,
                            "match_score": result.weighted_mean_score,
                            "geometry_score": result.mean_geometry_score,
                        }
                    )

        fixation_result_index = output_dir / "fixation_result_index.json"
        _atomic_json(
            fixation_result_index,
            {
                "run_id": run_id,
                "schema_version": "weighted_mapping_v3_fixation_artifact_index_v1",
                "fixations": [_json_safe(dict(row)) for row in fixation_artifact_records],
            },
        )
        run_manifest: dict[str, Any] = {
            "run_id": run_id,
            "pipeline": self.pipeline_name,
            "schema_version": self.run_schema_version,
            "project_id": request.project_id,
            "recording_id": request.recording_id,
            "analysis_source_id": request.analysis_source_id,
            "analysis_source_kind": source.analysis_source_kind,
            "event_run_id": source.event_run_id,
            "transfer_run_id": source.transfer_run_id,
            "alignment_id": source.alignment_id,
            "event_projection_id": source.event_projection_id,
            "status": "COMPLETED",
            "created_at_utc": started_at,
            "completed_at_utc": completed_at,
            "fixation_count": len(results),
            "total_fixations": len(source.fixation_items),
            "matched_count": counts["matched_count"],
            "ambiguous_count": counts["ambiguous_count"],
            "not_matched_count": counts["not_matched_count"],
            "mean_geometry_score": counts["mean_geometry_score"],
            "per_aoi_counts": dict(counts["per_aoi_counts"]),
            "runtime_seconds": runtime_seconds,
            "device_resolved": runtime_manifest.get("device", {}).get("resolved") if isinstance(runtime_manifest.get("device"), Mapping) else None,
            "model_manifest": _json_safe(runtime_manifest),
            "config_snapshot": config.to_dict(),
            "config_schema_version": config.CONFIG_SCHEMA_VERSION,
            "algorithm_version": config.ALGORITHM_VERSION,
            "source_video_sha256": source.source_video_sha256,
            "source_inputs": source.to_manifest(),
            "reference_snapshot_id": reference_snapshot_id,
            "reference_snapshot_sha256": reference_snapshot_sha,
            "excluded_aois": [dict(row) for row in (excluded_aois or ())],
            "status_counts": {
                "MATCHED": counts["matched_count"],
                "AMBIGUOUS": counts["ambiguous_count"],
                "NOT_MATCHED": counts["not_matched_count"],
            },
            "routing_counts": dict(counts["routing_counts"]),
            "timing_hierarchy": "Per-fixation stage timing is omitted unless include_timing_details is enabled.",
            "artifacts": {
                "results_csv": "results.csv",
                "results_json": "results.json",
                "fixation_results": "fixation_results.json",
                "frame_index_csv": "frame_index.csv",
                "matches_csv": "fixation_aoi_matches.csv",
                "fixation_attributions": "fixation_attributions.csv",
                "fixation_result_index": "fixation_result_index.json",
                "reference_snapshot": "reference_snapshot.json",
                "artifact_index": "artifact_index.json",
            },
        }
        if cuda_diagnostics:
            for key, value in cuda_diagnostics.items():
                run_manifest[str(key)] = _json_safe(value)
        if timings is not None:
            run_manifest["timings_s"] = [
                {key: round(float(value), 6) for key, value in row.items()}
                for row in timings
            ]
        if stage_timing_summary is not None:
            run_manifest["stage_timing_summary"] = _json_safe(dict(stage_timing_summary))
        if child_execution_context is not None:
            if isinstance(child_execution_context, Mapping):
                run_manifest["run_role"] = child_execution_context.get("run_role", "child")
                run_manifest["parent_run_id"] = child_execution_context.get("parent_run_id")
                run_manifest["strategy_kind"] = child_execution_context.get("strategy_kind")
            else:
                run_manifest["run_role"] = getattr(child_execution_context, "run_role", "child")
                run_manifest["parent_run_id"] = getattr(child_execution_context, "parent_run_id", None)
                run_manifest["strategy_kind"] = getattr(child_execution_context, "strategy_kind", None)
        _atomic_json(output_dir / "run.json", run_manifest)
        _atomic_json(output_dir / "manifest.json", run_manifest)
        artifact_index = {
            "run_id": run_id,
            "schema_version": "weighted_mapping_v3_artifact_index_v1",
            "artifacts": {
                name: {"path": name, "sha256": _sha256_file(output_dir / name)}
                for name in (
                    "results.csv", "results.json", "fixation_results.json",
                    "frame_index.csv", "fixation_aoi_matches.csv", "reference_snapshot.json",
                    "fixation_attributions.csv", "fixation_result_index.json",
                )
            },
        }
        _atomic_json(output_dir / "artifact_index.json", artifact_index)
        return {
            "results_csv": "results.csv",
            "results_json": "results.json",
            "fixation_results": "fixation_results.json",
            "frame_index_csv": "frame_index.csv",
            "matches_csv": "fixation_aoi_matches.csv",
            "fixation_attributions": "fixation_attributions.csv",
            "fixation_result_index": "fixation_result_index.json",
        }

    @staticmethod
    def _run_counts(
        results: Sequence[WeightedMappingV3FixationResult],
        references: Sequence[Mapping[str, Any]],
        routing_counts: Mapping[str, int] | None = None,
    ) -> dict[str, Any]:
        per_aoi = {str(row["aoi_id"]): 0 for row in references}
        for result in results:
            if result.final_status == "MATCHED" and result.aoi_id:
                per_aoi[result.aoi_id] = per_aoi.get(result.aoi_id, 0) + 1
        geometry = [result.mean_geometry_score for result in results]
        return {
            "matched_count": sum(result.final_status == "MATCHED" for result in results),
            "ambiguous_count": sum(result.final_status == "AMBIGUOUS" for result in results),
            "not_matched_count": sum(result.final_status == "NOT_MATCHED" for result in results),
            "high_confidence_count": sum(result.final_confidence == "HIGH" for result in results),
            "medium_confidence_count": sum(result.final_confidence == "MEDIUM" for result in results),
            "low_confidence_count": sum(result.final_confidence == "LOW" for result in results),
            "mean_geometry_score": float(np.mean(geometry)) if geometry else 0.0,
            "per_aoi_counts": per_aoi,
            "routing_counts": {
                action: int((routing_counts or {}).get(action, 0))
                for action in ("USE_EXISTING", "VERIFY", "DEFER", "UNAVAILABLE")
            },
        }

    @staticmethod
    def _check_cancellation(cancellation: Any | None) -> None:
        if WeightedMappingV3Service._is_cancellation_requested(cancellation):
            raise HeadGazeError(
                ErrorCode.JOB_CANCELLED,
                "Stable V3 AOI mapping was cancelled by the user.",
                recoverable=True,
            )

    @staticmethod
    def _is_cancellation_requested(cancellation: Any | None) -> bool:
        """Accept both the application port and the V01 token at this boundary."""
        if cancellation is None:
            return False
        for method_name in ("is_cancel_requested", "is_cancelled"):
            method = getattr(cancellation, method_name, None)
            if callable(method):
                return bool(method())
        return False

    @staticmethod
    def _translate_runtime_failure(exc: Exception) -> Exception:
        """Convert internal V3 runtime/P0 exceptions into public API errors."""
        if isinstance(exc, WeightedMappingV3RuntimeFailure):
            is_oom = "CUDA_OOM" in str(exc.code)
            return HeadGazeError(
                ErrorCode.FIXATION_ATTRIBUTION_UNAVAILABLE,
                f"Stable YOLO V3 {exc.component} initialization failed: {exc}",
                message_params={
                    "v3_failure_code": exc.code,
                    "component": exc.component,
                    "details": exc.details,
                },
                recoverable=exc.recoverable,
                suggested_action=(
                    "Close other GPU tasks, pause video preview, or switch device to CPU and retry."
                    if is_oom
                    else "Check the configured V3 model files and runtime dependencies, then retry."
                ),
            )
        if isinstance(exc, WeightedMappingV3ContextFailure):
            code = (
                ErrorCode.SOURCE_NOT_READABLE
                if exc.code.startswith("SOURCE_VIDEO_")
                else ErrorCode.SOURCE_SCHEMA_UNSUPPORTED
            )
            return HeadGazeError(
                code,
                f"Stable YOLO V3 source context failed ({exc.code}): {exc}",
                message_params={"v3_failure_code": exc.code, "details": exc.details},
                recoverable=True,
                suggested_action="Check that the selected source video and source-mapped fixation gaze frames are readable and complete.",
            )
        return exc


def _short_id(value: Any) -> str:
    raw = _text(value)
    digits = ""
    for character in reversed(raw):
        if not character.isdigit():
            break
        digits = character + digits
    return digits.zfill(6) if digits else raw.rsplit(":", 1)[-1]


def _json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.ndarray):
        return {"array_shape": list(value.shape), "array_dtype": str(value.dtype)}
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        return value.item()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


_STAGE_TIMING_PROPOSAL_COUNTERS = (
    "sam_fallback_count",
    "yolo_detection_count",
    "custom_yolo_detection_count",
)


def _new_stage_timing_summary() -> dict[str, Any]:
    return {"fixation_count": 0, "stages": {}, "proposal_counters": {}}


def _accumulate_stage_timings(summary: dict[str, Any], timings: Mapping[str, float]) -> None:
    """Fold one fixation's per-stage seconds into a run-level sum, count and max per stage."""
    summary["fixation_count"] = int(summary.get("fixation_count", 0)) + 1
    stages = summary.setdefault("stages", {})
    for key, value in timings.items():
        seconds = float(value)
        entry = stages.setdefault(str(key), {"sum_s": 0.0, "count": 0, "max_s": 0.0})
        entry["sum_s"] += seconds
        entry["count"] += 1
        entry["max_s"] = max(float(entry["max_s"]), seconds)


def _accumulate_proposal_counters(summary: dict[str, Any], proposal_stats: Mapping[str, Any]) -> None:
    counters = summary.setdefault("proposal_counters", {})
    for key in _STAGE_TIMING_PROPOSAL_COUNTERS:
        counters[key] = int(counters.get(key, 0)) + int(proposal_stats.get(key, 0) or 0)


def _stage_timing_summary_payload(
    summary: Mapping[str, Any], routing_counts: Mapping[str, int]
) -> dict[str, Any]:
    """Return the JSON-safe run.json form of the accumulator, with floats rounded to 4 decimals."""
    stages = {
        str(key): {
            "sum_s": round(float(entry["sum_s"]), 4),
            "count": int(entry["count"]),
            "max_s": round(float(entry["max_s"]), 4),
        }
        for key, entry in sorted(dict(summary.get("stages", {})).items())
    }
    return {
        "fixation_count": int(summary.get("fixation_count", 0)),
        "stages": stages,
        "proposal_counters": {
            str(key): int(value)
            for key, value in dict(summary.get("proposal_counters", {})).items()
        },
        "routing_counts": {str(key): int(value) for key, value in routing_counts.items()},
    }


def references_by_aoi(references: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return one stable AOI entry per referenced AOI ID, in library order."""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for reference in references:
        aoi_id = str(reference.get("aoi_id") or "")
        if aoi_id and aoi_id not in seen:
            seen.add(aoi_id)
            result.append({"aoi_id": aoi_id})
    return result


class _V3SourceBundle:
    def __init__(
        self,
        *,
        source: Any,
        video_path: Path,
        analysis_source_id: str,
        analysis_source_kind: str,
        event_run_id: str | None,
        fixation_items: Sequence[dict[str, Any]],
        source_video_sha256: str,
        expected_source_size: tuple[int, int] | None,
        transfer_run_id: str | None,
        alignment_id: str | None,
        event_projection_id: str | None,
        source_inputs: Mapping[str, Any],
    ) -> None:
        self.source = source
        self.video_path = Path(video_path)
        self.analysis_source_id = analysis_source_id
        self.analysis_source_kind = analysis_source_kind
        self.event_run_id = event_run_id
        self.fixation_items = tuple(dict(item) for item in fixation_items)
        self.source_video_sha256 = source_video_sha256
        self.expected_source_size = expected_source_size
        self.transfer_run_id = transfer_run_id
        self.alignment_id = alignment_id
        self.event_projection_id = event_projection_id
        self.source_inputs = dict(source_inputs)

    def to_manifest(self) -> dict[str, Any]:
        return {
            "analysis_source_id": self.analysis_source_id,
            "analysis_source_kind": self.analysis_source_kind,
            "event_run_id": self.event_run_id,
            "video_path": str(self.video_path),
            "source_video_sha256": self.source_video_sha256,
            "expected_source_size": list(self.expected_source_size) if self.expected_source_size else None,
            "transfer_run_id": self.transfer_run_id,
            "alignment_id": self.alignment_id,
            "event_projection_id": self.event_projection_id,
            "inputs": dict(self.source_inputs),
        }


__all__ = [
    "WeightedMappingV3ModelAssetResolver",
    "WeightedMappingV3Service",
]
