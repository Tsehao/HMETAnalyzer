"""Mapping readiness, weighted/composite mapping preparation and composite run."""

from __future__ import annotations

from pathlib import Path
from typing import (
    Callable,
    Mapping,
    Optional,
    Sequence,
)

from hmet_analyzer.infrastructure.v01.aoi_adapter_parts._shared import logger

from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.text import CoreText
from hmet_analyzer.application.dto.aoi import (
    AoiCompositeFixationView,
    AoiCompositePreflightView,
    AoiCompositeRunView,
    AoiMappingReadinessView,
    AoiWeightedMappingV3PreflightView,
)
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import to_v01_cancellation_token
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.application.core_text import translate_core
from PySide6.QtCore import QCoreApplication

# Same English text as the planner's photo warning (headgaze_v01 plan_service.py).
_CORE_PHOTO_LEFT_OUT = "Photo AOI '{name}' was left out: {state}"


class MappingReadinessMixin:
    """Mapping readiness, weighted/composite mapping preparation and composite run."""

    def get_mapping_readiness(
        self,
        *,
        project_id: str,
        recording_id: str,
        aoi_ids: Optional[Sequence[str]] = None,
        required_reference_paths: Optional[Sequence[str]] = None,
    ) -> AoiMappingReadinessView:
        """Return the light mapping-readiness verdict for the page gate.

        On any backend error a not-ready view carries the error in
        ``missing[0]["detail"]`` — the page must never crash on readiness.
        """

        requested_aoi_ids = tuple(
            dict.fromkeys(
                str(value).strip()
                for value in (aoi_ids or ())
                if str(value).strip()
            )
        )
        try:
            caller_reference_paths = tuple(
                str(path)
                for path in (required_reference_paths or ())
                if str(path).strip()
            )
            resolved_reference_paths = self._resolve_required_reference_paths(
                project_id, recording_id, requested_aoi_ids
            )
            result = self._engine.get_mapping_readiness(
                project_id,
                recording_id,
                aoi_ids=requested_aoi_ids,
                required_reference_paths=(
                    *caller_reference_paths,
                    *resolved_reference_paths,
                ),
            )
            bundle = dict(result.default_bundle or {})
            origin = str(bundle.get("event_origin") or "none") or "none"
            return AoiMappingReadinessView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                ready=bool(result.ready),
                analysis_source_id=str(
                    bundle.get("analysis_source_id") or "original_scene"
                ),
                event_label=str(bundle.get("event_label") or ""),
                event_origin=origin,
                event_run_id=(
                    str(bundle["event_run_id"])
                    if bundle.get("event_run_id")
                    else None
                ),
                missing=tuple(
                    {**dict(item), "detail": translate_core(dict(item).get("detail"))}
                    for item in result.missing
                ),
                revision=int(result.revision or 0),
            )
        except Exception as error:  # noqa: BLE001 - readiness never raises
            return AoiMappingReadinessView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                ready=False,
                missing=(
                    {
                        "role": "readiness_error",
                        "resource_id": "",
                        "detail": str(error),
                    },
                ),
            )

    def prepare_weighted_fixation_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: Optional[str] = None,
        config: Optional[object] = None,
        event_run_id: Optional[str] = None,
        aoi_ids: Optional[Sequence[str]] = None,
        fixation_ids: Optional[Sequence[str | int]] = None,
        frame_range: Optional[tuple[int, int]] = None,
    ) -> AoiWeightedMappingV3PreflightView:
        """Return V3 input facts without creating a run artifact."""
        try:
            effective_event_run_id = event_run_id
            if (
                self._is_original_scene_scope(analysis_source_id, analysis_source_kind)
                and not self._is_concrete_event_run_id(event_run_id)
            ):
                effective_event_run_id = self._resolve_default_mapping_event_run(
                    project_id,
                    recording_id,
                    event_run_id,
                    progress=None,
                    cancellation=None,
                )
            prepared = self._engine.prepare_weighted_fixation_mapping_v3(
                project_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind,
                config=config,
                event_run_id=effective_event_run_id,
                aoi_ids=aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
            )
            snapshot = prepared.to_dict()
            return AoiWeightedMappingV3PreflightView(
                ready=True,
                project_id=prepared.project_id,
                recording_id=prepared.recording_id,
                analysis_source_id=prepared.analysis_source_id,
                analysis_source_kind=prepared.analysis_source_kind,
                source_video_sha256=prepared.source_video_sha256,
                event_run_id=prepared.event_run_id,
                transfer_run_id=prepared.transfer_run_id,
                alignment_id=prepared.alignment_id,
                event_projection_id=prepared.event_projection_id,
                aoi_ids=prepared.aoi_ids,
                reference_count=prepared.reference_count,
                reference_scope_sha256=prepared.reference_scope_sha256,
                fixation_count=prepared.fixation_count,
                device_resolved=prepared.device_resolved,
                prepared_scope=snapshot,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_MAPPING_V3_PREFLIGHT_FAILED") from err

    def prepare_composite_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: Optional[str] = None,
        config: Optional[object] = None,
        event_run_id: Optional[str] = None,
        aoi_ids: Optional[Sequence[str]] = None,
        fixation_ids: Optional[Sequence[str | int]] = None,
        frame_range: Optional[tuple[int, int]] = None,
    ) -> AoiCompositePreflightView:
        try:
            effective_event_run_id = event_run_id
            if (
                self._is_original_scene_scope(analysis_source_id, analysis_source_kind)
                and not self._is_concrete_event_run_id(event_run_id)
            ):
                effective_event_run_id = self._resolve_default_mapping_event_run(
                    project_id,
                    recording_id,
                    event_run_id,
                    progress=None,
                    cancellation=None,
                )

            backend_config = config
            if hasattr(config, "to_backend_config"):
                backend_config = config.to_backend_config()

            preflight = self._engine.prepare_composite_aoi_mapping(
                project_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind,
                config=backend_config,
                event_run_id=effective_event_run_id,
                aoi_ids=aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
            )

            strategy_counts: dict[str, int] = {}
            for b in preflight.enabled_bindings:
                sk = b.strategy_kind.value if hasattr(b.strategy_kind, "value") else str(b.strategy_kind)
                strategy_counts[sk] = strategy_counts.get(sk, 0) + 1

            summary_parts = []
            if strategy_counts.get("REFERENCE_V3", 0) > 0:
                summary_parts.append(QCoreApplication.translate("MappingReadinessMixin", "Reference {value}").format(value=strategy_counts['REFERENCE_V3']))
            if strategy_counts.get("CUSTOM_YOLO_SEG", 0) > 0:
                summary_parts.append(QCoreApplication.translate("MappingReadinessMixin", "Photo YOLO {value}").format(value=strategy_counts['CUSTOM_YOLO_SEG']))
            if strategy_counts.get("PRETRAINED_YOLO", 0) > 0:
                summary_parts.append(QCoreApplication.translate("MappingReadinessMixin", "Semantic {value}").format(value=strategy_counts['PRETRAINED_YOLO']))
            summary = " · ".join(summary_parts) if summary_parts else QCoreApplication.translate("MappingReadinessMixin", "No enabled AOI")

            # Core's photo warnings are plain str after validation, so they are not translated.
            # Rebuild them here from the excluded rows (translatable), and drop Core's copies.
            photo_rows = [
                row for row in preflight.excluded_bindings
                if row.get("strategy_kind") == "CUSTOM_YOLO_SEG"
            ]
            core_photo_texts = {
                str(CoreText(_CORE_PHOTO_LEFT_OUT, name=row.get("name", ""), state=row.get("status", "")))
                for row in photo_rows
            }
            warnings = [str(w) for w in preflight.warnings if str(w) not in core_photo_texts]
            warnings.extend(
                QCoreApplication.translate(
                    "MappingReadinessMixin", "Photo AOI '{name}' is skipped: its photo model is not ready."
                ).format(name=row.get("name", ""))
                for row in photo_rows
            )

            return AoiCompositePreflightView(
                ready=preflight.can_run,
                project_id=project_id,
                recording_id=recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind or "original_scene",
                event_run_id=effective_event_run_id,
                enabled_aoi_ids=tuple(b.aoi_id for b in preflight.enabled_bindings),
                required_strategies=tuple(
                    s.value if hasattr(s, "value") else str(s)
                    for s in preflight.required_strategies
                ),
                model_asset_ids=tuple(preflight.model_asset_ids),
                blocking_errors=tuple(preflight.blocking_errors),
                warnings=tuple(warnings),
                strategy_summary=summary,
                prepared_scope=preflight.model_dump(),
                message="; ".join(preflight.blocking_errors) if preflight.blocking_errors else "",
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "COMPOSITE_PREFLIGHT_FAILED") from err

    def count_mapping_fixations(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> int:
        try:
            return int(
                self._engine.count_composite_mapping_fixations(
                    project_id,
                    recording_id,
                    analysis_source_id=analysis_source_id,
                )
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def run_composite_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: Optional[str] = None,
        config: Optional[object] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
        event_run_id: Optional[str] = None,
        aoi_ids: Optional[Sequence[str]] = None,
        fixation_ids: Optional[Sequence[str | int]] = None,
        frame_range: Optional[tuple[int, int]] = None,
        prepared_scope: Optional[AoiCompositePreflightView] = None,
    ) -> AoiCompositeRunView:
        try:
            def _progress(completed: int, total: int, stage: str) -> None:
                if progress is not None:
                    progress(int(completed), int(total), str(translate_core(stage)))

            cancellation_token = to_v01_cancellation_token(cancellation)
            effective_event_run_id = event_run_id
            if (
                prepared_scope is None
                and self._is_original_scene_scope(analysis_source_id, analysis_source_kind)
                and not self._is_concrete_event_run_id(event_run_id)
            ):
                effective_event_run_id = self._resolve_default_mapping_event_run(
                    project_id,
                    recording_id,
                    event_run_id,
                    progress=_progress,
                    cancellation=cancellation_token,
                )

            backend_config = config
            if hasattr(config, "to_backend_config"):
                backend_config = config.to_backend_config()

            result = self._engine.run_composite_aoi_mapping(
                project_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind,
                config=backend_config,
                progress_callback=_progress,
                cancellation=cancellation_token,
                event_run_id=effective_event_run_id,
                aoi_ids=aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
                prepared_scope=(
                    prepared_scope.to_backend_scope()
                    if isinstance(prepared_scope, AoiCompositePreflightView)
                    else prepared_scope
                ),
            )

            # Read decisions and bundle info if available
            fixation_views: list[AoiCompositeFixationView] = []
            bundle_dir: Optional[Path] = None
            try:
                b_dir = self._engine.find_composite_run_bundle_dir(
                    project_id, recording_id, analysis_source_id, result.run_id
                )
                if b_dir is not None:
                    bundle_dir = b_dir
                    bundle = self._engine.read_composite_bundle(b_dir)
                    decisions = (
                        bundle.get("decisions", ())
                        if isinstance(bundle, Mapping)
                        else (bundle[7] if isinstance(bundle, (tuple, list)) and len(bundle) > 7 else ())
                    )
                    for d in decisions:
                        is_map = isinstance(d, Mapping)
                        raw_win = d.get("winning_strategy") if is_map else getattr(d, "winning_strategy", None)
                        winning_str = None
                        if raw_win is not None:
                            winning_str = raw_win.value if hasattr(raw_win, "value") else str(raw_win)
                        primary_aoi = (
                            (d.get("primary_aoi_id") if is_map else getattr(d, "primary_aoi_id", None))
                            or None
                        )
                        secondary_aoi = (
                            (d.get("secondary_aoi_id") if is_map else getattr(d, "secondary_aoi_id", None))
                            or None
                        )
                        fixation_views.append(
                            AoiCompositeFixationView(
                                fixation_id=str(
                                    (d.get("fixation_id") if is_map else getattr(d, "fixation_id", "")) or ""
                                ),
                                primary_aoi_id=str(primary_aoi) if primary_aoi else None,
                                secondary_aoi_id=str(secondary_aoi) if secondary_aoi else None,
                                winning_strategy=winning_str,
                                assignment_status=str(
                                    (d.get("assignment_status") if is_map else getattr(d, "assignment_status", ""))
                                    or "UNMAPPED"
                                ),
                                unmapped_reason=(
                                    (d.get("unmapped_reason") if is_map else getattr(d, "unmapped_reason", None))
                                    or None
                                ),
                                primary_score=float(
                                    (d.get("primary_score") if is_map else getattr(d, "primary_score", 0.0))
                                    or 0.0
                                ),
                                primary_margin=float(
                                    (d.get("primary_margin") if is_map else getattr(d, "primary_margin", 0.0))
                                    or 0.0
                                ),
                                display_label=str(primary_aoi) if primary_aoi else "none",
                            )
                        )
            except Exception as read_err:
                logger.warning("Could not read composite decisions bundle: %s", read_err)

            counts = result.summary_counts or {}
            total_f = counts.get("total_fixations", len(fixation_views))
            matched_f = counts.get("matched_count", sum(1 for f in fixation_views if f.assignment_status == "MATCHED"))
            ambig_f = counts.get("ambiguous_count", sum(1 for f in fixation_views if f.assignment_status == "AMBIGUOUS"))
            not_matched_f = total_f - matched_f - ambig_f

            return AoiCompositeRunView(
                run_id=result.run_id,
                project_id=project_id,
                recording_id=recording_id,
                status=result.status,
                output_dir=str(bundle_dir) if bundle_dir else "",
                event_run_id=effective_event_run_id,
                total_fixations=total_f,
                fixation_count=total_f,
                matched_count=matched_f,
                ambiguous_count=ambig_f,
                not_matched_count=not_matched_f,
                aoi_ids=tuple(aoi_ids) if aoi_ids else (),
                required_strategies=tuple(
                    str(s.value if hasattr(s, "value") else s) for s in getattr(result, "strategies", ())
                ) if hasattr(result, "strategies") else (),
                child_run_ids=result.child_run_ids,
                summary_counts=counts,
                artifact_index_path=str(bundle_dir / "artifact_index.json") if bundle_dir and (bundle_dir / "artifact_index.json").exists() else None,
                fixation_results_path=str(bundle_dir / "fixation_results.parquet") if bundle_dir and (bundle_dir / "fixation_results.parquet").exists() else None,
                sample_candidates_path=str(bundle_dir / "sample_candidates.parquet") if bundle_dir and (bundle_dir / "sample_candidates.parquet").exists() else None,
                error_code=None,
                message="",
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind or "original_scene",
                fixations=tuple(fixation_views),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_COMPOSITE_MAPPING_FAILED") from err
