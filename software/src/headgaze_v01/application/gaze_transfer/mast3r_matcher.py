"""MASt3R correspondence matcher and view prefetcher."""

from __future__ import annotations

from concurrent.futures import (
    Future,
    ThreadPoolExecutor,
)
from contextlib import nullcontext
import gc
import re
import sys
import time
import warnings
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Optional,
    Sequence,
)
import cv2
import numpy as np
import torch

if TYPE_CHECKING:  # annotations only; keeps sync_interfaces out of the runtime import graph
    from headgaze_v01.application.sync_interfaces import (
        CorrespondenceMatcher,
        MatcherFactory,
        PointTracker,
        TrackerFactory,
    )

from headgaze_v01.application.cuda_memory_policy import (
    CudaMemoryPlan,
    degrade_sync_memory_plan,
    sync_mast3r_resident_capacity,
)
from headgaze_v01.infrastructure.cuda_memory import (
    is_cuda_oom,
    release_cuda_temporaries,
)

from headgaze_v01.application.gaze_transfer._shared import (
    _record_execution_duration,
    _record_execution_timing,
    as_numpy,
    empty_cache,
)
from headgaze_v01.application.gaze_transfer.cotracker_runner import (
    _module_tensor_storage_bytes,
    _PinnedSubmoduleStager,
)
from headgaze_v01.application.gaze_transfer.logging_io import CsvLogger
from headgaze_v01.application.gaze_transfer.models import (
    Config,
    CorrespondenceSet,
    ImageTransform,
    PreparedMast3RViewPair,
)


