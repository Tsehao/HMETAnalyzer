"""AOI localization over recordings and native event-run / mapping reference resolution."""

from __future__ import annotations

from pathlib import Path
from typing import (
    Callable,
    Optional,
    Sequence,
)

from hmet_analyzer.infrastructure.v01.aoi_adapter_parts._shared import logger

from headgaze_v01.api.contracts import (
    ListEventRunsRequest,
    StartDetectionRequest,
)
from headgaze_v01.api.errors import (
    ErrorCode,
    HeadGazeError,
)
from headgaze_v01.api.aoi import (
    NATIVE_EVENTS_RESOURCE_ID,
    VENDOR_EVENT_CONVERTER_VERSION,
    AoiLocalizationConfig,
    AoiLocalizationResult,
    AoiReferenceRole,
)
from hmet_analyzer.application.dto.aoi import (
    AoiLocalizationBatchView,
    AoiLocalizationCandidateView,
    AoiLocalizationResultView,
)
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class LocalizationMixin:
    """AOI localization over recordings and native event-run / mapping reference resolution."""

    def _localization_result_view(self, result: AoiLocalizationResult) -> AoiLocalizationResultView:
        candidate = result.candidate
        candidate_view = (
            AoiLocalizationCandidateView(
                frame_idx=candidate.frame_idx,
                bbox=candidate.bbox,
                appearance_score=candidate.appearance_score,
                shape_score=candidate.shape_score,
                final_score=candidate.final_score,
                mask_rle=candidate.mask_rle,
                mask_area=candidate.mask_area,
            )
            if candidate is not None
            else None
        )
        return AoiLocalizationResultView(
            recording_id=result.recording_id,
            aoi_id=result.aoi_id,
            status=result.status,
            message=result.message,
            source_recording_id=result.source_recording_id,
            source_frame_idx=result.source_frame_idx,
            analysis_source_id=getattr(result, "analysis_source_id", "original_scene"),
            analysis_source_kind=getattr(result, "analysis_source_kind", "original_scene"),
            source_video_sha256=getattr(result, "source_video_sha256", None),
            transfer_run_id=getattr(result, "transfer_run_id", None),
            alignment_id=getattr(result, "alignment_id", None),
            event_projection_id=getattr(result, "event_projection_id", None),
            candidate=candidate_view,
            anchor=(self._anchor_view(result.anchor) if result.anchor is not None else None),
            error_code=result.error_code,
        )

    def localize_aoi_recordings(
        self,
        project_id: str,
        aoi_id: str,
        recording_ids: Sequence[str],
        config: Optional[object] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation=None,
        analysis_source_id: str = "original_scene",
    ) -> AoiLocalizationBatchView:
        """Localize one AOI independently in each requested recording."""
        try:
            settings = AoiLocalizationConfig.from_value(config)
            source_id = str(analysis_source_id or "original_scene")
            aoi = self._engine.get_aoi(project_id, aoi_id)
            variant, reference, source_recording_id, source_frame_idx = self._canonical_reference(
                aoi, source_id
            )
            target_ids = tuple(dict.fromkeys(str(item) for item in recording_ids if str(item)))
            if source_id != "original_scene" and not target_ids:
                raise HeadGazeError(
                    ErrorCode.AOI_LOCALIZATION_FAILED,
                    QCoreApplication.translate("LocalizationMixin", "At least one target recording is required for external-source localization."),
                    recoverable=False,
                )

            # A canonical reference is itself source-scoped.  Resolve its
            # source recording first so a reference captured from a different
            # Sync run cannot seed this run by matching only on reference_id.
            canonical_source = None
            if source_id != "original_scene":
                if not source_recording_id:
                    raise HeadGazeError(
                        ErrorCode.AOI_LOCALIZATION_FAILED,
                        QCoreApplication.translate("LocalizationMixin", "External AOI reference '{reference_id}' has no source recording.").format(reference_id=reference.reference_id),
                        recoverable=False,
                    )
                canonical_source = self._resolve_analysis_source(
                    project_id, source_recording_id, source_id
                )
                canonical_provenance = self._source_provenance(canonical_source)
                for field in (
                    "analysis_source_id",
                    "analysis_source_kind",
                    "source_video_sha256",
                    "transfer_run_id",
                    "alignment_id",
                    "event_projection_id",
                ):
                    expected = canonical_provenance[field]
                    actual = getattr(reference, field, None)
                    if not expected or str(actual or "") != str(expected):
                        raise HeadGazeError(
                            ErrorCode.AOI_LOCALIZATION_FAILED,
                            QCoreApplication.translate("LocalizationMixin", "External AOI reference '{reference_id}' is not pinned to the selected source ({field}).").format(reference_id=reference.reference_id, field=field),
                            recoverable=False,
                        )
            if not reference.mask_rle:
                raise HeadGazeError(
                    ErrorCode.AOI_LOCALIZATION_FAILED,
                    QCoreApplication.translate("LocalizationMixin", "Canonical reference for AOI '{aoi_id}' has no mask; save a real SAM mask first.").format(aoi_id=aoi_id),
                    recoverable=False,
                )
            reference_image, reference_mask = self._engine.load_aoi_localization_reference(
                self._engine.project_path(project_id),
                reference,
            )
            results: list[AoiLocalizationResult] = []
            total = len(target_ids)
            for index, recording_id in enumerate(target_ids, start=1):
                if cancellation is not None and cancellation.is_cancel_requested():
                    results.append(
                        AoiLocalizationResult(
                            recording_id=recording_id,
                            aoi_id=aoi_id,
                            status="CANCELLED",
                            message=QCoreApplication.translate("LocalizationMixin", "AOI localization was cancelled."),
                            source_recording_id=source_recording_id,
                            source_frame_idx=source_frame_idx,
                            analysis_source_id=source_id,
                            analysis_source_kind=(
                                "synced_external" if source_id != "original_scene" else "original_scene"
                            ),
                            error_code=ErrorCode.JOB_CANCELLED.value,
                        )
                    )
                    break
                if progress is not None:
                    progress(index - 1, total, QCoreApplication.translate("LocalizationMixin", "Matching AOI {aoi_id} in recording {recording_id}…").format(aoi_id=aoi_id, recording_id=recording_id))
                try:
                    target_source = self._resolve_analysis_source(
                        project_id, recording_id, source_id
                    )
                    if target_source is None:
                        video_path = self._engine.locate_aoi_scene_video(
                            project_id, recording_id
                        )
                        frame_count = self._engine.get_aoi_frame_count(
                            project_id, recording_id
                        )
                        target_provenance = self._source_provenance(None)
                    else:
                        video_path_value = str(getattr(target_source, "video_path", "") or "")
                        if not video_path_value:
                            raise HeadGazeError(
                                ErrorCode.AOI_LOCALIZATION_FAILED,
                                QCoreApplication.translate("LocalizationMixin", "External source '{source_id}' has no video descriptor for recording '{recording_id}'.").format(source_id=source_id, recording_id=recording_id),
                                recoverable=False,
                            )
                        video_path = Path(video_path_value)
                        frame_count = int(getattr(target_source, "total_frames", 0) or 0)
                        if frame_count <= 0:
                            raise HeadGazeError(
                                ErrorCode.AOI_LOCALIZATION_FAILED,
                                QCoreApplication.translate("LocalizationMixin", "External source '{source_id}' has no valid frame count for recording '{recording_id}'.").format(source_id=source_id, recording_id=recording_id),
                                recoverable=False,
                            )
                        target_provenance = self._source_provenance(target_source)
                    existing_anchor = self._engine.get_aoi_anchor(
                        project_id, recording_id, aoi_id, source_id
                    )
                    result = self._engine.localize_aoi_recording(
                        project_id=project_id,
                        aoi_id=aoi_id,
                        target_recording_id=recording_id,
                        target_video_path=video_path,
                        target_frame_count=frame_count,
                        reference_image_rgb=reference_image,
                        reference_mask=reference_mask,
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        reference_id=reference.reference_id,
                        variant_id=variant.variant_id,
                        reference_role=AoiReferenceRole.CANONICAL.value,
                        existing_anchor=existing_anchor,
                        config=settings,
                        progress=None,
                        cancellation=cancellation,
                        **target_provenance,
                    )
                except HeadGazeError as error:
                    result = AoiLocalizationResult(
                        recording_id=recording_id,
                        aoi_id=aoi_id,
                        status=(
                            "UNAVAILABLE"
                            if error.code is ErrorCode.AOI_LOCALIZATION_UNAVAILABLE
                            else "FAILED"
                        ),
                        message=error.message,
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        analysis_source_id=source_id,
                        analysis_source_kind=(
                            "synced_external" if source_id != "original_scene" else "original_scene"
                        ),
                        error_code=error.code.value,
                    )
                except Exception as error:
                    result = AoiLocalizationResult(
                        recording_id=recording_id,
                        aoi_id=aoi_id,
                        status="FAILED",
                        message=str(error),
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        analysis_source_id=source_id,
                        analysis_source_kind=(
                            "synced_external" if source_id != "original_scene" else "original_scene"
                        ),
                        error_code=ErrorCode.AOI_LOCALIZATION_FAILED.value,
                    )
                results.append(result)
                if progress is not None:
                    progress(index, total, result.message)
            return AoiLocalizationBatchView(
                project_id=project_id,
                aoi_id=aoi_id,
                source_recording_id=source_recording_id,
                results=tuple(self._localization_result_view(item) for item in results),
                backend=self._engine.aoi_localization_backend_name(),
                analysis_source_id=source_id,
                analysis_source_kind=(
                    "synced_external" if source_id != "original_scene" else "original_scene"
                ),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_LOCALIZATION_FAILED") from err

    def _resolve_native_event_run(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: Optional[str],
        *,
        progress: Optional[Callable[[int, int, str], None]],
        cancellation,
    ) -> Optional[str]:
        """Resolve the native selector to a labeled V01 event artifact.

        NATIVE_EVENT_RUN_ID identifies the imported device event stream, not
        a persisted directory name. Mapping still needs the standard labeled
        gaze/membership artifacts, so materialize them with the vendor
        converter on first use. This path never invokes IVT/iDT or another
        gaze event algorithm.
        """

        if event_run_id != NATIVE_EVENT_RUN_ID:
            return event_run_id

        runs = self._engine.list_event_runs(
            ListEventRunsRequest(project_id=project_id, recording_id=recording_id)
        ).event_runs
        compatible_native_runs = []
        for run in runs:
            status = getattr(run, "status", "")
            status_text = str(getattr(status, "value", status)).casefold()
            algorithm_id = str(getattr(run, "algorithm_id", "")).casefold()
            version = str(getattr(run, "algorithm_version", "") or "")
            if (
                status_text in {"completed", "succeeded"}
                and algorithm_id == "vendor"
                and (not version or version == VENDOR_EVENT_CONVERTER_VERSION)
            ):
                compatible_native_runs.append(run)
        if compatible_native_runs:
            selected = max(
                compatible_native_runs,
                key=lambda item: str(getattr(item, "created_at_utc", "")),
            )
            return str(selected.event_run_id)

        if progress is not None:
            progress(0, 1, "MATERIALIZING_NATIVE_EVENTS")

        def native_progress(event) -> None:
            if progress is not None:
                total = int(event.total_units or 1)
                progress(
                    int(event.completed_units),
                    max(1, total),
                    "MATERIALIZING_NATIVE_EVENTS",
                )

        summary = self._engine.start_event_detection(
            StartDetectionRequest(
                project_id=project_id,
                recording_id=recording_id,
                algorithm_id="vendor",
                parameters={},
                source_mode="device_native",
                input_data_kind="canonical_raw",
            ),
            cancellation=cancellation,
            progress_callback=native_progress,
        )
        status = getattr(summary.status, "value", summary.status)
        if str(status).casefold() in {"cancelled", "canceled"}:
            raise HeadGazeError(
                ErrorCode.JOB_CANCELLED,
                QCoreApplication.translate("LocalizationMixin", "Native event materialization was cancelled."),
                recoverable=True,
            )
        resolved = getattr(summary, "event_run_id", None)
        if str(status).casefold() not in {"succeeded", "completed"} or not resolved:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                QCoreApplication.translate("LocalizationMixin", "The recording's native event stream could not be materialized."),
                recoverable=True,
                suggested_action=QCoreApplication.translate("LocalizationMixin", "Make sure the recording contains the device-native event type and Count, then try again."),
            )
        if progress is not None:
            progress(1, 1, "MATERIALIZING_NATIVE_EVENTS")
        return str(resolved)

    @staticmethod
    def _is_original_scene_scope(
        analysis_source_id: str, analysis_source_kind: Optional[str]
    ) -> bool:
        kind = str(analysis_source_kind or "").strip()
        if not kind:
            kind = (
                "original_scene"
                if str(analysis_source_id or "original_scene") == "original_scene"
                else "synced_external"
            )
        return kind == "original_scene"

    @staticmethod
    def _is_concrete_event_run_id(event_run_id: Optional[str]) -> bool:
        """A concrete run id is a user-selected or prepared-scope-pinned run.

        ``None``, blank and the non-persisted native selector are *not*
        concrete; they leave the event choice to the snapshot default.
        """

        value = str(event_run_id or "").strip()
        return bool(value) and value != NATIVE_EVENT_RUN_ID

    def _resolve_default_mapping_event_run(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: Optional[str],
        *,
        progress: Optional[Callable[[int, int, str], None]],
        cancellation,
    ) -> Optional[str]:
        """Resolve the snapshot's default event resource for this recording.

        A completed recomputed run wins (its id is passed through as-is);
        ``native_events`` materializes the vendor converter run through the
        existing native bridge.  A recording without a usable default keeps
        the caller's value so the engine surfaces its established
        source-pinned error style.
        """

        default_event_id = ""
        get_snapshot = getattr(self._engine, "get_recording_resource_snapshot", None)
        if get_snapshot is not None:
            try:
                snapshot = get_snapshot(project_id, recording_id)
                default_event_id = str(
                    (getattr(snapshot, "defaults", None) or {}).get(
                        "event_resource_id"
                    )
                    or ""
                )
            except Exception:
                logger.debug(
                    "Recording resource snapshot unavailable for %s/%s",
                    project_id,
                    recording_id,
                    exc_info=True,
                )
        if default_event_id == NATIVE_EVENTS_RESOURCE_ID:
            return self._resolve_native_event_run(
                project_id,
                recording_id,
                NATIVE_EVENT_RUN_ID,
                progress=progress,
                cancellation=cancellation,
            )
        if default_event_id:
            return default_event_id
        return event_run_id

    def _resolve_required_reference_paths(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
        *,
        analysis_source_id: str = "original_scene",
    ) -> tuple[str, ...]:
        """Resolve AOI library canonical reference files for readiness.

        Lightweight: library definitions plus declared file existence only.
        Reference assets that cannot be resolved stay out of the required
        list — the V3 preflight still enforces reference lineage.
        """

        requested = tuple(
            dict.fromkeys(
                str(value).strip() for value in aoi_ids if str(value).strip()
            )
        )
        if not requested:
            return ()
        try:
            project_path = Path(self._engine.project_path(project_id))
        except Exception:  # readiness is best-effort, never fatal
            return ()
        resolved: list[str] = []
        for aoi_id in requested:
            try:
                aoi = self._engine.get_aoi(project_id, aoi_id)
                _variant, reference, _source_recording_id, _frame_idx = (
                    self._canonical_reference(aoi, analysis_source_id)
                )
                resolved.append(
                    str(self._engine.resolve_aoi_localization_reference_path(project_path, reference))
                )
            except Exception:  # noqa: BLE001 - unresolvable references stay optional
                logger.debug(
                    "Reference file unresolvable for AOI %s on %s/%s",
                    aoi_id,
                    project_id,
                    recording_id,
                    exc_info=True,
                )
                continue
        return tuple(dict.fromkeys(resolved))
