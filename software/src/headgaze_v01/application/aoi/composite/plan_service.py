"""Preparation and preflight validation of composite AOI execution plans."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from headgaze_v01.application.aoi.composite.contracts import (
    AoiExecutionPlan,
    AoiStrategyKind,
    CompositeMappingConfig,
    CompositePreflight,
    ResolvedAoiBinding,
    strategy_priority,
)
from headgaze_v01.application.aoi.library_service import AoiLibraryService
from headgaze_v01.application.aoi.models import AoiModelReadiness
from headgaze_v01.application.aoi.photo_yolo.contracts import PhotoModelRef
from headgaze_v01.application.aoi.photo_yolo.service import PhotoYoloService
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.application.aoi.reference_resolution import (
    frame_defined_source_ids,
    resolve_execution_binding,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore


class AoiExecutionPlanner:
    """Plans and preflights composite AOI mapping execution."""

    def __init__(
        self,
        store: FilesystemStore,
        library_service: AoiLibraryService,
        photo_service: Optional[PhotoYoloService] = None,
    ) -> None:
        self._store = store
        self._library_service = library_service
        self._photo_service = photo_service

    def _photo_status(self, project_id: str, aois: list[Any]) -> tuple[Optional[PhotoModelRef], dict[str, str]]:
        """Frozen photo ref (READY AOIs only) and each photo AOI's state, from the same AOI list as the plan."""
        if self._photo_service is None:
            return None, {}
        ref = self._photo_service.resolve_ref(project_id, aois)
        states = {
            row.aoi_id: row.state
            for row in self._photo_service.status(project_id, aois).aois
        }
        return ref, states

    def _resolve_synced_source_video_sha256(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
    ) -> Optional[str]:
        if not source_id.startswith("sync:"):
            return None
        revision = source_id.split(":", 1)[1].strip()
        if not revision or "/" in revision or "\\" in revision or revision.startswith("."):
            return None
        manifest_path = (
            self._store.project_path(project_id)
            / "recordings"
            / recording_id
            / "derived"
            / "analysis_sources"
            / revision
            / "manifest.json"
        )
        if not manifest_path.is_file():
            return None
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(manifest, dict):
            return None
        video_meta = manifest.get("video")
        sha256 = (
            manifest.get("source_video_sha256")
            or (video_meta.get("sha256") if isinstance(video_meta, dict) else None)
        )
        value = str(sha256 or "").strip()
        return value or None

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
        model_registry: Optional[Any] = None,
        video_identity_key: Optional[str] = None,
        check_model_files: bool = False,
        source_video_sha256: Optional[str] = None,
    ) -> tuple[AoiExecutionPlan, CompositePreflight]:
        """Produce a frozen execution plan and preflight validation report."""
        mapping_config = config or CompositeMappingConfig()
        source_id = str(analysis_source_id or "original_scene")
        effective_video_sha256 = source_video_sha256 or self._resolve_synced_source_video_sha256(
            project_id, recording_id, source_id
        )

        # 1. Read library and calculate hash
        lib_file = (
            self._store.project_path(project_id)
            / "derived"
            / "aoi_library"
            / "library.json"
        )
        if lib_file.is_file():
            library_hash = hashlib.sha256(lib_file.read_bytes()).hexdigest()
        else:
            library_hash = "MISSING"

        aois = self._library_service.list_aois(project_id)
        enabled_bindings: list[ResolvedAoiBinding] = []
        excluded_bindings: list[dict[str, Any]] = []
        excluded_reasons: dict[str, str] = {}
        blocking_errors: list[str] = []
        warnings: list[str] = []
        photo_cache: dict[str, Any] = {}

        def photo_state() -> tuple[Optional[PhotoModelRef], dict[str, str]]:
            # Only asked when an AOI has a CUSTOM_YOLO_SEG binding; without one the photo service is never touched.
            if "ref" not in photo_cache:
                photo_cache["ref"], photo_cache["states"] = self._photo_status(project_id, aois)
            return photo_cache["ref"], photo_cache["states"]

        # 2. Scope resolution and enablement checks
        for aoi in aois:
            if not aoi.enabled:
                excluded_reasons[aoi.aoi_id] = "AOI_DISABLED"
                excluded_bindings.append({
                    "aoi_id": aoi.aoi_id,
                    "name": aoi.name,
                    "reason": "AOI_DISABLED",
                })
                continue

            binding = resolve_execution_binding(
                aoi, recording_id, source_id, cross_source=True,
                source_video_sha256=effective_video_sha256,
            )
            if binding is None:
                defined_source_ids = frame_defined_source_ids(
                    aoi, recording_id, source_id, source_video_sha256=effective_video_sha256
                )
                if defined_source_ids:
                    # Frame AOIs are pinned to the source they were drawn on.
                    reason = "FRAME_AOI_NOT_DEFINED_FOR_SOURCE"
                    excluded_reasons[aoi.aoi_id] = reason
                    excluded_bindings.append({
                        "aoi_id": aoi.aoi_id,
                        "name": aoi.name,
                        "reason": reason,
                        "defined_source_ids": list(defined_source_ids),
                    })
                    continue
                excluded_reasons[aoi.aoi_id] = "NO_MATCHING_SCOPE"
                excluded_bindings.append({
                    "aoi_id": aoi.aoi_id,
                    "name": aoi.name,
                    "reason": "NO_MATCHING_SCOPE",
                })
                continue

            if binding.strategy_kind == AoiStrategyKind.CUSTOM_YOLO_SEG:
                # Photo readiness comes only from the trained model's PhotoModelRef.
                photo_ref, photo_states = photo_state()
                if photo_ref is None or aoi.aoi_id not in photo_ref.class_ids:
                    state = photo_states.get(aoi.aoi_id, "UNTRAINED")
                    reason = f"BINDING_NOT_READY: {state}"
                    excluded_reasons[aoi.aoi_id] = reason
                    excluded_bindings.append({
                        "aoi_id": aoi.aoi_id,
                        "name": aoi.name,
                        "reason": reason,
                        "status": state,
                        "strategy_kind": AoiStrategyKind.CUSTOM_YOLO_SEG.value,
                    })
                    warnings.append(
                        CoreText(
                            QT_TRANSLATE_NOOP("HeadGazeCore", "Photo AOI '{name}' was left out: {state}"),
                            name=aoi.name,
                            state=state,
                        )
                    )
                    continue
                binding = binding.model_copy(
                    update={"status": "READY", "is_executable": True, "resolved_reference": None}
                )

            if not binding.is_executable:
                reason = f"BINDING_NOT_READY: {binding.status}"
                excluded_reasons[aoi.aoi_id] = reason
                excluded_bindings.append({
                    "aoi_id": aoi.aoi_id,
                    "name": aoi.name,
                    "reason": reason,
                    "status": binding.status,
                })
                continue

            enabled_bindings.append(binding)

        if not enabled_bindings:
            blocking_errors.append("No active, enabled AOIs configured for this recording and analysis source.")

        # 3. Check for Semantic Model Conflicts
        semantic_bindings = [
            b for b in enabled_bindings if b.strategy_kind == AoiStrategyKind.PRETRAINED_YOLO and b.semantic_binding
        ]
        semantic_models = {
            (b.semantic_binding.model_asset_id, b.semantic_binding.model_revision)  # type: ignore[union-attr]
            for b in semantic_bindings
        }
        if len(semantic_models) > 1:
            conflict_details = ", ".join(f"{asset}:{rev}" for asset, rev in sorted(semantic_models))
            blocking_errors.append(
                f"SEMANTIC_MODEL_CONFLICT: Enabled semantic AOIs specify conflicting models ({conflict_details}). "
                "All semantic AOIs in the same execution run must target the same model asset and revision."
            )

        # 4. Strategy groupings
        required_strategies = tuple(
            sorted(
                set(b.strategy_kind for b in enabled_bindings),
                key=strategy_priority,
            )
        )

        model_asset_ids = tuple(sorted({asset for asset, _ in semantic_models}))

        # 5. Strategy-specific preflight checks
        # Reference strategy checks
        if AoiStrategyKind.REFERENCE_V3 in required_strategies:
            for b in enabled_bindings:
                if b.strategy_kind == AoiStrategyKind.REFERENCE_V3:
                    if not b.resolved_reference:
                        blocking_errors.append(f"AOI '{b.aoi_name}' has no resolvable reference image.")
                    elif getattr(b.resolved_reference, "photo_backend", None) is not None:
                        # Legacy photo reference
                        pass

        # Pretrained YOLO registry check (if registry provided and check_model_files enabled)
        if AoiStrategyKind.PRETRAINED_YOLO in required_strategies and model_registry is not None and check_model_files:
            for asset_id in model_asset_ids:
                try:
                    model_registry.resolve(asset_id)
                except Exception as exc:
                    blocking_errors.append(f"Pretrained model '{asset_id}' cannot be resolved: {exc}")

        # Notice: When only PRETRAINED_YOLO is requested, reference and SAM checks are explicitly skipped!

        can_run = len(blocking_errors) == 0 and len(enabled_bindings) > 0

        preflight = CompositePreflight(
            can_run=can_run,
            blocking_errors=tuple(blocking_errors),
            warnings=tuple(warnings),
            enabled_bindings=tuple(enabled_bindings),
            excluded_bindings=tuple(excluded_bindings),
            required_strategies=required_strategies,
            model_asset_ids=model_asset_ids,
        )

        photo_aoi_ids = {b.aoi_id for b in enabled_bindings if b.strategy_kind == AoiStrategyKind.CUSTOM_YOLO_SEG}
        photo_model: Optional[PhotoModelRef] = None
        photo_ref = photo_cache.get("ref")
        if photo_ref is not None and photo_aoi_ids:
            photo_model = photo_ref.model_copy(
                update={"class_ids": {k: v for k, v in photo_ref.class_ids.items() if k in photo_aoi_ids}}
            )

        plan = AoiExecutionPlan(
            plan_id=f"plan_{uuid.uuid4().hex[:12]}",
            photo_model=photo_model,
            created_at_utc=datetime.now(timezone.utc).isoformat(),
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=source_id,
            event_run_id=event_run_id,
            library_hash=library_hash,
            config=mapping_config,
            bindings=tuple(enabled_bindings),
            excluded_reasons=excluded_reasons,
            strategies=required_strategies,
            target_fixation_ids=tuple(target_fixation_ids),
        )

        return plan, preflight
