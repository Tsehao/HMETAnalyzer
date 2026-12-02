"""Composite AOI mapping (Step 06), semantic/YOLO detection and mapping readiness."""
from __future__ import annotations

import functools
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping
import numpy as np
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.api.errors import ErrorCode, HeadGazeError


# Forward gaps up to this many frames are crossed by decoding (grab) instead of seeking.
_COMPOSITE_FETCH_MAX_GRAB_GAP = 150
_COMPOSITE_FALLBACK_FRAME_SHAPE = (1080, 1920, 3)


class _SequentialFrameFetcher:
    """Serve video frames by index for the semantic strategy with cheap forward reads.

    ``CAP_PROP_POS_FRAMES`` re-decodes from the previous keyframe on every call,
    which is very slow on long-GOP video. Forward gaps of at most
    ``max_grab_gap`` frames are therefore crossed with ``grab()``; backward jumps
    and larger gaps seek. An unreadable frame yields a black placeholder so one
    bad frame does not abort the whole run.
    """

    def __init__(
        self,
        video_path_resolver: Callable[[], str],
        *,
        max_grab_gap: int = _COMPOSITE_FETCH_MAX_GRAB_GAP,
    ) -> None:
        self._resolve_video_path = video_path_resolver
        self._max_grab_gap = int(max_grab_gap)
        self._cap: Any | None = None
        # Index the next read() returns; None after a failed read, which forces a seek.
        self._next: int | None = 0
        self.last_read_ok = True

    def __call__(self, frame_index: int) -> Any:
        import cv2

        target = int(frame_index)
        if self._cap is None:
            self._cap = cv2.VideoCapture(self._resolve_video_path())
            self._next = 0
        cap = self._cap
        nxt = self._next

        if nxt is None or target < nxt or target - nxt > self._max_grab_gap:
            cap.set(cv2.CAP_PROP_POS_FRAMES, target)
            nxt = target
        grabbed = True
        for _ in range(target - nxt):
            if not cap.grab():
                grabbed = False
                break
        ok, frame = cap.read() if grabbed else (False, None)

        self._next = target + 1 if ok else None
        # False when the frame could not be read; the photo strategy then leaves it out.
        self.last_read_ok = bool(ok and frame is not None)
        if not ok or frame is None:
            return np.zeros(_COMPOSITE_FALLBACK_FRAME_SHAPE, dtype=np.uint8)
        return frame

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
            self._next = 0