class Mast3RMatcher:
    """Load MASt3R once and return sparse reciprocal descriptor matches."""

    def __init__(
        self,
        config: Config,
        logger: CsvLogger,
        device: str,
        memory_plan: Optional[CudaMemoryPlan] = None,
    ) -> None:
        self.config = config
        self.logger = logger
        self.device = device
        self.memory_plan = memory_plan
        # FP16 only on CUDA; on CPU the request falls back to FP32 and the
        # runtime metrics record which precision was actually used.
        requested_precision = str(getattr(config, "mast3r_precision", "fp32")).strip().lower()
        self.precision = (
            "fp16"
            if requested_precision == "fp16" and str(device).startswith("cuda") and torch.cuda.is_available()
            else "fp32"
        )
        self.stage_diagnostics: list[dict[str, Any]] = []
        requested_match_device = str(config.mast3r_match_device).strip().lower()
        if requested_match_device == "auto":
            if memory_plan is not None and memory_plan.mast3r_matcher_device in {"cpu", "cuda"}:
                if memory_plan.mast3r_matcher_device == "cuda" and str(device).startswith("cuda"):
                    self.correspondence_device = device
                else:
                    self.correspondence_device = "cpu"
            else:
                self.correspondence_device = device if str(device).startswith("cuda") else "cpu"
        elif requested_match_device == "cuda":
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA correspondence matching was requested, but CUDA is unavailable")
            self.correspondence_device = device if str(device).startswith("cuda") else "cuda"
        elif requested_match_device == "cpu":
            self.correspondence_device = "cpu"
        else:
            raise ValueError("mast3r_match_device must be 'cpu', 'cuda', or 'auto'")
        self.model: Any = None
        self.symmetric_inference: Any = None
        self._default_symmetric_inference: Any = None
        self.extract_correspondences: Any = None
        self.ImgNorm: Any = None
        self._enc_stager: Optional[_PinnedSubmoduleStager] = None
        self._dec_stager: Optional[_PinnedSubmoduleStager] = None
        self._resident_cuda = False
        self._resident_path_was_enabled = False
        self._resident_cleanup_interval = 32
        self._resident_cleanup_count = 0
        self._resident_cleanup_seconds = 0.0
        self._resident_fallback_count = 0
        self._resident_completed_matches = 0
        self._resident_last_cleanup_match = 0
        self._resident_last_cleanup_reason: Optional[str] = None
        self._resident_model_parameter_bytes = 0
        self._close_cleanup_seconds = 0.0
        self._closed = False
        self.residency_decision: dict[str, Any] = {}
        self.cache: dict[tuple[int, int], CorrespondenceSet] = {}
        self.available = False
        self.match_invocation_count = 0

        if config.mast3r_weights is None or not config.mast3r_weights.is_file():
            raise FileNotFoundError(f"MASt3R checkpoint not found: {config.mast3r_weights}")

        package_root = config.package_root or (config.input_dir.parent / "github_package")
        package_dir = package_root / "mast3r"
        dust3r_dir = package_dir / "dust3r"
        for path in (package_dir, dust3r_dir):
            if str(path) not in sys.path:
                sys.path.insert(0, str(path))

        # The upstream MASt3R/DUSt3R code uses the deprecated torch.cuda.amp.autocast
        # decorator; newer PyTorch warns on every matched pair, which floods the
        # app log without telling the user anything.
        warnings.filterwarnings(
            "ignore",
            message=r"`torch\.cuda\.amp\.autocast\(args\.\.\.\)` is deprecated",
            category=FutureWarning,
        )
        from dust3r.utils.image import ImgNorm
        from mast3r.cloud_opt.sparse_ga import extract_correspondences, symmetric_inference
        from mast3r.model import AsymmetricMASt3R

        self.ImgNorm = ImgNorm
        self.symmetric_inference = symmetric_inference
        self._default_symmetric_inference = symmetric_inference
        self.extract_correspondences = extract_correspondences

        logger.log(
            "mast3r_init",
            "Loading MASt3R checkpoint",
            input_file=str(config.mast3r_weights),
            device=device,
            correspondence_device=self.correspondence_device,
        )
        t0 = time.time()
        try:
            model = AsymmetricMASt3R.from_pretrained(str(config.mast3r_weights)).eval()
            staged_names = (
                "enc_blocks",
                "dec_blocks",
                "dec_blocks2",
                "downstream_head1",
                "downstream_head2",
            )
            cuda_model_path = (
                str(device).startswith("cuda")
                and torch.cuda.is_available()
                and all(hasattr(model, name) for name in staged_names)
            )
            if cuda_model_path:
                model_bytes = _module_tensor_storage_bytes(model)
                self._resident_model_parameter_bytes = model_bytes
                if bool(getattr(config, "enable_mast3r_resident_cuda", True)):
                    self.residency_decision = sync_mast3r_resident_capacity(
                        memory_plan
                        if memory_plan is not None
                        else CudaMemoryPlan(
                            pipeline="sync_gaze_transfer",
                            requested_device=str(device),
                            resolved_device=str(device),
                            tier="unprobed_cuda",
                            can_initialize_required=True,
                            reason_code="CUDA_PROBE_UNAVAILABLE",
                            reason_message="CUDA capacity plan was not supplied.",
                            required_min_free_bytes=0,
                            observed_free_bytes=None,
                            observed_total_bytes=None,
                            component_residency={"mast3r": "gpu"},
                        ),
                        model_bytes,
                    )
                else:
                    self.residency_decision = {
                        "eligible": False,
                        "reason": "resident_cuda_disabled_by_config",
                        "model_parameter_bytes": model_bytes,
                    }
                resident_requested = bool(self.residency_decision["eligible"])
                if resident_requested:
                    try:
                        self.model = model.to(device).eval()
                        self._resident_cuda = True
                        self._resident_path_was_enabled = True
                    except Exception as exc:
                        if not is_cuda_oom(exc, torch_module=torch):
                            raise
                        release_cuda_temporaries(torch, device=device)
                        model.to("cpu")
                        self.residency_decision["eligible"] = False
                        self.residency_decision["reason"] = "resident_model_init_oom_fell_back_to_staging"
                        self.residency_decision["initialization_oom"] = str(exc)
                        logger.log(
                            "mast3r_residency",
                            "Resident MASt3R initialization ran out of VRAM; using pinned staging",
                            status="warning",
                            **self.residency_decision,
                        )
                if not self._resident_cuda:
                    self._initialize_staged_model(model, staged_names, device)
                logger.log(
                    "mast3r_residency",
                    "Selected MASt3R weight residency",
                    status="ok",
                    residency="resident_cuda" if self._resident_cuda else "pinned_staged",
                    **self.residency_decision,
                )
            else:
                self.model = model.to(device).eval()
        except Exception as exc:
            if is_cuda_oom(exc, torch_module=torch):
                release_cuda_temporaries(torch, device=device)
                raise RuntimeError(f"[MAST3R_INIT_CUDA_OOM] {exc}") from exc
            raise
        self.available = True
        logger.log(
            "mast3r_init",
            "MASt3R model loaded",
            input_file=str(config.mast3r_weights),
            device=device,
            elapsed_sec=round(time.time() - t0, 3),
        )

    def _initialize_staged_model(
        self,
        model: torch.nn.Module,
        staged_names: Sequence[str],
        device: str,
    ) -> None:
        """Keep the established pinned-CPU staging path for constrained VRAM."""
        self._enc_stager = _PinnedSubmoduleStager(model.enc_blocks)
        self._dec_stager = _PinnedSubmoduleStager(
            torch.nn.ModuleList(
                [
                    model.dec_blocks,
                    model.dec_blocks2,
                    model.downstream_head1,
                    model.downstream_head2,
                ]
            )
        )
        self._enc_stager.offload_to_cpu()
        self._dec_stager.offload_to_cpu()
        for name, child in model.named_children():
            if name not in staged_names:
                child.to(device)
        for param in model.parameters(recurse=False):
            param.data = param.data.to(device)
        for buf in model.buffers(recurse=False):
            buf.data = buf.data.to(device)
        self.model = model.eval()

    def _switch_resident_model_to_staged(self) -> None:
        """Move resident weights back to CPU after OOM and restore staging."""
        if not self._resident_cuda or self.model is None:
            return
        self.model.to("cpu")
        staged_names = (
            "enc_blocks",
            "dec_blocks",
            "dec_blocks2",
            "downstream_head1",
            "downstream_head2",
        )
        self._initialize_staged_model(self.model, staged_names, self.device)
        self._resident_cuda = False
        self._resident_fallback_count += 1
        self.residency_decision["eligible"] = False
        self.residency_decision["reason"] = "resident_match_oom_fell_back_to_staging"

    def _maybe_cleanup_resident(self, timing_sink: Optional[dict[str, Any]]) -> None:
        """Avoid per-match collection while retaining periodic and pressure cleanup."""
        self._resident_completed_matches += 1
        reason: Optional[str] = None
        since_cleanup = self._resident_completed_matches - self._resident_last_cleanup_match
        if since_cleanup >= self._resident_cleanup_interval:
            reason = "periodic"
        elif since_cleanup >= 8:
            try:
                free_bytes, _total_bytes = torch.cuda.mem_get_info(self.device)
                if int(free_bytes) < max(1 * 1024**3, self._resident_model_parameter_bytes // 4):
                    reason = "memory_pressure"
            except Exception:
                # A transient telemetry failure must not affect matching.
                pass
        if reason is None:
            return
        started_at = time.perf_counter()
        release_cuda_temporaries(torch, device=self.device)
        elapsed = max(0.0, time.perf_counter() - started_at)
        self._resident_cleanup_count += 1
        self._resident_cleanup_seconds += elapsed
        self._resident_last_cleanup_match = self._resident_completed_matches
        self._resident_last_cleanup_reason = reason
        if timing_sink is not None:
            _record_execution_duration(
                timing_sink,
                "mast3r_resident_cleanup",
                elapsed,
                details={"reason": reason, "match_count": self._resident_completed_matches},
            )

    def runtime_metrics(self) -> dict[str, Any]:
        if self._resident_cuda:
            residency = "resident_cuda"
        elif self._enc_stager is not None:
            residency = "pinned_staged"
        else:
            residency = str(self.device)
        return {
            "mast3r_weight_residency": residency,
            "mast3r_residency_decision": dict(self.residency_decision),
            "mast3r_model_parameter_bytes": self._resident_model_parameter_bytes,
            "mast3r_resident_fallback_count": self._resident_fallback_count,
            "mast3r_resident_cleanup_count": self._resident_cleanup_count,
            "mast3r_resident_cleanup_seconds": round(self._resident_cleanup_seconds, 6),
            "mast3r_resident_last_cleanup_reason": self._resident_last_cleanup_reason,
            "mast3r_close_cleanup_seconds": round(self._close_cleanup_seconds, 6),
            "mast3r_match_invocations": self.match_invocation_count,
            "mast3r_precision_requested": str(getattr(self.config, "mast3r_precision", "fp32")),
            "mast3r_precision_used": getattr(self, "precision", "fp32"),
        }

    def _body_precision(self) -> Any:
        """FP16 autocast for the encoder/decoder when requested on CUDA; heads stay FP32."""
        if getattr(self, "precision", "fp32") == "fp16":
            return torch.autocast("cuda", dtype=torch.float16)
        return nullcontext()

    def close(self) -> None:
        """Release model and staging references once matching has completed."""
        if self._closed:
            return
        self._closed = True
        self.model = None
        self._enc_stager = None
        self._dec_stager = None
        self.cache.clear()
        started_at = time.perf_counter()
        release_cuda_temporaries(torch, device=self.device)
        elapsed = max(0.0, time.perf_counter() - started_at)
        self._close_cleanup_seconds += elapsed
        if self._resident_path_was_enabled:
            self._resident_cleanup_count += 1
            self._resident_cleanup_seconds += elapsed
            self._resident_last_cleanup_reason = "run_end"

    def _staged_symmetric_descriptors(
        self,
        scene_view: dict[str, Any],
        action_view: dict[str, Any],
    ) -> tuple[list[torch.Tensor], list[torch.Tensor]]:
        use_staging = not self._resident_cuda
        if use_staging:
            assert self._enc_stager is not None and self._dec_stager is not None
        shape1 = scene_view["true_shape"]
        shape2 = action_view["true_shape"]
        if not torch.is_tensor(shape1):
            shape1 = torch.from_numpy(shape1)
        if not torch.is_tensor(shape2):
            shape2 = torch.from_numpy(shape2)
        shape1 = shape1.to(self.device, non_blocking=True)
        shape2 = shape2.to(self.device, non_blocking=True)
        img1 = scene_view["img"].to(self.device, non_blocking=True)
        img2 = action_view["img"].to(self.device, non_blocking=True)

        if use_staging:
            self._dec_stager.offload_to_cpu()
            empty_cache(self.device)
            self._enc_stager.load_to_cuda(self.device)
        with self._body_precision():
            feat1, feat2, pos1, pos2 = self.model._encode_image_pairs(
                img1, img2, shape1, shape2
            )
        del img1, img2
        if use_staging:
            self._enc_stager.offload_to_cpu()
            empty_cache(self.device)

        if use_staging:
            self._dec_stager.load_to_cuda(self.device)
        with self._body_precision():
            dec1, dec2 = self.model._decoder(feat1, pos1, feat2, pos2)
        with torch.amp.autocast("cuda", enabled=False):
            res11 = self.model._downstream_head(1, [tok.float() for tok in dec1], shape1)
            del dec1
            res21 = self.model._downstream_head(2, [tok.float() for tok in dec2], shape2)
            del dec2
        feat11 = res11["desc"][0].detach()
        qonf11 = res11["desc_conf"][0].detach()
        feat21 = res21["desc"][0].detach()
        qonf21 = res21["desc_conf"][0].detach()
        del res11, res21

        with self._body_precision():
            dec2, dec1 = self.model._decoder(feat2, pos2, feat1, pos1)
        del feat1, feat2, pos1, pos2
        with torch.amp.autocast("cuda", enabled=False):
            res22 = self.model._downstream_head(1, [tok.float() for tok in dec2], shape2)
            del dec2
            res12 = self.model._downstream_head(2, [tok.float() for tok in dec1], shape1)
            del dec1
        feat22 = res22["desc"][0].detach()
        qonf22 = res22["desc_conf"][0].detach()
        feat12 = res12["desc"][0].detach()
        qonf12 = res12["desc_conf"][0].detach()
        del res22, res12

        if use_staging:
            self._dec_stager.offload_to_cpu()
            empty_cache(self.device)
        return [feat11, feat21, feat22, feat12], [qonf11, qonf21, qonf22, qonf12]

    def _transform(self, width: int, height: int) -> ImageTransform:
        size = int(self.config.mast3r_size)
        patch_size = 16
        scale = size / max(width, height)
        resized_width = int(round(width * scale))
        resized_height = int(round(height * scale))
        cx, cy = resized_width // 2, resized_height // 2
        half_width = ((2 * cx) // patch_size) * patch_size // 2
        half_height = ((2 * cy) // patch_size) * patch_size // 2
        crop_left = int(round(cx - half_width))
        crop_top = int(round(cy - half_height))
        model_width = int(2 * half_width)
        model_height = int(2 * half_height)
        return ImageTransform(
            original_width=width,
            original_height=height,
            scale=scale,
            resized_width=resized_width,
            resized_height=resized_height,
            crop_left=crop_left,
            crop_top=crop_top,
            model_width=model_width,
            model_height=model_height,
        )

    def _make_view(self, frame_bgr: np.ndarray) -> tuple[dict[str, Any], ImageTransform]:
        from PIL import Image

        height, width = frame_bgr.shape[:2]
        transform = self._transform(width, height)
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        pil = Image.fromarray(rgb)
        resample = Image.Resampling.LANCZOS if max(width, height) > self.config.mast3r_size else Image.Resampling.BICUBIC
        resized = pil.resize((transform.resized_width, transform.resized_height), resample=resample)
        cropped = resized.crop(
            (
                transform.crop_left,
                transform.crop_top,
                transform.crop_left + transform.model_width,
                transform.crop_top + transform.model_height,
            )
        )
        tensor = self.ImgNorm(cropped)[None]
        view = {
            "img": tensor,
            "true_shape": np.int32([[transform.model_height, transform.model_width]]),
            "instance": "sync4",
        }
        return view, transform

    def prepare_view_pair(
        self,
        frame_pair: tuple[int, int],
        scene_frame_bgr: np.ndarray,
        action_frame_bgr: np.ndarray,
    ) -> PreparedMast3RViewPair:
        """Prepare the same CPU image views used by ``match`` without inference."""
        started_at = time.perf_counter()
        scene_view, scene_transform = self._make_view(scene_frame_bgr)
        action_view, action_transform = self._make_view(action_frame_bgr)
        if scene_view["img"].device.type != "cpu" or action_view["img"].device.type != "cpu":
            raise RuntimeError("MASt3R view prefetch must produce CPU tensors")
        return PreparedMast3RViewPair(
            frame_pair=(int(frame_pair[0]), int(frame_pair[1])),
            scene_view=scene_view,
            scene_transform=scene_transform,
            action_view=action_view,
            action_transform=action_transform,
            prepare_wall_seconds=max(0.0, time.perf_counter() - started_at),
        )

    @staticmethod
    def _normalize_confidence(confidence_raw: np.ndarray) -> np.ndarray:
        # The released MASt3R checkpoint uses exp confidence with a lower
        # bound of 0 for descriptor confidence, not a [0, 1] probability.
        # This monotonic transform makes the roadmap threshold interpretable.
        return 1.0 - np.exp(-np.clip(confidence_raw.astype(np.float32), 0.0, 20.0))

    def _save_match_profile(self, profiler: Any, profile_index: int, context: dict[str, Any]) -> None:
        """Persist a short operator trace without making it part of mapping output."""
        if profiler is None:
            return
        profile_dir = self.config.output_dir / "profiles"
        profile_dir.mkdir(parents=True, exist_ok=True)
        context_parts = []
        for key, prefix in (("fixation_id", "f"), ("candidate_role", ""), ("scene_frame", "s"), ("action_frame", "a")):
            value = context.get(key)
            if value is None:
                continue
            safe_value = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value)).strip("_")
            if safe_value:
                context_parts.append(f"{prefix}{safe_value}")
        suffix = "_".join(context_parts) or "match"
        stem = f"mast3r_trace_{profile_index:02d}_{suffix}"
        trace_path = profile_dir / f"{stem}.json"
        profiler.export_chrome_trace(str(trace_path))

        summary_path: Optional[Path] = None
        try:
            averages = profiler.key_averages()
            try:
                table = averages.table(sort_by="self_cuda_time_total", row_limit=80)
            except (KeyError, RuntimeError, AttributeError):
                table = averages.table(sort_by="self_device_time_total", row_limit=80)
            summary_path = profile_dir / f"{stem}_operators.txt"
            summary_path.write_text(table, encoding="utf-8")
        except Exception as exc:
            self.logger.log(
                "mast3r_profile",
                "Operator summary was unavailable; Chrome trace was still saved",
                status="warning",
                trace_file=str(trace_path),
                error=str(exc),
            )
        self.logger.log(
            "mast3r_profile",
            "Saved representative MASt3R CPU/CUDA operator trace",
            status="ok",
            trace_file=str(trace_path),
            operator_summary_file=str(summary_path) if summary_path else None,
            **context,
        )

    def match(
        self,
        scene_frame_bgr: np.ndarray,
        action_frame_bgr: np.ndarray,
        *,
        timing_sink: Optional[dict[str, Any]] = None,
        timing_context: Optional[dict[str, Any]] = None,
        prepared_views: Optional[PreparedMast3RViewPair] = None,
    ) -> CorrespondenceSet:
        context = dict(timing_context or {})
        fixation_id = context.get("fixation_id")
        self.match_invocation_count += 1
        profile_index = self.match_invocation_count
        profile_this_match = 0 < self.config.profile_mast3r_matches >= profile_index
        profile_details = {
            **context,
            "profiled_trace": profile_this_match,
            "match_invocation": profile_index,
            "correspondence_device": self.correspondence_device,
            "view_prefetch_hit": prepared_views is not None,
        }

        def record_wall(stage: str, started_at: float, **details: Any) -> None:
            if timing_sink is None:
                return
            _record_execution_timing(
                timing_sink,
                stage,
                started_at,
                fixation_id=int(fixation_id) if fixation_id is not None else None,
                details={**profile_details, **details},
            )

        expected_pair = (context.get("scene_frame"), context.get("action_frame"))
        if prepared_views is not None:
            prepared_pair = tuple(int(value) for value in prepared_views.frame_pair)
            if all(value is not None for value in expected_pair) and prepared_pair != tuple(
                int(value) for value in expected_pair
            ):
                raise ValueError(
                    f"Prepared MASt3R views are for {prepared_pair}, expected {expected_pair}"
                )
            if (
                prepared_views.scene_view["img"].device.type != "cpu"
                or prepared_views.action_view["img"].device.type != "cpu"
            ):
                raise ValueError("Prepared MASt3R views must remain on CPU until inference")
            scene_view = prepared_views.scene_view
            scene_transform = prepared_views.scene_transform
            action_view = prepared_views.action_view
            action_transform = prepared_views.action_transform
            if timing_sink is not None:
                _record_execution_duration(
                    timing_sink,
                    "mast3r_view_prepare_cpu_prefetch",
                    prepared_views.prepare_wall_seconds,
                    fixation_id=int(fixation_id) if fixation_id is not None else None,
                    details={**profile_details, "prefetch_hit": True, "frame_pair": prepared_pair},
                )
        else:
            started_at = time.perf_counter()
            scene_view, scene_transform = self._make_view(scene_frame_bgr)
            record_wall("mast3r_view_prepare_scene", started_at)
            started_at = time.perf_counter()
            action_view, action_transform = self._make_view(action_frame_bgr)
            record_wall("mast3r_view_prepare_action", started_at)

        activities = [torch.profiler.ProfilerActivity.CPU]
        cuda_enabled = self.device.startswith("cuda") and torch.cuda.is_available()
        if cuda_enabled:
            activities.append(torch.profiler.ProfilerActivity.CUDA)

        results: Any = None
        features: Optional[list[torch.Tensor]] = None
        confidences: Optional[list[torch.Tensor]] = None
        xy1: Any = None
        xy2: Any = None
        confidence: Any = None
        descriptor_payload_bytes = 0
        profiler: Any = None
        inference_start_event: Any = None
        inference_end_event: Any = None

        # A resident attempt may OOM, the first staged retry may still OOM in
        # CUDA correspondence search, and the final same-pair attempt then
        # uses CPU correspondence search. Keep all three retries bounded.
        for attempt in range(3):
            profile_details["correspondence_device"] = self.correspondence_device
            profiler_context = (
                torch.profiler.profile(
                    activities=activities,
                    record_shapes=False,
                    profile_memory=False,
                    with_stack=False,
                )
                if (profile_this_match and attempt == 0)
                else nullcontext()
            )
            inference_start_event = torch.cuda.Event(enable_timing=True) if cuda_enabled else None
            inference_end_event = torch.cuda.Event(enable_timing=True) if cuda_enabled else None
            inference_started_at = time.perf_counter()
            results = None
            features = None
            confidences = None
            try:
                with profiler_context as profiler:
                    with torch.inference_mode():
                        if inference_start_event is not None:
                            inference_start_event.record(torch.cuda.current_stream())
                        with torch.profiler.record_function("MASt3R.symmetric_inference"):
                            if (
                                cuda_enabled
                                and (
                                    self._resident_cuda
                                    or (
                                        self._enc_stager is not None
                                        and self._dec_stager is not None
                                    )
                                )
                                and self.symmetric_inference is self._default_symmetric_inference
                            ):
                                features, confidences = self._staged_symmetric_descriptors(
                                    scene_view,
                                    action_view,
                                )
                            else:
                                results = self.symmetric_inference(
                                    self.model,
                                    scene_view,
                                    action_view,
                                    device=self.device,
                                )
                        if inference_end_event is not None:
                            inference_end_event.record(torch.cuda.current_stream())
                        record_wall("mast3r_inference_host_enqueue", inference_started_at)

                        feature_prepare_started_at = time.perf_counter()
                        if results is not None:
                            features = [result["desc"][0].detach() for result in results]
                            confidences = [result["desc_conf"][0].detach() for result in results]
                            del results
                            results = None
                        assert features is not None and confidences is not None
                        descriptor_payload_bytes = sum(
                            tensor.numel() * tensor.element_size() for tensor in features + confidences
                        )
                        record_wall(
                            "mast3r_feature_tensor_prepare",
                            feature_prepare_started_at,
                            descriptor_payload_bytes=descriptor_payload_bytes,
                        )

                        extract_started_at = time.perf_counter()
                        with torch.profiler.record_function("MASt3R.extract_correspondences_cpu"):
                            xy1, xy2, confidence = self.extract_correspondences(
                                features,
                                confidences,
                                subsample=self.config.mast3r_subsample,
                                device=self.correspondence_device,
                            )
                        record_wall(
                            "mast3r_extract_correspondences_wall",
                            extract_started_at,
                            descriptor_payload_bytes=descriptor_payload_bytes,
                        )
                break
            except Exception as exc:
                results = None
                features = None
                confidences = None
                if self._enc_stager is not None and not self._resident_cuda:
                    self._enc_stager.offload_to_cpu()
                if self._dec_stager is not None and not self._resident_cuda:
                    self._dec_stager.offload_to_cpu()
                if not is_cuda_oom(exc, torch_module=torch):
                    raise
                was_resident = self._resident_cuda
                oom_cleanup_started_at = time.perf_counter()
                release_cuda_temporaries(torch, device=self.device)
                if was_resident:
                    self._resident_cleanup_count += 1
                    self._resident_cleanup_seconds += max(
                        0.0, time.perf_counter() - oom_cleanup_started_at
                    )
                    self._resident_last_cleanup_reason = "oom"
                if self._resident_cuda:
                    try:
                        self._switch_resident_model_to_staged()
                    except Exception as fallback_exc:
                        if is_cuda_oom(fallback_exc, torch_module=torch):
                            raise RuntimeError(
                                f"[MAST3R_MATCH_CUDA_OOM] Resident fallback could not stage weights: {fallback_exc}"
                            ) from fallback_exc
                        raise
                    diag = {
                        "stage": "mast3r_match",
                        "event": "cuda_oom_fallback_staged_resident_weights",
                        "fixation_id": fixation_id,
                        "correspondence_device": self.correspondence_device,
                        "mast3r_size": int(self.config.mast3r_size),
                        "error": str(exc),
                    }
                    self.stage_diagnostics.append(diag)
                    self.logger.log(
                        "mast3r_oom_fallback",
                        "Resident MASt3R ran out of VRAM; retrying the same pair with pinned staging",
                        status="warning",
                        fixation_id=fixation_id,
                        correspondence_device=self.correspondence_device,
                    )
                    continue
                if str(self.correspondence_device).startswith("cuda") and attempt < 2:
                    self.correspondence_device = "cpu"
                    if self.memory_plan is not None:
                        degraded_plan = degrade_sync_memory_plan(
                            self.memory_plan, stage="mast3r_match", reason=str(exc)
                        )
                        if degraded_plan is not None:
                            self.memory_plan = degraded_plan
                    diag = {
                        "stage": "mast3r_match",
                        "event": "cuda_oom_fallback_cpu_correspondence",
                        "fixation_id": fixation_id,
                        "correspondence_device": "cpu",
                        "mast3r_size": int(self.config.mast3r_size),
                        "error": str(exc),
                    }
                    self.stage_diagnostics.append(diag)
                    self.logger.log(
                        "mast3r_oom_fallback",
                        "MASt3R CUDA OOM; retrying with correspondence_device='cpu'",
                        status="warning",
                        fixation_id=fixation_id,
                        correspondence_device="cpu",
                    )
                    continue
                raise RuntimeError(f"[MAST3R_MATCH_CUDA_OOM] {exc}") from exc

        if inference_end_event is not None and timing_sink is not None:
            # extract_correspondences has already copied the returned matches to
            # CPU; synchronize this recorded boundary to make CUDA event timing
            # available without inserting a sync before the CPU extraction.
            inference_end_event.synchronize()
            _record_execution_duration(
                timing_sink,
                "mast3r_inference_cuda_event",
                inference_start_event.elapsed_time(inference_end_event) / 1000.0,
                fixation_id=int(fixation_id) if fixation_id is not None else None,
                details={**profile_details, "descriptor_payload_bytes": descriptor_payload_bytes},
            )

        if profile_this_match and profiler is not None:
            try:
                self._save_match_profile(profiler, profile_index, context)
            except Exception as exc:
                # Export is observational. A trace filesystem/API failure must
                # not discard an otherwise valid mapping result.
                self.logger.log(
                    "mast3r_profile",
                    "Could not save representative operator trace; mapping continues",
                    status="warning",
                    profile_index=profile_index,
                    error=str(exc),
                )

        coordinate_started_at = time.perf_counter()
        xy1 = as_numpy(xy1)
        xy2 = as_numpy(xy2)
        confidence_raw = as_numpy(confidence).astype(np.float32)
        scene_xy = scene_transform.model_to_original(xy1)
        action_xy = action_transform.model_to_original(xy2)

        scene_uv = scene_xy / np.array([scene_frame_bgr.shape[1], scene_frame_bgr.shape[0]], dtype=np.float32)
        action_uv = action_xy / np.array([action_frame_bgr.shape[1], action_frame_bgr.shape[0]], dtype=np.float32)
        valid = (
            np.isfinite(scene_xy).all(axis=1)
            & np.isfinite(action_xy).all(axis=1)
            & (scene_xy[:, 0] >= 0)
            & (scene_xy[:, 0] < scene_frame_bgr.shape[1])
            & (scene_xy[:, 1] >= 0)
            & (scene_xy[:, 1] < scene_frame_bgr.shape[0])
            & (action_xy[:, 0] >= 0)
            & (action_xy[:, 0] < action_frame_bgr.shape[1])
            & (action_xy[:, 1] >= 0)
            & (action_xy[:, 1] < action_frame_bgr.shape[0])
        )
        scene_xy = scene_xy[valid]
        action_xy = action_xy[valid]
        scene_uv = scene_uv[valid]
        action_uv = action_uv[valid]
        confidence_raw = confidence_raw[valid]
        confidence_norm = self._normalize_confidence(confidence_raw)
        record_wall("mast3r_coordinate_unprojection", coordinate_started_at, correspondence_count=int(len(scene_xy)))

        cleanup_started_at = time.perf_counter()
        del features, confidences
        if results is not None:
            del results
        if self._resident_cuda:
            self._maybe_cleanup_resident(timing_sink)
        else:
            gc.collect()
            empty_cache(self.device)
            record_wall("mast3r_match_cleanup", cleanup_started_at)
        return CorrespondenceSet(
            scene_xy=scene_xy,
            action_xy=action_xy,
            scene_uv=scene_uv,
            action_uv=action_uv,
            confidence_raw=confidence_raw,
            confidence_norm=confidence_norm,
            scene_transform=scene_transform,
            action_transform=action_transform,
        )


class _Mast3RViewPrefetcher:
    """Prepare at most one exact frame pair using images already in frame_cache."""

    def __init__(
        self,
        matcher: CorrespondenceMatcher,
        executor: Optional[ThreadPoolExecutor],
        scene_path: Path,
        action_path: Path,
        frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
        run_stats: dict[str, Any],
        fixation_id: int,
    ) -> None:
        self.matcher = matcher
        self.executor = executor
        self.scene_path = str(scene_path)
        self.action_path = str(action_path)
        self.frame_cache = frame_cache
        self.run_stats = run_stats
        self.fixation_id = int(fixation_id)
        self.future: Optional[Future[PreparedMast3RViewPair]] = None
        self.future_pair: Optional[tuple[int, int]] = None
        self.closed = False
        for key in (
            "mast3r_view_prefetch_queued",
            "mast3r_view_prefetch_consumed",
            "mast3r_view_prefetch_discarded",
            "mast3r_view_prefetch_cancelled",
            "mast3r_view_prefetch_failed",
            "mast3r_view_prefetch_cache_miss",
        ):
            self.run_stats.setdefault(key, 0)
        self.run_stats.setdefault("mast3r_view_prefetch_wait_seconds", 0.0)
        self.run_stats.setdefault("mast3r_view_prefetch_prepare_seconds", 0.0)
        self.run_stats.setdefault("mast3r_view_prefetch_discard_wait_seconds", 0.0)
        self.run_stats.setdefault("mast3r_view_prefetch_on_demand", 0)

    def _cached_images(self, pair: tuple[int, int]) -> Optional[tuple[np.ndarray, np.ndarray]]:
        scene_key = (self.scene_path, int(pair[0]))
        action_key = (self.action_path, int(pair[1]))
        if scene_key not in self.frame_cache or action_key not in self.frame_cache:
            self.run_stats["mast3r_view_prefetch_cache_miss"] += 1
            return None
        scene = self.frame_cache[scene_key]
        action = self.frame_cache[action_key]
        if scene is None or action is None:
            self.run_stats["mast3r_view_prefetch_cache_miss"] += 1
            return None
        return scene, action

    def _discard_pending(self) -> None:
        future = self.future
        if future is None:
            return
        pair = self.future_pair
        self.future = None
        self.future_pair = None
        if future.cancel():
            self.run_stats["mast3r_view_prefetch_cancelled"] += 1
            return
        wait_started = time.perf_counter()
        try:
            future.result()
        except Exception:
            self.run_stats["mast3r_view_prefetch_failed"] += 1
        wait_seconds = max(0.0, time.perf_counter() - wait_started)
        self.run_stats["mast3r_view_prefetch_discard_wait_seconds"] += wait_seconds
        self.run_stats["mast3r_view_prefetch_discarded"] += 1
        if pair is not None:
            self.run_stats.setdefault("mast3r_view_prefetch_discarded_pairs", []).append(
                [int(pair[0]), int(pair[1])]
            )

    def schedule(self, frame_pair: Optional[tuple[int, int]]) -> None:
        if self.closed or self.executor is None or frame_pair is None:
            return
        pair = (int(frame_pair[0]), int(frame_pair[1]))
        if self.future is not None and self.future_pair == pair:
            return
        if self.future is not None:
            self._discard_pending()
        images = self._cached_images(pair)
        if images is None:
            return
        self.future_pair = pair
        self.future = self.executor.submit(self.matcher.prepare_view_pair, pair, images[0], images[1])
        self.run_stats["mast3r_view_prefetch_queued"] += 1

    def take(self, frame_pair: tuple[int, int]) -> Optional[PreparedMast3RViewPair]:
        if self.closed or self.executor is None:
            return None
        pair = (int(frame_pair[0]), int(frame_pair[1]))
        # Only consume work that was queued before this match. Scheduling the
        # current pair here would turn prefetch into synchronous worker work and
        # falsely report a hit while adding executor overhead.
        if self.future is None or self.future_pair != pair:
            return None
        future = self.future
        if future is None:
            return None
        self.future = None
        self.future_pair = None
        wait_started = time.perf_counter()
        try:
            prepared = future.result()
        except Exception:
            self.run_stats["mast3r_view_prefetch_failed"] += 1
            return None
        wait_seconds = max(0.0, time.perf_counter() - wait_started)
        self.run_stats["mast3r_view_prefetch_consumed"] += 1
        self.run_stats["mast3r_view_prefetch_wait_seconds"] += wait_seconds
        self.run_stats["mast3r_view_prefetch_prepare_seconds"] += prepared.prepare_wall_seconds
        _record_execution_duration(
            self.run_stats,
            "mast3r_view_prefetch_cpu_prepare",
            prepared.prepare_wall_seconds,
            fixation_id=self.fixation_id,
            event_kind="prefetch_work",
            details={"frame_pair": f"{pair[0]}:{pair[1]}", "prefetch_hit": True},
        )
        _record_execution_duration(
            self.run_stats,
            "mast3r_view_prefetch_wait",
            wait_seconds,
            fixation_id=self.fixation_id,
            event_kind="prefetch_wait",
            details={"frame_pair": f"{pair[0]}:{pair[1]}"},
        )
        if tuple(prepared.frame_pair) != pair:
            self.run_stats["mast3r_view_prefetch_failed"] += 1
            raise RuntimeError(
                f"Prefetched MASt3R views for {prepared.frame_pair}, requested {pair}"
            )
        return prepared

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._discard_pending()
