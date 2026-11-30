"""Application controller for the AOI Mapping workspace."""

from __future__ import annotations

import uuid
from typing import Mapping, Optional, Sequence

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.common import ProgressView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.logging.logger import log_event


class AoiTrackingController(QObject):
    """Own mapping-page state and keep asynchronous results selection-safe."""

    preflight_loaded = Signal(object)
    capabilities_loaded = Signal(object)
    progress_changed = Signal(object)
    units_loaded = Signal(object)
    frame_loaded = Signal(object)
    batch_finished = Signal(object)
    tracking_started = Signal(str)
    tracking_cancelled = Signal(str)
    error_occurred = Signal(object)

    def __init__(self, port, task_runner, parent: QObject | None = None, cancellation_factory=None) -> None:
        super().__init__(parent)
        self._port = port
        self._task_runner = task_runner
        self._generation = 0
        self._current_recording_id: Optional[str] = None
        self._current_aoi_id: Optional[str] = None
        self._current_run_id: Optional[str] = None
        self._active_handle = None
        self._active_task_id: Optional[str] = None
        self._active_batch_id: Optional[str] = None
        self._last_preflight = None
        self._preflight_generation = 0
        self._cancellation_factory = cancellation_factory

    @property
    def current_run_id(self) -> Optional[str]:
        return self._current_run_id

    def update_port(self, port) -> None:
        """Switch mapping operations to a newly opened workspace backend."""
        self.cancel_tracking()
        self._port = port
        self._generation += 1
        self._preflight_generation += 1
        self._last_preflight = None
        self._current_recording_id = None
        self._current_aoi_id = None
        self._current_run_id = None
        self._active_handle = None
        self._active_task_id = None
        self._active_batch_id = None

    def select_result(self, recording_id: str, aoi_id: str, run_id: str) -> None:
        self._generation += 1
        self._current_recording_id = recording_id
        self._current_aoi_id = aoi_id
        self._current_run_id = run_id

    def load_capabilities(self) -> None:
        task_id = f"aoi_tracking_capabilities_{uuid.uuid4().hex[:8]}"
        self._task_runner.submit(
            self._port.list_tracker_capabilities,
            task_id=task_id,
            on_succeeded=lambda _task_id, result: self.capabilities_loaded.emit(result),
            on_failed=lambda _task_id, error: self.error_occurred.emit(error),
        )

    def load_preflight(
        self,
        project_id: str,
        recording_ids: Sequence[str],
        aoi_ids: Sequence[str],
        tracker_id: str,
        range_mode: str,
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        analysis_source_ids_by_recording: Mapping[str, str] | None = None,
    ) -> None:
        self._preflight_generation += 1
        preflight_generation = self._preflight_generation
        self._last_preflight = None
        task_id = f"aoi_tracking_preflight_{uuid.uuid4().hex[:8]}"
        port = self._port
        selected_recordings = tuple(str(value) for value in recording_ids if str(value))
        selected_aois = tuple(str(value) for value in aoi_ids if str(value))
        source_map_was_explicit = analysis_source_ids_by_recording is not None
        source_map = {
            recording_id: str(
                (analysis_source_ids_by_recording or {}).get(
                    recording_id, "original_scene"
                )
                or "original_scene"
            )
            for recording_id in selected_recordings
        }

        def work():
            args = (
                project_id,
                selected_recordings,
                selected_aois,
                tracker_id,
                range_mode,
                start_frame,
                end_frame,
            )
            if source_map_was_explicit:
                try:
                    return port.get_tracking_preflight(
                        *args,
                        analysis_source_ids_by_recording=source_map,
                    )
                except TypeError as error:
                    # Keep older test/dummy ports usable while production
                    # AOIPort implementations receive the explicit pin.
                    if (
                        any(
                            source_map[recording_id] != "original_scene"
                            for recording_id in selected_recordings
                        )
                        or "analysis_source_ids_by_recording" not in str(error)
                    ):
                        raise
            return port.get_tracking_preflight(*args)

        def succeeded(completed_task_id: str, result: object) -> None:
            if preflight_generation != self._preflight_generation:
                return
            self._on_preflight_loaded(completed_task_id, result)

        def failed(completed_task_id: str, error: object) -> None:
            if preflight_generation != self._preflight_generation:
                return
            self.error_occurred.emit(error)

        self._task_runner.submit(
            work,
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def _on_preflight_loaded(self, _task_id: str, result: object) -> None:
        self._last_preflight = result
        self.preflight_loaded.emit(result)

    def start_tracking(
        self,
        project_id: str,
        recording_ids: Sequence[str],
        aoi_ids: Sequence[str],
        tracker_id: str,
        range_mode: str,
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        cutie_runtime_options: Optional[object] = None,
        analysis_source_ids_by_recording: Mapping[str, str] | None = None,
    ):
        """Run the selected recording × AOI scope in one background batch."""
        recordings = tuple(str(value) for value in recording_ids if str(value))
        aois = tuple(str(value) for value in aoi_ids if str(value))
        source_map_was_explicit = analysis_source_ids_by_recording is not None
        source_map = {
            recording_id: str(
                (analysis_source_ids_by_recording or {}).get(
                    recording_id, "original_scene"
                )
                or "original_scene"
            )
            for recording_id in recordings
        }
        log_event(
            "aoi.mapping_scope_received",
            "AOI mapping scope received by controller",
            level="INFO",
            project_id=project_id,
            recording_count=len(recordings),
            aoi_count=len(aois),
            tracker_id=tracker_id,
            range_mode=range_mode,
        )
        if not project_id or not recordings or not aois or not tracker_id:
            self.error_occurred.emit(UserError(
                code="AOI_TRACKING_SCOPE_INVALID",
                title=self.tr("Mapping scope is incomplete"),
                message=self.tr("Select at least one recording, one AOI, and a tracker before starting."),
                retryable=False,
            ))
            return None
        preflight = self._last_preflight
        preflight_scope_matches = bool(
            preflight is not None
            and tuple(getattr(preflight, "selected_recording_ids", ())) == recordings
            and tuple(getattr(preflight, "selected_aoi_ids", ())) == aois
        )
        preflight_sources = tuple(
            getattr(preflight, "analysis_source_ids_by_recording", ())
        ) if preflight is not None else ()
        source_pin_matches = (
            not source_map_was_explicit
            or not preflight_sources
            or preflight_sources == tuple(source_map.items())
        )
        if preflight_scope_matches and (
            not source_pin_matches or not bool(getattr(preflight, "can_start", False))
        ):
            reasons = tuple(getattr(preflight, "blocking_reasons", ()))
            if not reasons:
                reasons = tuple(
                    reason
                    for row in tuple(getattr(preflight, "rows", ()))
                    for reason in tuple(getattr(row, "blocking_reasons", ()))
                )
            self.error_occurred.emit(UserError(
                code="AOI_TRACKING_PREFLIGHT_BLOCKED",
                title=self.tr("Mapping preflight blocked"),
                message="\n".join(reasons) or self.tr("Resolve the mapping readiness issues before starting."),
                retryable=False,
            ))
            return None

        task_id = f"aoi_tracking_run_{uuid.uuid4().hex[:8]}"
        batch_id = self._batch_id_for(recordings, aois) or f"AOI_BATCH_{uuid.uuid4().hex[:8]}"
        cancellation = self._cancellation_factory() if self._cancellation_factory else None
        run_generation = self._generation
        port = self._port
        recording_ranges = {
            recording_id: self._effective_range(
                recording_id, range_mode, start_frame, end_frame
            )
            for recording_id in recordings
        }
        estimated_totals = {
            recording_id: self._estimated_work_total(
                recording_id, *recording_ranges[recording_id]
            )
            for recording_id in recordings
        }
        self._active_task_id = task_id
        self._active_batch_id = batch_id
        self.tracking_started.emit(batch_id)
        initial_total = sum(
            total for total in estimated_totals.values() if total is not None
        )
        self.progress_changed.emit(ProgressView(
            task_id=task_id,
            stage=self.tr("AOI mapping"),
            completed=0,
            total=initial_total or len(recordings),
            percent=0.0,
            message=self.tr("Preparing {recordings} recording(s)…").format(recordings=len(recordings)),
        ))

        def work() -> dict[str, object]:
            runs = []
            completed_by_recording = {recording_id: 0 for recording_id in recordings}
            total_by_recording = dict(estimated_totals)

            def emit_batch_progress(
                recording_id: str,
                local_completed: int,
                local_total: int,
                frame_idx: int,
            ) -> None:
                bounded_total = max(0, int(local_total))
                bounded_completed = max(0, min(int(local_completed), bounded_total))
                total_by_recording[recording_id] = bounded_total
                completed_by_recording[recording_id] = bounded_completed
                provisional_total = sum(
                    total if total is not None else bounded_total
                    for total in total_by_recording.values()
                )
                overall_completed = sum(completed_by_recording.values())
                percent = (
                    100.0
                    if provisional_total == 0
                    else overall_completed / provisional_total * 100.0
                )
                self.progress_changed.emit(ProgressView(
                    task_id=task_id,
                    stage=self.tr("AOI mapping"),
                    completed=overall_completed,
                    total=provisional_total,
                    percent=percent,
                    message=(
                        self.tr("Mapping {recording_id}: frame {frame_idx} ({bounded_completed}/{bounded_total}) · batch {overall_completed}/{provisional_total}").format(recording_id=recording_id, frame_idx=int(frame_idx), bounded_completed=bounded_completed, bounded_total=bounded_total, overall_completed=overall_completed, provisional_total=provisional_total)
                    ),
                ))

            for recording_id in recordings:
                effective_start, effective_end = recording_ranges[recording_id]

                def on_frame_progress(
                    completed: int,
                    total: int,
                    frame_idx: int,
                    current_recording_id: str = recording_id,
                ) -> None:
                    emit_batch_progress(
                        current_recording_id,
                        completed,
                        total,
                        frame_idx,
                    )

                tracking_kwargs: dict[str, object] = {
                    "start_frame": effective_start,
                    "end_frame": effective_end,
                    "tracker_id": tracker_id,
                    "progress": on_frame_progress,
                }
                if cancellation is not None:
                    tracking_kwargs["cancellation"] = cancellation
                if tracker_id == "cutie" and cutie_runtime_options is not None:
                    tracking_kwargs["cutie_runtime_options"] = cutie_runtime_options
                if source_map_was_explicit:
                    tracking_kwargs["analysis_source_id"] = source_map[recording_id]
                    try:
                        run = port.run_tracking(
                            project_id, recording_id, aois, **tracking_kwargs
                        )
                    except TypeError as error:
                        # Compatibility is limited to an explicitly pinned
                        # original-scene run on old test/dummy ports.  Never
                        # drop an external source ID and accidentally execute
                        # Cutie against the scene video.
                        if (
                            source_map[recording_id] != "original_scene"
                            or "analysis_source_id" not in str(error)
                        ):
                            raise
                        tracking_kwargs.pop("analysis_source_id", None)
                        run = port.run_tracking(
                            project_id, recording_id, aois, **tracking_kwargs
                        )
                else:
                    run = port.run_tracking(project_id, recording_id, aois, **tracking_kwargs)
                runs.append(run)
                local_total = total_by_recording[recording_id]
                if local_total is None:
                    local_total = 0
                emit_batch_progress(
                    recording_id,
                    local_total,
                    local_total,
                    effective_end if effective_end is not None else -1,
                )
                overall_total = sum(
                    total if total is not None else local_total
                    for total in total_by_recording.values()
                )
                overall_completed = sum(completed_by_recording.values())
                self.progress_changed.emit(ProgressView(
                    task_id=task_id,
                    stage=self.tr("AOI mapping"),
                    completed=overall_completed,
                    total=overall_total,
                    percent=(
                        100.0
                        if overall_total == 0
                        else overall_completed / overall_total * 100.0
                    ),
                    message=(
                        self.tr("Mapped {recording_id} · batch {overall_completed}/{overall_total}").format(recording_id=recording_id, overall_completed=overall_completed, overall_total=overall_total)
                    ),
                ))
            return {"batch_id": batch_id, "runs": tuple(runs)}

        def succeeded(_task_id: str, result: object) -> None:
            if run_generation != self._generation:
                return
            self._active_handle = None
            self._active_task_id = None
            self._active_batch_id = None
            self.batch_finished.emit(result)

        def failed(_task_id: str, error: object) -> None:
            if run_generation != self._generation:
                return
            self._active_handle = None
            self._active_task_id = None
            self._active_batch_id = None
            self.error_occurred.emit(error)

        def cancelled(_task_id: str) -> None:
            if run_generation != self._generation:
                return
            active_batch = self._active_batch_id or batch_id
            self._active_handle = None
            self._active_task_id = None
            self._active_batch_id = None
            self.tracking_cancelled.emit(active_batch)

        self._active_handle = self._task_runner.submit(
            work,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=succeeded,
            on_failed=failed,
            on_cancelled=cancelled,
        )
        return self._active_handle

    def cancel_tracking(self) -> None:
        handle = self._active_handle
        if handle is not None:
            handle.cancel()

    def shutdown(self) -> None:
        """Request cancellation of a batch before the application closes."""
        self.cancel_tracking()

    def _batch_id_for(self, recordings: tuple[str, ...], aois: tuple[str, ...]) -> str | None:
        preflight = self._last_preflight
        if preflight is None:
            return None
        if tuple(getattr(preflight, "selected_recording_ids", ())) != recordings:
            return None
        if tuple(getattr(preflight, "selected_aoi_ids", ())) != aois:
            return None
        return str(getattr(preflight, "batch_id", "")) or None

    def _effective_range(
        self,
        recording_id: str,
        range_mode: str,
        start_frame: Optional[int],
        end_frame: Optional[int],
    ) -> tuple[Optional[int], Optional[int]]:
        if range_mode != "ANCHOR_TO_END" or start_frame is not None:
            return start_frame, end_frame
        preflight = self._last_preflight
        anchors = [
            int(row.anchor_frame_idx)
            for row in tuple(getattr(preflight, "rows", ()))
            if getattr(row, "recording_id", None) == recording_id
            and getattr(row, "anchor_frame_idx", None) is not None
        ] if preflight is not None else []
        return (min(anchors) if anchors else None), end_frame

    def _estimated_work_total(
        self,
        recording_id: str,
        start_frame: Optional[int],
        end_frame: Optional[int],
    ) -> int | None:
        """Estimate propagation work from the current preflight result."""
        preflight = self._last_preflight
        rows = tuple(getattr(preflight, "rows", ())) if preflight is not None else ()
        recording_rows = tuple(
            row
            for row in rows
            if getattr(row, "recording_id", None) == recording_id
        )
        frame_count = next(
            (
                int(getattr(row, "frame_count"))
                for row in recording_rows
                if getattr(row, "frame_count", None) is not None
                and int(getattr(row, "frame_count")) > 0
            ),
            None,
        )
        anchors = [
            int(getattr(row, "anchor_frame_idx"))
            for row in recording_rows
            if getattr(row, "anchor_frame_idx", None) is not None
        ]
        if frame_count is None or not anchors:
            return None

        start = max(0, int(start_frame)) if start_frame is not None else 0
        end = (
            min(frame_count - 1, int(end_frame))
            if end_frame is not None
            else frame_count - 1
        )
        anchor = anchors[0]
        backward_start = min(anchor - 1, end)
        backward_total = (
            max(0, backward_start - start + 1)
            if start < anchor
            else 0
        )
        forward_start = max(start, anchor + 1)
        forward_total = max(0, end - forward_start + 1)
        return backward_total + forward_total

    def accept_frame_result(
        self,
        *,
        generation: int,
        recording_id: str,
        aoi_id: str,
        run_id: str,
        frame_result: object,
    ) -> bool:
        if generation != self._generation:
            return False
        if (recording_id, aoi_id, run_id) != (
            self._current_recording_id,
            self._current_aoi_id,
            self._current_run_id,
        ):
            return False
        self.frame_loaded.emit(frame_result)
        return True