def _holds_mapping_gate(method):
    """Run a composite mapping method while holding the engine's GPU mapping gate."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.photo_gate.mapping():
            return method(self, *args, **kwargs)

    return wrapper


class CompositeFacade:
    """Mixin for ``HeadGazeEngine``: Composite AOI mapping (Step 06), semantic/YOLO detection and mapping readiness. Methods use the engine's ``self.<service>`` attributes."""

    # ------------------------------------------------------------------
    # Composite AOI Mapping (Step 06)
    # ------------------------------------------------------------------

    @property
    def composite_aoi_service(self):
        """Lazily instantiate CompositeAoiMappingService."""
        if self._composite_aoi_service is None:
            from headgaze_v01.application.aoi.composite.service import CompositeAoiMappingService
            from headgaze_v01.application.aoi.composite.model_registry import PretrainedYoloModelRegistry
            from headgaze_v01.application.aoi.fixation.weighted_service_v3 import (
                WeightedMappingV3ModelAssetResolver,
                WeightedMappingV3Service,
            )
            self._composite_aoi_service = CompositeAoiMappingService(
                store=self.store,
                library_service=self.aoi_library_service,
                v3_service=WeightedMappingV3Service(
                    store=self.store,
                    analysis_source_service=self.analysis_source_service,
                    aoi_library_service=self.aoi_library_service,
                    model_asset_resolver=WeightedMappingV3ModelAssetResolver(
                        overrides=self.model_asset_overrides
                    ),
                ),
                model_registry=PretrainedYoloModelRegistry(
                    overrides=self.model_asset_overrides
                ),
                photo_service=self.photo_yolo_service,
            )
        return self._composite_aoi_service

    @staticmethod
    def _coerce_composite_config(config: Any | None):
        """Accept a backend model, DTO view or plain dict as composite config."""
        from headgaze_v01.application.aoi.composite.contracts import CompositeMappingConfig

        if config is None or isinstance(config, CompositeMappingConfig):
            return config
        if hasattr(config, "to_backend_config"):
            config = config.to_backend_config()
        if isinstance(config, Mapping):
            return CompositeMappingConfig.model_validate(dict(config))
        return config

    def prepare_composite_aoi_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: Any | None = None,
        event_run_id: str | None = None,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        fixation_ids: tuple[str | int, ...] | list[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ):
        """Prepare composite AOI mapping execution plan and validate preconditions."""
        # The planner derives the enabled binding scope from the AOI library
        # itself; ``aoi_ids`` mirrors that scope (kept for API compatibility)
        # and ``frame_range`` has no composite equivalent — fixation targeting
        # goes through ``target_fixation_ids``.
        _ = aoi_ids, frame_range
        source_dto = self._resolve_source_quietly(project_id, recording_id, analysis_source_id)
        _plan, preflight = self.composite_aoi_service.prepare(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind or self._source_kind(source_dto),
            config=self._coerce_composite_config(config),
            event_run_id=event_run_id,
            target_fixation_ids=tuple(str(v) for v in fixation_ids) if fixation_ids else (),
            source_video_sha256=self._source_video_sha256(source_dto),
        )
        return preflight

    def _resolve_source_quietly(
        self, project_id: str, recording_id: str, analysis_source_id: str
    ) -> Any | None:
        try:
            return self.analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
        except Exception:
            return None

    @staticmethod
    def _source_kind(source_dto: Any | None) -> str:
        return str(getattr(source_dto, "kind", "") or "original_scene")

    @staticmethod
    def _source_video_sha256(source_dto: Any | None) -> str | None:
        """Video identity used to keep frame AOIs valid across rebuilt synced sources."""
        if source_dto is None or str(getattr(source_dto, "kind", "")) != "synced_external":
            return None
        value = str(getattr(source_dto, "video_sha256", "") or "").strip().lower()
        return value or None

    def _make_composite_frame_fetcher(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> _SequentialFrameFetcher:
        """Serve real BGR video frames for the pretrained-YOLO strategy.

        Without a fetcher the semantic strategy would feed black placeholder
        frames to the detector; the source video is resolved lazily so the
        run still fails fast when the source cannot be opened.
        """

        def resolve_video_path() -> str:
            dto = self.analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
            video_path = str(getattr(dto, "video_path", "") or "").strip()
            if not video_path:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Analysis source '{analysis_source_id}' has no scene video for the semantic strategy.",
                    recoverable=True,
                )
            return video_path

        return _SequentialFrameFetcher(resolve_video_path)

    def _semantic_detection_cache_for(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        source_dto: Any | None,
    ) -> tuple[Path, str] | None:
        """Per-source detection cache location plus the scene video identity; None disables caching."""
        video_path = str(getattr(source_dto, "video_path", "") or "").strip() if source_dto is not None else ""
        if not video_path:
            return None
        try:
            stat = os.stat(video_path)
            video_identity = f"{video_path}|{stat.st_size}|{stat.st_mtime_ns}"
            rec_dir = self.store.recording_path(project_id, recording_id)
        except Exception:
            return None
        safe_source = re.sub(r"[^A-Za-z0-9_.-]", "_", str(analysis_source_id)) or "source"
        cache_path = rec_dir / "derived" / "aoi" / "_semantic_detection_cache" / f"{safe_source}.json"
        return cache_path, video_identity

    def count_composite_mapping_fixations(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        event_run_id: str | None = None,
    ) -> int:
        """Count the fixations a composite AOI mapping run would process."""
        inputs = self.composite_aoi_service._input_loader.load_composite_inputs(
            project_id,
            recording_id,
            analysis_source_id=analysis_source_id,
            event_run_id=event_run_id,
        )
        return len(inputs.fixations)

    @_holds_mapping_gate
    def run_composite_aoi_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: Any | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancellation: Any | None = None,
        event_run_id: str | None = None,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        fixation_ids: tuple[str | int, ...] | list[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
        prepared_scope: Any | None = None,
    ):
        """Run the composite AOI mapping pipeline across enabled strategies."""
        # A fresh ``prepare`` re-validates the library hash, so a replayed
        # ``prepared_scope`` is never trusted for execution.
        _ = prepared_scope, aoi_ids, frame_range
        resolved_source = self._resolve_source_quietly(project_id, recording_id, analysis_source_id)
        plan, preflight = self.composite_aoi_service.prepare(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind or self._source_kind(resolved_source),
            config=self._coerce_composite_config(config),
            event_run_id=event_run_id,
            target_fixation_ids=tuple(str(v) for v in fixation_ids) if fixation_ids else (),
            source_video_sha256=self._source_video_sha256(resolved_source),
        )
        if not preflight.can_run:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Composite mapping preflight failed: "
                + ("; ".join(preflight.blocking_errors) or "no enabled AOI bindings"),
            )
        image_size: Any | None = None
        source_dto: Any | None = None
        try:
            source_dto = self.analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
            w = int(getattr(source_dto, "width_px", 0) or 0)
            h = int(getattr(source_dto, "height_px", 0) or 0)
            if w > 0 and h > 0:
                image_size = (w, h)
        except Exception:
            image_size = None
        frame_fetcher = self._make_composite_frame_fetcher(
            project_id, recording_id, analysis_source_id
        )
        try:
            return self.composite_aoi_service.run(
                plan,
                cancellation=cancellation,
                progress=progress_callback,
                frame_fetcher=frame_fetcher,
                image_size=image_size,
                detection_cache=self._semantic_detection_cache_for(
                    project_id, recording_id, analysis_source_id, source_dto
                ),
            )
        finally:
            frame_fetcher.close()

    def save_semantic_aoi(
        self,
        project_id: str,
        *,
        name: str,
        target_classes: Sequence[str],
        color_hex: str = "#3B82F6",
        aoi_id: str | None = None,
        description: str = "",
        parent_aoi_id: str | None = None,
        enabled: bool = True,
        model_asset_id: str = "bdd100k_yolo26s_det",
        minimum_confidence: float = 0.25,
        top_k: int = 3,
        iou_threshold: float = 0.45,
        prompt_text: str | None = None,
        custom_model_ref: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        scope_mode: str = "all_recordings",
        recording_ids: Sequence[str] | None = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
    ):
        """Save or update a semantic AOI definition in the AOI Library."""
        from headgaze_v01.application.aoi.models import AoiScopeMode
        scope = AoiScopeMode(scope_mode) if isinstance(scope_mode, str) else scope_mode
        # The library service stores the canonical key plus the raw class
        # list; runtime-only tuning fields (top_k / iou_threshold /
        # prompt_text / custom_model_ref / metadata / minimum_confidence)
        # have no persisted counterpart in the binding schema.
        target_classes_tuple = tuple(target_classes)
        canonical_semantic_key = (
            target_classes_tuple[0] if target_classes_tuple else name.strip().lower()
        )
        return self.aoi_library_service.save_semantic_aoi(
            project_id=project_id,
            name=name,
            canonical_semantic_key=canonical_semantic_key,
            raw_class_names=target_classes_tuple,
            color_hex=color_hex,
            aoi_id=aoi_id,
            description=description,
            parent_aoi_id=parent_aoi_id,
            enabled=enabled,
            model_asset_id=model_asset_id,
            scope_mode=scope,
            recording_ids=recording_ids,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
        )

    def list_pretrained_yolo_models(self) -> list[dict[str, Any]]:
        """List registered pretrained YOLO models and their local availability."""
        from headgaze_v01.application.aoi.composite.model_registry import PretrainedYoloModelRegistry
        registry = getattr(self.composite_aoi_service, "model_registry", None) or PretrainedYoloModelRegistry()
        models = registry.list_models()
        results = []
        for m in models:
            resolved = registry.resolve(m.model_asset_id)
            results.append({
                "model_asset_id": m.model_asset_id,
                "display_name": m.display_name,
                "architecture": m.architecture,
                "dataset": m.dataset,
                "task": m.task,
                "classes": m.classes,
                "is_available": resolved.is_available,
                "local_path": str(resolved.local_path) if resolved.local_path else None,
                "description": m.description,
            })
        return results

    # ------------------------------------------------------------------
    # Recording resource snapshot / mapping readiness
    # ------------------------------------------------------------------

    def get_mapping_readiness(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        required_reference_paths: tuple[str, ...] | list[str] | None = None,
    ):
        """Return the light mapping-readiness verdict (file existence only)."""

        return self.recording_resource_service.get_mapping_readiness(
            project_id,
            recording_id,
            aoi_ids=tuple(aoi_ids) if aoi_ids else (),
            required_reference_paths=(
                tuple(required_reference_paths) if required_reference_paths else ()
            ),
        )
