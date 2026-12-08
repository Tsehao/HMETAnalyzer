"""View-model for the QML Events page (Q5.1)."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from hmet_analyzer.app.viewmodels.timeline_model import LaneSet

from hmet_analyzer.app.analysis_source_display import event_run_option, vendor_events_option
from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.viewmodels._base import GUARD_SELECT_RECORDS, PageViewModel
from hmet_analyzer.app.viewmodels._data_manager import request_data_manager
from hmet_analyzer.app.viewmodels.event_chart_model import fixation_histogram, main_sequence
from hmet_analyzer.app.viewmodels.recording_list_model import build_recording_rows
from hmet_analyzer.application.dto.analysis import (
    NATIVE_EVENT_RUN_ID,
    EventExtractionCommand,
    EventSourceMode,
    PreprocessingConfigView,
    ProcessingScope,
    ProcessingScopeMode,
)
from hmet_analyzer.application.dto.sync_preview import PlaybackState
from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP

_LIGHT = COLORS["light"]

_EVENT_ALIASES: dict[str, str] = {
    "fixation": "fixation",
    "fixations": "fixation",
    "fixation_event": "fixation",
    "注视": "fixation",
    "blink": "blink",
    "blinks": "blink",
    "blink_event": "blink",
    "眨眼": "blink",
    "saccade": "saccade",
    "saccades": "saccade",
    "saccade_event": "saccade",
    "扫视": "saccade",
}
_NATIVE_EVENT_ALGORITHMS = frozenset({"vendor", "vendor_events"})
_COMPLETED_RUN_STATES = frozenset({"completed", "succeeded"})
_NATIVE_DETECTOR_KIND = "device_native_converter"
_VELOCITY_PARAMETER_PREFIX = "velocity_threshold_"
# Used until the Core detector list arrives; its parameter names take priority.
_DEFAULT_DETECTOR_ID = "ivt_angular"
# Wearable scene gaze carries more noise and head motion than screen data: on
# real AIS data 30 deg/s left almost no fixations. Core keeps its own default.
_DEFAULT_ANGULAR_THRESHOLD = 100.0
_FALLBACK_VELOCITY_PARAMETER = (
    "velocity_threshold_deg_per_sec",
    "deg/s",
    _DEFAULT_ANGULAR_THRESHOLD,
)
# Every recording uses a deg/s threshold. Old pixel-based runs can still be
# viewed, but the page no longer starts new ones.
_PIXEL_DETECTOR_IDS = frozenset({"ivt_spatial"})
# Stepper range in deg/s: minimum, maximum, step.
_VELOCITY_RANGE = (5.0, 1000.0, 5.0)

PREPROCESSING_STAGES: tuple[str, ...] = ("validity", "smoothing", "interpolation")
_PREPROCESSING_TITLES: dict[str, str] = {
    "validity": QT_TRANSLATE_NOOP("EventsViewModel", "Validity filter"),
    "smoothing": QT_TRANSLATE_NOOP("EventsViewModel", "Smoothing"),
    "interpolation": QT_TRANSLATE_NOOP("EventsViewModel", "Gap interpolation"),
}
# Extra exclusions of the validity stage, shown as switches in this order.
_EXCLUSION_OPTIONS: dict[str, str] = {
    "exclude_out_of_frame": QT_TRANSLATE_NOOP("EventsViewModel", "Remove gaze outside the frame"),
    # Last, so the blink margin appears right below its switch.
    "exclude_blinks": QT_TRANSLATE_NOOP("EventsViewModel", "Remove device-labelled blinks"),
}
_EXCLUSION_SUMMARIES: dict[str, str] = {
    "exclude_blinks": QT_TRANSLATE_NOOP("EventsViewModel", "blinks removed"),
    "exclude_out_of_frame": QT_TRANSLATE_NOOP("EventsViewModel", "outside frame removed"),
}
_BLINK_PADDING = "blink_padding_ms"
_PREPROCESSING_OFF_TEXT: dict[str, str] = {
    "smoothing": QT_TRANSLATE_NOOP("EventsViewModel", "Smoothing off"),
    "interpolation": QT_TRANSLATE_NOOP("EventsViewModel", "Gap interpolation off"),
}
_PREPROCESSING_ENABLED_FIELDS: dict[str, str] = {
    "smoothing": "smoothing_enabled",
    "interpolation": "interpolation_enabled",
}
_PREPROCESSING_METHOD_FIELDS: dict[str, str] = {
    "validity": "validity_filter_method",
    "smoothing": "smoothing_filter",
    "interpolation": "interpolation_method",
}


# Each message has a source, so one success never hides another problem.
# The first source with a message is the one shown.
_RECORDING_ERRORS = ("video", "sources", "events", "gaze", "qa")
_ERROR_ORDER = ("settings", "run", *_RECORDING_ERRORS)


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _coerce_param(kind: str, value: Any) -> int | float | None:
    if value is None:
        return None
    if kind == "int":
        return int(round(float(value)))
    return float(value)


def _format_number(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"


def _sync_legacy_preprocessing_fields(config: PreprocessingConfigView) -> PreprocessingConfigView:
    """Keep the scalar window/gap fields equal to the ``window_ms``/``max_gap_ms`` params."""
    updates: dict[str, int] = {}
    window = config.smoothing_params.get("window_ms")
    if window is not None:
        updates["smoothing_window_ms"] = int(round(float(window)))
    gap = config.interpolation_params.get("max_gap_ms")
    if gap is not None:
        updates["interpolation_max_gap_ms"] = int(round(float(gap)))
    return replace(config, **updates) if updates else config


class EventsViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``EventDetectionPage``'s contract."""

    hold_notifies_when_hidden = True

    # --- Original EventDetectionPage signals (22 + aliases) ---
    pipeline_requested = Signal(object)
    cancel_requested = Signal(str)
    manage_inputs_requested = Signal()
    save_draft_requested = Signal(object)
    load_draft_requested = Signal()
    run_selected = Signal(str, str, str)
    preview_requested = Signal(str, str, str, int, int)
    qa_requested = Signal(str, str, str)
    artifact_availability_requested = Signal(str, str, str)
    note_load_requested = Signal(str, str, str)
    note_save_requested = Signal(str, str, str, str)
    export_requested = Signal(object)
    review_requested = Signal(str, str, str)
    inspect_recording_requested = Signal(str, str)
    event_overlay_requested = Signal(str, str, str)
    continue_to_preview_requested = Signal()
    scene_recording_selected = Signal(str)
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    playback_rate_changed = Signal(float)
    speed_changed = playback_rate_changed

    # --- Deep-access replacement signal (§4.3) ---
    visual_event_run_changed = Signal()

    # --- QML notify signals ---
    recordingsChanged = Signal()
    playbackChanged = Signal()
    frameChanged = Signal()
    configChanged = Signal()
    runsChanged = Signal()
    resultsChanged = Signal()
    timelineChanged = Signal()
    overlayChanged = Signal()
    taskChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._video_item: Any = None
        self._project_id = ""
        self._current_recording_id: str | None = None
        self._visual_recording_id: str | None = None
        self._checked_recording_ids: set[str] = set()
        self._recordings: list[dict[str, Any]] = []
        self._base_recording_meta: dict[str, tuple[str, str]] = {}
        self._stage_summary_by_recording: dict[str, dict[str, Any]] = {}
        self._eligibility_by_recording: dict[str, dict[str, Any]] = {}
        self._checked_indexes: list[int] = []
        self._selected_recording_index = -1

        self._scene_source: Any = None
        self._scene_frame_timeline: Any = None
        self._last_frame: Any = None
        self._last_presentation: Any = None
        self._scene_frame_time_ms: float | None = None
        self._total_frames = 0
        self._fps = 30.0
        self._duration_s = 0.0
        self._current_frame = 0
        self._current_time_s = 0.0
        self._playback_state = PlaybackState.EMPTY
        self._playback_rate = 1.0

        self._detectors: list[Any] = []
        self._source_mode_index = 1  # 0=device_native, 1=recompute
        self._selected_detector_id = _DEFAULT_DETECTOR_ID
        # One threshold per detector: their units differ, so values never carry over.
        self._velocity_thresholds: dict[str, float] = {}
        self._min_fixation_ms = 60.0
        self._preprocessing_config = PreprocessingConfigView()
        self._preprocessing_methods: list[Any] = []
        # (stage, parameter name, message) of the last refused value.
        self._param_error: tuple[str, str, str] | None = None
        self._param_error_text = ""
        # (stage, parameter name, text) typed but not yet applied.
        self._param_draft: tuple[str, str, str] | None = None
        self._errors: dict[str, str] = {}

        self._runs_cache: list[Any] = []
        self._visual_runs_by_recording: dict[str, tuple[Any, ...]] = {}
        self._visual_source_preferences: dict[str, str] = {}
        self._visual_event_run_id: str | None = None
        self._selected_event_run_id: str | None = None

        self._events: tuple[Any, ...] = ()
        self._event_intervals: list[tuple[float, float, str]] = []
        self._gaze_samples: tuple[Any, ...] = ()
        self._gaze_timestamps_ms: list[float] = []
        self._has_gaze_data = False
        self._timeline_lanes: list[dict[str, Any]] = self._build_timeline_lanes([], [], [])
        self._timeline_lane_set = LaneSet(self)
        self._timeline_lane_set.set_lanes(self._timeline_lanes)
        self.timelineChanged.connect(self._publish_timeline_lanes)
        self._fixation_count = 0
        self._saccade_count = 0
        self._blink_count = 0
        self._median_fix_ms = 0
        self._mean_fix_ms = 0
        self._hist_bins: list[float] = []
        self._scatter_points: list[list[float]] = []
        self._fixation_chart: dict[str, Any] = fixation_histogram(())
        self._main_sequence_chart: dict[str, Any] = main_sequence((), None, None)
        self._main_sequence_key: tuple[int, int] | None = None

        self._show_gaze = True
        self._show_gaze_trail = False
        self._overlay_label = ""
        self._overlay_meta = ""

        self._active_task_id: str | None = None
        self._task_running = False
        self._task_progress = 0.0
        self._task_state = ""
        self._qa_summary: Any = None
        self._run_note = ""
        self._artifact_availability: Any = None
        self._preview_rows: list[Any] = []

    @Slot(QObject)
    def attach_video_item(self, item: QObject | None) -> None:
        self._video_item = item
        if item is not None and self._last_frame is not None:
            item.set_frame(self._last_frame)
            self._refresh_video_overlays()

    # ------------------------------------------------------------------
    # Messages, kept per source
    # ------------------------------------------------------------------
    def _set_source_error(self, source: str, message: object | None) -> None:
        self._errors[source] = str(getattr(message, "message", message) or "")
        shown = next((self._errors[s] for s in _ERROR_ORDER if self._errors.get(s)), "")
        super().set_error(shown)

    def _clear_errors(self, sources: Iterable[str]) -> None:
        for source in sources:
            self._set_source_error(source, "")

    def set_error(self, message: object | None) -> None:
        """Set the detection message; an empty one clears it."""
        self._set_source_error("run", message)

    def set_detection_failed(self, error: Any, recording_ids: Iterable[str] = ()) -> None:
        """Show why detection did not start or which recordings failed."""
        text = str(getattr(error, "message", error) or "")
        ids = [str(item) for item in recording_ids or ()]
        names = {
            row["id"]: str(row.get("name") or row["id"]) for row in self._recordings if row["id"]
        }
        # The list shows names, so messages should not show internal ids. Longer ids
        # go first, because one id can be the start of another.
        for rec_id in sorted(names, key=len, reverse=True):
            text = text.replace(rec_id, names[rec_id])
        if ids and ids != [self._visual_recording_id or self._current_recording_id]:
            shown = self.tr(", ").join(names.get(item, item) for item in ids[:3])
            if len(ids) > 3:
                shown += "…"
            text = f"{shown}: {text}"
        self.set_error(text)
        if self._task_state == "succeeded":
            self._task_state = "issues"
            self.taskChanged.emit()

    @property
    def current_frame_time_ms(self) -> float | None:
        return self._scene_frame_time_ms

    # ------------------------------------------------------------------
    # Public methods matching EventDetectionPage contract
    # ------------------------------------------------------------------
    def _visual_event_runs(self, recording_id: str | None = None) -> tuple[Any, ...]:
        rec_id = str(recording_id or self._visual_recording_id or self._current_recording_id or "")
        return self._visual_runs_by_recording.get(rec_id, ())

    def resizeEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def showEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def blink_cb(self) -> None:
        return None

    def blink_duration_spin(self) -> None:
        return None

    def select_recording(self, recording_id: str | None) -> None:
        rec_id = str(recording_id or "")
        if rec_id:
            if rec_id != self._visual_recording_id:
                self._clear_errors(_RECORDING_ERRORS)
                # Each recording restores its own source, defaulting to native.
                self._visual_event_run_id = self._preferred_visual_run_id(rec_id)
            self._current_recording_id = rec_id
            self._visual_recording_id = rec_id
            self._sync_selected_index()
            self.recordingsChanged.emit()
            self.runsChanged.emit()

    def select_visual_recording(self, recording_id: str | None) -> None:
        self.select_recording(recording_id)

    def begin_scene_recording_load(self, recording_id: str | None) -> None:
        self.select_recording(recording_id)

    def set_scene_video_source(self, source: Any) -> None:
        self._scene_source = source
        if source is not None:
            self._total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
            fps = float(getattr(source, "fps", 0.0) or 0.0)
            self._fps = fps if fps > 0 else 30.0
            dur_us = int(getattr(source, "duration_us", 0) or 0)
            self._duration_s = dur_us / 1_000_000.0 if dur_us > 0 else (self._total_frames / self._fps if self._total_frames else 0.0)
            rec_id = str(getattr(source, "recording_id", "") or "")
            if rec_id:
                self._current_recording_id = rec_id
                self._visual_recording_id = rec_id
                self._sync_selected_index()
        else:
            self._total_frames = 0
            self._duration_s = 0.0
        self.frameChanged.emit()
        self.recordingsChanged.emit()

    def set_scene_frame_timeline(self, timeline: Any) -> None:
        self._scene_frame_timeline = timeline
        if timeline is not None:
            total = int(getattr(timeline, "total_frames", 0) or len(getattr(timeline, "frame_times_us", ())))
            if total > 0:
                self._total_frames = total
            dur_us = int(getattr(timeline, "duration_us", 0) or 0)
            if dur_us > 0:
                self._duration_s = dur_us / 1_000_000.0
        self.frameChanged.emit()

    def begin_event_source_load(
        self,
        project_id: str | None = None,
        recording_id: str | None = None,
        event_run_id: str | None = None,
        *_args: Any,
    ) -> None:
        if project_id:
            self._project_id = str(project_id)
        if recording_id:
            self._current_recording_id = str(recording_id)
            self._visual_recording_id = str(recording_id)
            self._sync_selected_index()
        if event_run_id is not None:
            self._visual_event_run_id = str(event_run_id)
        self._gaze_samples = ()
        self._gaze_timestamps_ms = []
        self._has_gaze_data = False
        # Results from the previous source must not stay on the new timeline.
        self._events = ()
        self._qa_summary = None
        self._clear_errors(("events", "gaze", "qa"))
        self._recompute_event_stats_and_lanes()
        self.set_busy(True)
        self.recordingsChanged.emit()
        self.runsChanged.emit()

    def set_event_playback_failed(
        self,
        _project_id: str,
        _recording_id: str,
        _event_run_id: str,
        *,
        kind: str = "events",
        error: Any = None,
    ) -> None:
        """Report that the ``events`` or ``gaze`` of the shown source did not load."""
        self.set_busy(False)
        reason = str(getattr(error, "message", error) or "")
        text = (
            self.tr("Gaze could not be loaded.")
            if kind == "gaze"
            else self.tr("Events could not be loaded.")
        )
        self._set_source_error("gaze" if kind == "gaze" else "events", f"{text} {reason}".strip())

    def set_scene_frame_presentation(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        self._clear_errors(("video",))
        self._last_frame = frame
        self._last_presentation = presentation
        frame_index = max(0, int(getattr(frame, "frame_index", 0)))
        self._current_frame = frame_index
        time_us = getattr(presentation, "frame_time_us", None)
        self._current_time_s = (
            float(time_us) / 1_000_000.0
            if time_us is not None
            else frame_index / max(1.0, self._fps)
        )
        self._scene_frame_time_ms = self._current_time_s * 1000.0
        self._overlay_meta = self.tr("Frame {frame_index:06d} · {fps:.0f} fps").format(frame_index=frame_index, fps=self._fps)
        if self._video_item is not None:
            self._video_item.set_frame(frame)
        self._refresh_video_overlays()
        self.frameChanged.emit()

    def set_scene_playback_state(self, state: Any) -> None:
        value = getattr(state, "value", state)
        try:
            self._playback_state = PlaybackState(str(value).lower())
        except ValueError:
            self._playback_state = PlaybackState.EMPTY
        self.playbackChanged.emit()
        self._note_playback_loading(self._playback_state == PlaybackState.LOADING)

    def set_scene_video_error(self, message: str | None) -> None:
        self._set_source_error("video", message)

    def set_playback_rate(self, rate: float) -> None:
        self._playback_rate = float(rate)
        self.playbackChanged.emit()

    @staticmethod
    def _sample_time_ms(sample: Any) -> float | None:
        raw_ms = _val(sample, "timestamp_ms")
        if raw_ms is None:
            raw_ms = _val(sample, "time_ms")
        if raw_ms is not None:
            val = float(raw_ms)
            return val if math.isfinite(val) else None
        raw_us = _val(sample, "timestamp_us")
        if raw_us is not None:
            val = float(raw_us) / 1000.0
            return val if math.isfinite(val) else None
        raw_s = _val(sample, "time_s")
        if raw_s is not None:
            val = float(raw_s) * 1000.0
            return val if math.isfinite(val) else None
        return None

    @staticmethod
    def _sample_point(sample: Any) -> tuple[float, float, bool] | None:
        x = _val(sample, "x_px")
        if x is None:
            x = _val(sample, "gaze_x")
        y = _val(sample, "y_px")
        if y is None:
            y = _val(sample, "gaze_y")
        if x is None or y is None:
            return None
        fx, fy = float(x), float(y)
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return None
        valid = bool(_val(sample, "valid", True))
        return (fx, fy, valid)

    def set_gaze_samples(
        self,
        samples: Iterable[Any],
        *,
        has_gaze_data: bool | None = None,
    ) -> None:
        if samples:
            self._clear_errors(("gaze",))
        timed: list[tuple[float, Any]] = []
        for s in samples or ():
            t_ms = self._sample_time_ms(s)
            if t_ms is not None:
                timed.append((t_ms, s))
        timed.sort(key=lambda pair: pair[0])
        self._gaze_timestamps_ms = [pair[0] for pair in timed]
        self._gaze_samples = tuple(pair[1] for pair in timed)
        self._has_gaze_data = bool(timed) if has_gaze_data is None else bool(has_gaze_data)
        self._refresh_video_overlays()

    def _active_event_label_at(self, time_ms: float) -> str:
        for s_ms, e_ms, label in self._event_intervals:
            if s_ms <= time_ms <= e_ms:
                return label
        return ""

    def _refresh_video_overlays(self) -> None:
        t_ms = (
            self._scene_frame_time_ms
            if self._scene_frame_time_ms is not None
            else self._current_time_s * 1000.0
        )
        new_label = self._active_event_label_at(t_ms)
        self._overlay_label = new_label

        if self._video_item is not None:
            overlays: dict[str, Any] = {}
            gaze_pt: tuple[float, float, bool] | None = None
            if self._show_gaze:
                if self._gaze_timestamps_ms:
                    idx = bisect_left(self._gaze_timestamps_ms, t_ms)
                    best_idx: int | None = None
                    best_dt = 120.0
                    for cand in (idx - 1, idx):
                        if 0 <= cand < len(self._gaze_timestamps_ms):
                            dt = abs(self._gaze_timestamps_ms[cand] - t_ms)
                            if dt <= best_dt:
                                best_dt = dt
                                best_idx = cand
                    if best_idx is not None:
                        gaze_pt = self._sample_point(self._gaze_samples[best_idx])
                elif self._last_presentation is not None:
                    gaze_pt = getattr(self._last_presentation, "gaze", None)
                if gaze_pt is not None:
                    overlays["gaze"] = gaze_pt

            if self._show_gaze_trail:
                trail: list[tuple[float, float, bool]] = []
                if self._gaze_timestamps_ms:
                    lo = bisect_left(self._gaze_timestamps_ms, t_ms - 500.0)
                    hi = bisect_right(self._gaze_timestamps_ms, t_ms)
                    for sample in self._gaze_samples[lo:hi]:
                        pt = self._sample_point(sample)
                        if pt is not None:
                            trail.append(pt)
                elif self._last_presentation is not None:
                    raw_trail = getattr(self._last_presentation, "gaze_trail", None)
                    if raw_trail:
                        trail = list(raw_trail)
                if trail:
                    overlays["gaze_trail"] = trail

            self._video_item.set_overlays(overlays)
        self.overlayChanged.emit()

    def set_events(self, events: Iterable[Any], **_kwargs: Any) -> None:
        self.set_busy(False)
        self._clear_errors(("events",))
        self._events = tuple(events or ())
        self._recompute_event_stats_and_lanes()

    def set_detectors(self, detectors: Iterable[Any]) -> None:
        self._detectors = list(detectors or ())
        choices = [self._detector_id(d) for d in self._recompute_detectors()]
        if choices and self._selected_detector_id not in choices:
            self._selected_detector_id = choices[0]
        self.configChanged.emit()

    @staticmethod
    def _detector_id(detector: Any) -> str:
        return str(_val(detector, "algorithm_id") or _val(detector, "detector_id") or "")

    def _is_native_detector(self, detector: Any) -> bool:
        return (
            str(_val(detector, "detector_kind") or "") == _NATIVE_DETECTOR_KIND
            or self._detector_id(detector) in _NATIVE_EVENT_ALGORITHMS
        )

    def _recompute_detectors(self) -> list[Any]:
        """Detectors offered for recomputing: no native converters or pixel thresholds."""
        return [
            d
            for d in self._detectors
            if self._detector_id(d)
            and self._detector_id(d) not in _PIXEL_DETECTOR_IDS
            and not self._is_native_detector(d)
        ]

    def _velocity_parameter(self) -> tuple[str, str, float]:
        """Core parameter name, unit and default of the selected detector's threshold."""
        for detector in self._recompute_detectors():
            if self._detector_id(detector) != self._selected_detector_id:
                continue
            schema = _val(detector, "parameter_schema") or {}
            for name, spec in schema.items():
                if str(name).startswith(_VELOCITY_PARAMETER_PREFIX):
                    default = (
                        _DEFAULT_ANGULAR_THRESHOLD
                        if self._selected_detector_id == _DEFAULT_DETECTOR_ID
                        else float(spec.get("default") or 0.0)
                    )
                    return str(name), str(spec.get("unit") or ""), default
        return _FALLBACK_VELOCITY_PARAMETER

    def set_context(self, context: Any = None, recordings: Iterable[Any] = (), **_kwargs: Any) -> None:
        if context is not None:
            self._project_id = str(getattr(context, "project_id", "") or self._project_id)
            rec_id = getattr(context, "recording_id", None)
            if rec_id and not self._current_recording_id:
                self._current_recording_id = str(rec_id)
                self._visual_recording_id = str(rec_id)
        if recordings:
            self.set_recording_choices(recordings, selected_recording_id=self._current_recording_id)

    def set_project_context(
        self,
        project_id: str | None = None,
        recording_id: str | None = None,
    ) -> None:
        """Bridge contract: identify the active project and recording."""
        target_project = str(project_id or "").strip()
        target_recording = str(recording_id or "").strip()
        if target_project != self._project_id:
            self._checked_indexes = []
            self._checked_recording_ids = set()
            self._set_selection_hint(False)
            self._param_error = self._param_draft = None
            self._clear_errors(_ERROR_ORDER)
            self._clear_task()
        elif target_recording != (self._visual_recording_id or ""):
            self._clear_errors(_RECORDING_ERRORS)
        self._project_id = target_project
        self._current_recording_id = target_recording
        self._visual_recording_id = target_recording or None
        self._sync_selected_index()
        self.recordingsChanged.emit()

    def _compose_recording_status(
        self,
        rec_id: str,
        base_line: str,
        base_status: str,
    ) -> tuple[str, str, str]:
        summary = self._stage_summary_by_recording.get(rec_id, {})
        elig = self._eligibility_by_recording.get(rec_id, {})
        live_local_count = sum(
            1
            for run in self._visual_runs_by_recording.get(rec_id, ())
            if self._is_selectable_local_run(run)
        )
        local_run_count = max(int(summary.get("event_run_count") or 0), live_local_count)
        native_avail = bool(summary.get("native_events_available"))
        gaze_pct = summary.get("gaze_valid_percent")
        if gaze_pct is None and elig.get("gaze_available"):
            gaze_pct = elig.get("gaze_valid_percent")
        gaze_avail = bool(elig.get("gaze_available")) or int(summary.get("gaze_rows_total") or 0) > 0
        gaze_explicitly_missing = (
            ("gaze_available" in elig and not elig["gaze_available"])
            or (
                bool(summary)
                and int(summary.get("gaze_rows_total") or 0) == 0
                and not native_avail
                and local_run_count == 0
            )
        )

        if base_line and rec_id not in self._stage_summary_by_recording and local_run_count == 0:
            return base_line, base_status or "none", base_line
        gaze_suffix = self.tr(" · Gaze {gaze_pct:.0f}% valid").format(gaze_pct=float(gaze_pct)) if gaze_pct is not None else ""
        if local_run_count > 0:
            line = self.tr("Events · {local_run_count} run{value}").format(local_run_count=local_run_count, value='s' if local_run_count != 1 else '')
            return line, "done", self.tr("{local_run_count} event run(s) completed{gaze_suffix}").format(local_run_count=local_run_count, gaze_suffix=gaze_suffix)
        if native_avail:
            return self.tr("Native events"), "ready", self.tr("Native device events available{gaze_suffix}").format(gaze_suffix=gaze_suffix)
        if gaze_avail:
            line = self.tr("Gaze {gaze_pct}% ready").format(gaze_pct=int(round(float(gaze_pct)))) if gaze_pct is not None else self.tr("Gaze imported")
            detail = (
                self.tr("Gaze imported ({gaze_pct:.1f}% valid)").format(gaze_pct=float(gaze_pct)) if gaze_pct is not None else self.tr("Gaze imported")
            ) + self.tr(" · Ready for event detection")
            return line, "ready", detail
        if gaze_explicitly_missing:
            return self.tr("No gaze data"), "attention", str(elig.get("status_reason") or self.tr("No valid gaze data available"))
        if elig.get("event_run_available"):
            return self.tr("Events ready"), "ready", self.tr("Eye events available")
        return base_line, base_status or "none", base_line

    def _apply_recording_statuses(self) -> None:
        if not self._recordings:
            return
        updated: list[dict[str, Any]] = []
        for row in self._recordings:
            entry = dict(row)
            rec_id = str(entry.get("id") or "")
            base_line, base_status = self._base_recording_meta.get(
                rec_id,
                (str(entry.get("line") or ""), str(entry.get("status") or "none")),
            )
            line, dot_status, detail = self._compose_recording_status(rec_id, base_line, base_status)
            entry["line"] = line
            entry["status"] = dot_status
            if detail:
                entry["detail"] = detail
            else:
                entry.pop("detail", None)
            updated.append(entry)
        self._recordings = updated

    def set_recording_stage_statuses(self, summary_recordings: Iterable[Any]) -> None:
        """Update per-recording gaze and event status from Summary rows."""
        items = list(summary_recordings or ())
        if not items:
            self._stage_summary_by_recording.clear()
            self._apply_recording_statuses()
            self.recordingsChanged.emit()
            return
        for item in items:
            rec_id = str(_val(item, "recording_id") or _val(item, "id") or "").strip()
            if not rec_id:
                continue
            self._stage_summary_by_recording[rec_id] = {
                "event_run_count": int(_val(item, "event_run_count") or 0),
                "native_events_available": bool(_val(item, "native_events_available")),
                "gaze_valid_percent": _val(item, "gaze_valid_percent"),
                "gaze_rows_total": int(_val(item, "gaze_rows_total") or 0),
            }
        self._apply_recording_statuses()
        self.recordingsChanged.emit()

    def set_recording_choices(
        self,
        recordings: Iterable[Any],
        selected_recording_id: str | None = None,
    ) -> None:
        items = list(recordings or ())
        for item in items:
            rec_id = str(_val(item, "recording_id") or _val(item, "id") or "").strip()
            if not rec_id:
                continue
            elig = dict(self._eligibility_by_recording.get(rec_id) or {})
            elig_changed = False
            for key in ("gaze_available", "gaze_valid_percent", "is_ready", "status_reason", "event_run_available"):
                raw_val = _val(item, key)
                if raw_val is not None:
                    elig[key] = raw_val
                    elig_changed = True
            if elig_changed:
                self._eligibility_by_recording[rec_id] = elig
            if any(_val(item, k) is not None for k in ("event_run_count", "native_events_available", "gaze_rows_total")):
                summary = dict(self._stage_summary_by_recording.get(rec_id) or {})
                for key in ("event_run_count", "native_events_available", "gaze_valid_percent", "gaze_rows_total"):
                    raw_val = _val(item, key)
                    if raw_val is not None:
                        summary[key] = raw_val
                self._stage_summary_by_recording[rec_id] = summary

        self._recordings = build_recording_rows(
            items,
            line_builder=lambda r: str(
                _val(r, "event_summary") or _val(r, "line") or _val(r, "status_text") or ""
            ),
            status_builder=lambda r: str(
                _val(r, "event_status") or _val(r, "status") or "none"
            ),
        )
        self._base_recording_meta = {
            r["id"]: (str(r.get("line") or ""), str(r.get("status") or "none"))
            for r in self._recordings
        }
        self._apply_recording_statuses()
        if selected_recording_id is not None:
            self._current_recording_id = str(selected_recording_id or "")
            self._visual_recording_id = self._current_recording_id
        elif not self._current_recording_id and self._recordings:
            self._current_recording_id = self._recordings[0]["id"]
            self._visual_recording_id = self._current_recording_id
        self._sync_checked_indexes()
        if not self._recordings:
            self._set_selection_hint(False)
        self._sync_selected_index()
        self.recordingsChanged.emit()

    def _sync_checked_indexes(self) -> None:
        """Rows can be reordered by a refresh; the recording id owns the check."""
        known = {row["id"] for row in self._recordings}
        self._checked_recording_ids &= known
        self._checked_indexes = [
            i for i, row in enumerate(self._recordings) if row["id"] in self._checked_recording_ids
        ]

    def set_eligibility(self, items: Iterable[Any]) -> None:
        if items:
            self.set_recording_choices(items, selected_recording_id=self._current_recording_id)

    def set_draft_saved(self, *_args: Any) -> None:
        self.set_notice(self.tr("Draft saved"))

    def set_config_from_draft(self, config: Any) -> None:
        if config is not None:
            # Invalid gaze is always removed, so older drafts with this step off
            # (which still dropped it) open with it on.
            if not config.validity_filter_enabled or config.validity_filter_method == "none":
                config = replace(
                    config, validity_filter_enabled=True, validity_filter_method="gaze_valid"
                )
            self._param_draft = None
            self._apply_preprocessing(config, replaced=PREPROCESSING_STAGES)

    def set_preprocessing_methods(self, methods: Iterable[Any] | None) -> None:
        """Store the Core method catalogue (``PreprocessingMethodView`` items or equivalent mappings)."""
        self._preprocessing_methods = [
            m for m in (methods or ()) if str(_val(m, "stage") or "") in PREPROCESSING_STAGES
        ]
        self.configChanged.emit()

    # ------------------------------------------------------------------
    # Preprocessing: stages, parameters and summary built from the catalogue
    # ------------------------------------------------------------------
    def _stage_methods(self, stage: str) -> list[Any]:
        return [m for m in self._preprocessing_methods if str(_val(m, "stage") or "") == stage]

    def _preprocessing_method(self, stage: str, method_id: str) -> Any | None:
        for method in self._stage_methods(stage):
            if str(_val(method, "method_id") or "") == method_id:
                return method
        return None

    def _stage_state(self, stage: str) -> tuple[bool, str]:
        c = self._preprocessing_config
        if stage == "validity":
            return True, str(c.validity_filter_method)
        if stage == "smoothing":
            return bool(c.smoothing_enabled), str(c.smoothing_filter)
        return bool(c.interpolation_enabled), str(c.interpolation_method)

    def _stage_param_values(self, stage: str) -> dict[str, Any]:
        c = self._preprocessing_config
        if stage == "smoothing":
            return dict(c.smoothing_params)
        if stage == "interpolation":
            return dict(c.interpolation_params)
        return {}

    def _legacy_param_value(self, stage: str, name: str) -> Any:
        """Scalar config fields that predate the parameter dicts (window / max gap)."""
        c = self._preprocessing_config
        if stage == "smoothing" and name == "window_ms":
            return c.smoothing_window_ms
        if stage == "interpolation" and name == "max_gap_ms":
            return c.interpolation_max_gap_ms
        return None

    def _stage_parameters(self, stage: str) -> list[Any]:
        """Parameters shown for a stage: the method's own, or the blink margin."""
        if stage == "validity":
            if not self._preprocessing_config.exclude_blinks:
                return []
            return [
                {
                    "name": _BLINK_PADDING,
                    "label": self.tr("Blink margin"),
                    "kind": "int",
                    "unit": "ms",
                    "default": 0,
                    "minimum": 0,
                    "maximum": 1000,
                    "required": True,
                    "description": self.tr("Also removes this much time before and after each blink."),
                }
            ]
        method = self._preprocessing_method(stage, self._stage_state(stage)[1])
        return list(_val(method, "parameters") or ()) if method is not None else []

    def _param_range_text(self, param: Any) -> str:
        minimum, maximum = _val(param, "minimum"), _val(param, "maximum")
        if minimum is not None and maximum is not None:
            return f"{_format_number(minimum)}–{_format_number(maximum)}"
        if minimum is not None:
            return f"≥ {_format_number(minimum)}"
        return f"≤ {_format_number(maximum)}" if maximum is not None else ""

    def _effective_param_value(self, stage: str, param: Any) -> Any:
        """Current config value if set, else the parameter default."""
        name = str(_val(param, "name") or "")
        if stage == "validity":
            return getattr(self._preprocessing_config, name, _val(param, "default"))
        value = self._stage_param_values(stage).get(name)
        if value is not None:
            return value
        legacy = self._legacy_param_value(stage, name)
        if legacy is not None:
            return legacy
        return _val(param, "default")

    def _build_preprocessing_stage(self, stage: str) -> dict[str, Any]:
        enabled, method_id = self._stage_state(stage)
        selected = self._preprocessing_method(stage, method_id)
        params: list[dict[str, Any]] = []
        for p in self._stage_parameters(stage):
            kind = str(_val(p, "kind") or "float")
            name = str(_val(p, "name") or "")
            error = self._param_error
            value = _coerce_param(kind, self._effective_param_value(stage, p))
            text = "" if value is None else str(value).removesuffix(".0")
            if error is not None and error[:2] == (stage, name):
                text = self._param_error_text
            if self._param_draft is not None and self._param_draft[:2] == (stage, name):
                text = self._param_draft[2]
            params.append({
                "name": name,
                "label": str(_val(p, "label") or name),
                "kind": kind,
                "unit": str(_val(p, "unit") or ""),
                "value": value,
                # What the field shows: typed or refused text stays until it is fixed.
                "text": text,
                "minimum": _val(p, "minimum"),
                "maximum": _val(p, "maximum"),
                "required": bool(_val(p, "required", False)),
                "range": self._param_range_text(p),
                "description": str(_val(p, "description") or ""),
                "error": error[2] if error is not None and error[:2] == (stage, name) else "",
            })
        return {
            "stage": stage,
            "title": self.tr(_PREPROCESSING_TITLES[stage]),
            # Removing invalid gaze is not optional, so this stage has no switch.
            "toggleable": stage in _PREPROCESSING_ENABLED_FIELDS,
            "enabled": enabled,
            "methodId": method_id,
            "description": str(_val(selected, "description") or ""),
            "options": [
                {
                    "name": name,
                    "text": self.tr(text),
                    "checked": bool(getattr(self._preprocessing_config, name)),
                }
                for name, text in _EXCLUSION_OPTIONS.items()
            ]
            if stage == "validity"
            else [],
            "methods": [
                {
                    "value": str(_val(m, "method_id") or ""),
                    "text": str(_val(m, "display_name") or _val(m, "method_id") or ""),
                    "available": bool(_val(m, "available", True)),
                    "reason": str(_val(m, "unavailable_reason") or ""),
                }
                for m in self._stage_methods(stage)
            ],
            "params": params,
        }

    def _preprocessing_summary_part(self, stage: str) -> str:
        enabled, method_id = self._stage_state(stage)
        if not enabled:
            return self.tr(_PREPROCESSING_OFF_TEXT[stage])
        method = self._preprocessing_method(stage, method_id)
        if stage == "validity":
            name = str(_val(method, "display_name") or method_id)
            parts = [self.tr("Validity: {name}").format(name=name)]
            for option, text in _EXCLUSION_SUMMARIES.items():
                if not getattr(self._preprocessing_config, option):
                    continue
                part = self.tr(text)
                padding = self._preprocessing_config.blink_padding_ms
                if option == "exclude_blinks" and padding:
                    part += f" (±{padding} ms)"
                parts.append(part)
            return self.tr(", ").join(parts)
        if method is None:
            name = method_id
            legacy_name = "window_ms" if stage == "smoothing" else "max_gap_ms"
            legacy = self._legacy_param_value(stage, legacy_name)
            if legacy is None:
                return name
            body = f"{_format_number(legacy)} ms"
        else:
            name = str(_val(method, "display_name") or method_id)
            pieces: list[tuple[str, str]] = []
            for p in _val(method, "parameters") or ():
                value = self._effective_param_value(stage, p)
                if value is None:
                    continue
                unit = str(_val(p, "unit") or "")
                text = _format_number(value) + (f" {unit}" if unit else "")
                pieces.append((str(_val(p, "label") or _val(p, "name") or ""), text))
            if not pieces:
                return name
            if len(pieces) == 1:
                body = pieces[0][1]
            else:
                detail = ", ".join(f"{label} {text}" for label, text in pieces)
                return f"{name} ({detail})"
        return f"{name} ≤{body}" if stage == "interpolation" else f"{name} {body}"

    def _preprocessing_summary_text(self) -> str:
        return " · ".join(self._preprocessing_summary_part(stage) for stage in PREPROCESSING_STAGES)

    def _apply_preprocessing(
        self,
        config: PreprocessingConfigView,
        *,
        param: tuple[str, str] | None = None,
        replaced: Iterable[str] = (),
    ) -> None:
        """Use ``config``; ``param`` or a whole replaced stage fixes its refused value."""
        error = self._param_error
        if error is not None and (error[:2] == param or error[0] in replaced):
            self._param_error = None
        self._preprocessing_config = config
        self._settings_changed()

    def _param_error_applies(self) -> bool:
        """Whether the refused value belongs to a setting the next run would use."""
        if self._param_error is None or self._source_mode_index == 0:
            return False
        stage, name, _message = self._param_error
        return self._stage_state(stage)[0] and any(
            str(_val(p, "name") or "") == name for p in self._stage_parameters(stage)
        )

    def _settings_changed(self) -> None:
        """Publish a valid change; only a refused value still in use keeps its message."""
        if not self._param_error_applies():
            self._param_error = None
        self._set_source_error("settings", self._param_error[2] if self._param_error else "")
        self.clear_error()
        self.configChanged.emit()

    def _reject_preprocessing(
        self,
        message: str,
        param: tuple[str, str] | None = None,
        text: str = "",
    ) -> None:
        """Show why a change was refused; the previous config stays in force.

        ``param`` (stage, name) also puts the message next to that input, which
        keeps the refused ``text``.
        """
        if param is not None:
            self._param_error = (*param, message)
            self._param_error_text = text
        self._set_source_error("settings", message)
        # Re-emit so QML rebuilds the controls that already reflect the refused choice.
        self.configChanged.emit()

    def _preprocessing_editable_stage(self, stage: str) -> bool:
        return stage in PREPROCESSING_STAGES and bool(self._preprocessing_methods)

    def set_event_runs(self, runs: Iterable[Any]) -> None:
        self._runs_cache = list(runs or ())
        self.runsChanged.emit()

    @staticmethod
    def _is_selectable_local_run(run: Any) -> bool:
        mode = _val(run, "source_mode")
        mode = getattr(mode, "value", mode)
        algorithm = str(_val(run, "algorithm_id") or "").casefold()
        status = str(_val(run, "status") or "completed").casefold()
        return (
            mode != EventSourceMode.DEVICE_NATIVE.value
            and algorithm not in _NATIVE_EVENT_ALGORITHMS
            and status in _COMPLETED_RUN_STATES
        )

    def _preferred_visual_run_id(self, recording_id: str) -> str:
        preferred = self._visual_source_preferences.get(recording_id)
        runs = self._visual_runs_by_recording.get(recording_id, ())
        if preferred and any(
            str(_val(run, "event_run_id") or "") == preferred
            and self._is_selectable_local_run(run)
            for run in runs
        ):
            return preferred
        return NATIVE_EVENT_RUN_ID

    def set_visual_event_runs(
        self,
        project_id: str,
        recording_id: str,
        runs: Iterable[Any],
        preferred_run_id: str | None = None,
    ) -> None:
        """Update one recording's event-source catalog (native stays first)."""
        rec_id = str(recording_id or "").strip()
        if not rec_id or (self._project_id and str(project_id) != self._project_id):
            return
        run_tuple = tuple(
            sorted(runs or (), key=lambda run: str(_val(run, "created_at_utc") or ""))
        )
        self._visual_runs_by_recording[rec_id] = run_tuple
        if rec_id == (self._visual_recording_id or self._current_recording_id):
            self._clear_errors(("sources",))
        if self._recordings:
            self._apply_recording_statuses()
            self.recordingsChanged.emit()
        if preferred_run_id and any(
            str(_val(run, "event_run_id") or "") == preferred_run_id
            and self._is_selectable_local_run(run)
            for run in run_tuple
        ):
            self._visual_source_preferences[rec_id] = str(preferred_run_id)
        if rec_id != (self._visual_recording_id or self._current_recording_id):
            return
        target = self._preferred_visual_run_id(rec_id)
        if target != self._visual_event_run_id:
            self.selectVisualRun(target)
            return
        self.runsChanged.emit()
        self.visual_event_run_changed.emit()

    def set_visual_event_runs_failed(
        self,
        project_id: str,
        recording_id: str,
        error: Any = None,
    ) -> None:
        if self._project_id and str(project_id) != self._project_id:
            return
        if str(recording_id or "") == str(self._visual_recording_id or self._current_recording_id or ""):
            self._set_source_error(
                "sources", error or self.tr("Event sources failed to load.")
            )

    def set_event_query_state(self, *_args: Any) -> None:
        pass

    def set_event_query_failed(self, key: str, error: Any = None) -> None:
        """Report failed statistics of the shown result; other queries have no view here."""
        recording_id = self._visual_recording_id or self._current_recording_id
        if key != f"qa:{self._project_id}/{recording_id}/{self._visual_event_run_id}":
            return
        reason = str(getattr(error, "message", error) or "")
        text = self.tr("Event statistics could not be loaded.")
        self._set_source_error("qa", f"{text} {reason}".strip())

    def set_artifact_availability(self, availability: Any) -> None:
        self._artifact_availability = availability
        self.resultsChanged.emit()

    def set_preview(self, rows: Iterable[Any]) -> None:
        self._preview_rows = list(rows or ())
        self.resultsChanged.emit()

    def _accepts_qa_summary(self, summary: Any) -> bool:
        """Keep late QA for another recording or event source off the charts."""
        if summary is None:
            return True
        project_id = getattr(summary, "project_id", None)
        recording_id = getattr(summary, "recording_id", None)
        run_id = getattr(summary, "event_run_id", None)
        if self._project_id and project_id and str(project_id) != self._project_id:
            return False
        visible = self._visual_recording_id or self._current_recording_id
        if visible and recording_id and str(recording_id) != visible:
            return False
        selected = self._visual_event_run_id
        if not selected or not run_id or str(run_id) == selected:
            return True
        return selected == NATIVE_EVENT_RUN_ID and any(
            str(_val(run, "event_run_id") or "") == str(run_id)
            and not self._is_selectable_local_run(run)
            for run in self._visual_event_runs(visible)
        )

    def set_qa_summary(self, summary: Any) -> None:
        if not self._accepts_qa_summary(summary):
            return
        self._clear_errors(("qa",))
        self._qa_summary = summary
        self._recompute_event_stats_and_lanes()

    def set_group_qa(self, *_args: Any) -> None:
        pass

    def set_run_note(self, note: Any) -> None:
        self._run_note = str(getattr(note, "note_text", note) or "")
        self.resultsChanged.emit()

    def set_export_completed(self, path: Any = "") -> None:
        self.set_notice(self.tr("Exported: {path}").format(path=path))

    def set_export_failed(self, message: str | None = None) -> None:
        if message:
            self.set_error(message)

    def set_task_state(self, task_id: str, state: Any) -> None:
        """Follow the controller's ``task_state_changed(task_id, state)``."""
        value = str(getattr(state, "value", state) or "").lower()
        if value == "running":
            self._active_task_id = str(task_id)
            self._task_progress = 0.0
        elif not self._task_running or str(task_id) != self._active_task_id:
            # A late state of an older task must not end the current one.
            return
        self._task_state = value
        self._task_running = value in {"running", "cancelling"}
        if value == "succeeded":
            self.clear_error()
        self.taskChanged.emit()

    def set_progress(self, progress: Any) -> None:
        task_id = getattr(progress, "task_id", None)
        if not self._task_running or (task_id and str(task_id) != self._active_task_id):
            return
        pct = getattr(progress, "percent", None)
        if pct is None:
            pct = getattr(progress, "fraction", 0.0)
            self._task_progress = float(pct or 0.0)
        else:
            self._task_progress = float(pct) / 100.0
        self.taskChanged.emit()

    def reset_task_view(self) -> None:
        """Forget a finished task; a running one can still be followed and cancelled."""
        if not self._task_running:
            self._clear_task()

    def _clear_task(self) -> None:
        self._active_task_id = None
        self._task_running = False
        self._task_progress = 0.0
        self._task_state = ""
        self.taskChanged.emit()

    def reset_form(self) -> None:
        self._events = ()
        self._recompute_event_stats_and_lanes()
        self.reset_task_view()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _sync_selected_index(self) -> None:
        target = self._current_recording_id or ""
        idx = -1
        for i, row in enumerate(self._recordings):
            if row["id"] == target:
                idx = i
                break
        self._selected_recording_index = idx

    def _recompute_event_stats_and_lanes(self) -> None:
        fix_blocks: list[list[float]] = []
        sac_blocks: list[list[float]] = []
        blk_blocks: list[list[float]] = []
        fix_durations: list[float] = []
        sac_points: list[list[float]] = []
        intervals: list[tuple[float, float, str]] = []

        for ev in self._events:
            raw_kind = _val(ev, "event_type") or _val(ev, "kind") or _val(ev, "label") or ""
            kind = _EVENT_ALIASES.get(str(raw_kind).strip().casefold())
            bounds = self._event_bounds_s(ev)
            if kind is None or bounds is None:
                continue
            s, e = bounds
            dur_ms = (e - s) * 1000.0
            # Zero-length device events are real events; lanes draw them as ticks.
            if kind == "fixation":
                fix_blocks.append([s, e])
                if dur_ms > 0:
                    fix_durations.append(dur_ms)
                intervals.append((s * 1000.0, e * 1000.0, self.tr("Fixation")))
            elif kind == "saccade":
                sac_blocks.append([s, e])
                amp = _val(ev, "amplitude_deg") or _val(ev, "amplitude_px")
                vel = _val(ev, "peak_velocity_deg_s") or _val(ev, "peak_velocity_px_s")
                if amp is not None and vel is not None:
                    sac_points.append([float(amp), float(vel)])
                intervals.append((s * 1000.0, e * 1000.0, self.tr("Saccade")))
            else:
                blk_blocks.append([s, e])
                intervals.append((s * 1000.0, e * 1000.0, self.tr("Blink")))

        self._event_intervals = intervals

        self._fixation_count = len(fix_blocks)
        self._saccade_count = len(sac_blocks)
        self._blink_count = len(blk_blocks)
        # QA holds the run's measured distributions; playback rows have no
        # amplitude or velocity, and those values must never be invented.
        qa = self._qa_summary
        durations = list(getattr(qa, "fixation_durations_ms", ()) or ()) or fix_durations
        self._fixation_chart = fixation_histogram(durations)
        self._median_fix_ms = round(self._fixation_chart["median"])
        self._mean_fix_ms = round(self._fixation_chart["mean"])
        self._hist_bins = list(self._fixation_chart["counts"])

        amplitude_unit: str | None = "deg"
        velocity_unit: str | None = "deg/s"
        if qa is not None:
            # Show true angles when Core has them. A run already measured in
            # degrees keeps its paired series; the separate lists may differ in length.
            degree_pairs = getattr(qa, "saccade_peak_velocity_unit", None) != "deg/s" and bool(
                getattr(qa, "saccade_amplitudes_deg", ())
                and getattr(qa, "saccade_peak_velocities_deg_s", ())
            )
            amplitudes = (
                qa.saccade_amplitudes_deg if degree_pairs else getattr(qa, "saccade_amplitudes", ())
            )
            velocities = (
                qa.saccade_peak_velocities_deg_s
                if degree_pairs
                else getattr(qa, "saccade_peak_velocities", ())
            )
            if amplitudes and velocities:
                sac_points = [[float(a), float(v)] for a, v in zip(amplitudes, velocities)]
                # The unit always describes the series chosen above.
                amplitude_unit = (
                    "deg" if degree_pairs else getattr(qa, "saccade_amplitude_unit", None)
                )
                velocity_unit = (
                    "deg/s" if degree_pairs else getattr(qa, "saccade_peak_velocity_unit", None)
                )
        self._scatter_points = sac_points
        # The fit is the expensive part; event refreshes reuse it for one QA object.
        cache_key = (id(qa), len(sac_points)) if qa is not None else None
        if cache_key is None or cache_key != self._main_sequence_key:
            self._main_sequence_chart = main_sequence(sac_points, amplitude_unit, velocity_unit)
            self._main_sequence_key = cache_key

        self._timeline_lanes = self._build_timeline_lanes(fix_blocks, blk_blocks, sac_blocks)
        self.resultsChanged.emit()
        self.timelineChanged.emit()
        self._refresh_video_overlays()

    @staticmethod
    def _event_bounds_s(event: Any) -> tuple[float, float] | None:
        """Read event bounds from the Bridge DTO (ms) or supported alternates."""
        for start_key, end_key, scale in (
            ("start_time_ms", "end_time_ms", 1_000.0),
            ("start_time_us", "end_time_us", 1_000_000.0),
            ("start_s", "end_s", 1.0),
        ):
            start, end = _val(event, start_key), _val(event, end_key)
            if start is None or end is None:
                continue
            start_s, end_s = float(start) / scale, float(end) / scale
            if math.isfinite(start_s) and math.isfinite(end_s) and end_s >= start_s:
                return start_s, end_s
            return None
        return None

    @staticmethod
    def _build_timeline_lanes(
        fixations: list[list[float]],
        blinks: list[list[float]],
        saccades: list[list[float]],
    ) -> list[dict[str, Any]]:
        """Keep the three event lanes visible even before a source has data."""
        return [
            {"name": QCoreApplication.translate("EventsViewModel", "Fixation"), "color": _LIGHT["data-fixation"], "blocks": fixations},
            {"name": QCoreApplication.translate("EventsViewModel", "Blink"), "color": _LIGHT["data-blink"], "blocks": blinks},
            {"name": QCoreApplication.translate("EventsViewModel", "Saccade"), "color": _LIGHT["data-saccade"], "blocks": saccades},
        ]

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == GUARD_SELECT_RECORDS:
            return self.tr("Check the recordings to analyze"), super()._guard_text(key)[1]
        return super()._guard_text(key)

    @Property("QVariantList", notify=recordingsChanged)
    def recordings(self) -> list[dict[str, Any]]:
        return self._recordings

    @Property(int, notify=recordingsChanged)
    def selectedRecordingIndex(self) -> int:
        return self._selected_recording_index

    @Property("QVariantList", notify=recordingsChanged)
    def checkedIndexes(self) -> list[int]:
        return self._checked_indexes

    @Property(bool, notify=playbackChanged)
    def playing(self) -> bool:
        return self._playback_state == PlaybackState.PLAYING

    @Property(bool, notify=playbackChanged)
    def canPlay(self) -> bool:
        return self._playback_state not in {
            PlaybackState.EMPTY,
            PlaybackState.ERROR,
            PlaybackState.LOADING,
            PlaybackState.SEEKING,
        }

    @Property(int, notify=playbackChanged)
    def speedIndex(self) -> int:
        rates = (0.5, 1.0, 2.0)
        return min(range(len(rates)), key=lambda i: abs(self._playback_rate - rates[i]))

    @Property(int, notify=frameChanged)
    def currentFrame(self) -> int:
        return self._current_frame

    @Property(float, notify=frameChanged)
    def currentTimeSeconds(self) -> float:
        return self._current_time_s

    @Property(float, notify=frameChanged)
    def durationSeconds(self) -> float:
        return self._duration_s

    @Property("QVariantList", notify=runsChanged)
    def visualEventRunOptions(self) -> list[dict[str, str]]:
        options = [vendor_events_option(NATIVE_EVENT_RUN_ID)]
        for run in self._visual_event_runs():
            if not self._is_selectable_local_run(run):
                continue
            options.append(
                event_run_option(
                    str(_val(run, "event_run_id") or ""),
                    algorithm=str(_val(run, "algorithm_id") or "event"),
                    created_at_utc=_val(run, "created_at_utc") or "",
                    label=str(_val(run, "label") or ""),
                    total_events=int(_val(run, "total_events") or 0),
                )
            )
        return options

    @Property(str, notify=runsChanged)
    def selectedVisualRunId(self) -> str:
        return self._visual_event_run_id or ""

    @Property(int, notify=configChanged)
    def sourceModeIndex(self) -> int:
        return self._source_mode_index

    @Property("QVariantList", notify=configChanged)
    def detectorOptions(self) -> list[dict[str, str]]:
        if not self._detectors:
            return [
                {"value": "ivt_angular", "text": self.tr("3D Angular Velocity I-VT")},
            ]
        return [
            {
                "value": self._detector_id(d),
                "text": str(_val(d, "display_name") or self._detector_id(d)),
            }
            for d in self._recompute_detectors()
        ]

    @Property(str, notify=configChanged)
    def selectedDetectorId(self) -> str:
        return self._selected_detector_id

    @Property(float, notify=configChanged)
    def velocityThreshold(self) -> float:
        return self._velocity_thresholds.get(
            self._selected_detector_id, self._velocity_parameter()[2]
        )

    @Property(str, notify=configChanged)
    def velocityUnit(self) -> str:
        return self._velocity_parameter()[1]

    @Property(float, notify=configChanged)
    def velocityMinimum(self) -> float:
        return _VELOCITY_RANGE[0]

    @Property(float, notify=configChanged)
    def velocityMaximum(self) -> float:
        return _VELOCITY_RANGE[1]

    @Property(float, notify=configChanged)
    def velocityStep(self) -> float:
        return _VELOCITY_RANGE[2]

    @Property(float, notify=configChanged)
    def minFixationMs(self) -> float:
        return self._min_fixation_ms

    @Property("QVariantList", notify=timelineChanged)
    def timelineLanes(self) -> list[dict[str, Any]]:
        return self._timeline_lanes

    @Property(QObject, constant=True)
    def timelineLaneSet(self) -> QObject:
        """The lanes as a Python object for the Timeline (no QML conversion)."""
        return self._timeline_lane_set

    def _publish_timeline_lanes(self) -> None:
        self._timeline_lane_set.set_lanes(self._timeline_lanes)

    @Property(int, notify=resultsChanged)
    def fixationCount(self) -> int:
        return self._fixation_count

    @Property(int, notify=resultsChanged)
    def saccadeCount(self) -> int:
        return self._saccade_count

    @Property(int, notify=resultsChanged)
    def blinkCount(self) -> int:
        return self._blink_count

    @Property(int, notify=resultsChanged)
    def medianFixMs(self) -> int:
        return self._median_fix_ms

    @Property(int, notify=resultsChanged)
    def meanFixMs(self) -> int:
        return self._mean_fix_ms

    @Property("QVariantList", notify=resultsChanged)
    def histBins(self) -> list[float]:
        return self._hist_bins

    @Property("QVariantList", notify=resultsChanged)
    def scatterPoints(self) -> list[list[float]]:
        return self._scatter_points

    @Property("QVariantMap", notify=resultsChanged)
    def fixationChart(self) -> dict[str, Any]:
        return self._fixation_chart

    @Property("QVariantMap", notify=resultsChanged)
    def mainSequenceChart(self) -> dict[str, Any]:
        return self._main_sequence_chart

    @Property(bool, notify=overlayChanged)
    def showGaze(self) -> bool:
        return self._show_gaze

    @Property(bool, notify=overlayChanged)
    def showGazeTrail(self) -> bool:
        return self._show_gaze_trail

    @Property(str, notify=overlayChanged)
    def overlayLabel(self) -> str:
        return self._overlay_label

    @Property(str, notify=overlayChanged)
    def overlayMeta(self) -> str:
        return self._overlay_meta

    @Property(bool, notify=taskChanged)
    def taskRunning(self) -> bool:
        return self._task_running

    @Property(float, notify=taskChanged)
    def taskProgress(self) -> float:
        return self._task_progress

    @Property(bool, notify=taskChanged)
    def taskCancelling(self) -> bool:
        return self._task_state == "cancelling"

    @Property(str, notify=taskChanged)
    def taskStatusText(self) -> str:
        return {
            "running": self.tr("Running…"),
            "cancelling": self.tr("Cancelling…"),
            "succeeded": self.tr("Done"),
            "issues": self.tr("Completed with issues"),
            "failed": self.tr("Failed"),
            "cancelled": self.tr("Cancelled"),
        }.get(self._task_state, self.tr("Ready"))

    @Property(str, notify=taskChanged)
    def taskTone(self) -> str:
        """Badge colour of the task state."""
        return {
            "running": "info",
            "cancelling": "info",
            "succeeded": "success",
            "issues": "warning",
            "failed": "danger",
        }.get(self._task_state, "neutral")

    @Property("QVariantList", notify=configChanged)
    def preprocessingStages(self) -> list[dict[str, Any]]:
        return [self._build_preprocessing_stage(stage) for stage in PREPROCESSING_STAGES]

    @Property(str, notify=configChanged)
    def preprocessingSummary(self) -> str:
        return self._preprocessing_summary_text()

    @Property(str, notify=resultsChanged)
    def preprocessingResult(self) -> str:
        """What preprocessing did to the samples behind the shown result."""
        counts = getattr(self._qa_summary, "preprocessing_counts", None)
        if not counts:
            return ""
        parts = [self.tr("Removed {count}").format(count=f"{counts.get('excluded', 0):,}")]
        if "smoothed" in counts:
            parts.append(self.tr("smoothed {count}").format(count=f"{counts['smoothed']:,}"))
        parts.append(self.tr("filled {count}").format(count=f"{counts.get('interpolated', 0):,}"))
        return self.tr("Samples: {details}").format(details=self.tr(", ").join(parts))

    @Property(bool, notify=configChanged)
    def preprocessingEditable(self) -> bool:
        return bool(self._preprocessing_methods)

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def activateRecording(self, index: int) -> None:
        if 0 <= index < len(self._recordings):
            rec_id = self._recordings[index]["id"]
            self.select_recording(rec_id)
            self.scene_recording_selected.emit(rec_id)
            if self._project_id and self._visual_event_run_id:
                self.qa_requested.emit(self._project_id, rec_id, self._visual_event_run_id)

    @Slot("QVariantList")
    def setCheckedIndexes(self, indexes: list[int]) -> None:
        self._checked_indexes = [int(i) for i in (indexes or ())]
        self._checked_recording_ids = {
            self._recordings[i]["id"]
            for i in self._checked_indexes
            if 0 <= i < len(self._recordings)
        }
        self._sync_checked_indexes()
        if self._checked_recording_ids:
            self._set_selection_hint(False)
        self.recordingsChanged.emit()

    @Slot()
    def togglePlayPause(self) -> None:
        if self._playback_state == PlaybackState.PLAYING:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    @Slot(int)
    def stepFrames(self, delta: int) -> None:
        self.step_frames_requested.emit(int(delta))

    @Slot(float)
    def seekSeconds(self, seconds: float) -> None:
        frame = int(round(max(0.0, seconds) * max(1.0, self._fps)))
        if self._total_frames > 0:
            frame = min(frame, self._total_frames - 1)
        self.seek_frame_requested.emit(frame)

    @Slot(float)
    def setPlaybackRate(self, rate: float) -> None:
        self._playback_rate = float(rate)
        self.playbackChanged.emit()
        self.playback_rate_changed.emit(self._playback_rate)

    @Slot(str)
    def selectVisualRun(self, run_id: str) -> None:
        self._visual_event_run_id = str(run_id or "")
        self.runsChanged.emit()
        self.visual_event_run_changed.emit()
        rec_id = self._visual_recording_id or self._current_recording_id or ""
        if rec_id and self._visual_event_run_id:
            self._visual_source_preferences[rec_id] = self._visual_event_run_id
        if self._project_id and rec_id and self._visual_event_run_id:
            self.event_overlay_requested.emit(self._project_id, rec_id, self._visual_event_run_id)
            self.qa_requested.emit(self._project_id, rec_id, self._visual_event_run_id)

    @Slot(int)
    def setSourceModeIndex(self, index: int) -> None:
        self._source_mode_index = int(index)
        self._settings_changed()

    @Slot(str)
    def selectDetector(self, detector_id: str) -> None:
        self._selected_detector_id = str(detector_id or _DEFAULT_DETECTOR_ID)
        self._settings_changed()

    @Slot(float)
    def setVelocityThreshold(self, value: float) -> None:
        self._velocity_thresholds[self._selected_detector_id] = float(value)
        self._settings_changed()

    @Slot(float)
    def setMinFixationMs(self, value: float) -> None:
        self._min_fixation_ms = float(value)
        self._settings_changed()

    @Slot(str, bool)
    def setPreprocessingEnabled(self, stage: str, enabled: bool) -> None:
        if stage not in _PREPROCESSING_ENABLED_FIELDS or not self._preprocessing_editable_stage(stage):
            return
        self.commitPreprocessingParam()
        if enabled:
            _, method_id = self._stage_state(stage)
            method = self._preprocessing_method(stage, method_id)
            if method is not None and not bool(_val(method, "available", True)):
                reason = str(_val(method, "unavailable_reason") or self.tr("not available"))
                self._reject_preprocessing(
                    self.tr("{value} method '{method_id}' is {reason}.").format(value=self.tr(_PREPROCESSING_TITLES[stage]), method_id=method_id, reason=reason)
                )
                return
        field_name = _PREPROCESSING_ENABLED_FIELDS[stage]
        self._apply_preprocessing(replace(self._preprocessing_config, **{field_name: bool(enabled)}))

    @Slot(str, bool)
    def setPreprocessingOption(self, name: str, checked: bool) -> None:
        """Switch one extra exclusion of the validity stage on or off."""
        if name in _EXCLUSION_OPTIONS and self._preprocessing_editable_stage("validity"):
            self.commitPreprocessingParam()
            self._apply_preprocessing(replace(self._preprocessing_config, **{name: bool(checked)}))

    @Slot(str, str)
    def setPreprocessingMethod(self, stage: str, method_id: str) -> None:
        if not self._preprocessing_editable_stage(stage):
            return
        self.commitPreprocessingParam()
        title = self.tr(_PREPROCESSING_TITLES[stage])
        method = self._preprocessing_method(stage, str(method_id or ""))
        if method is None:
            self._reject_preprocessing(self.tr("Unknown {value} method '{method_id}'.").format(value=title.lower(), method_id=method_id))
            return
        if not bool(_val(method, "available", True)):
            reason = str(_val(method, "unavailable_reason") or self.tr("not available"))
            self._reject_preprocessing(self.tr("{value} is {reason}; keeping the previous method.").format(value=_val(method, 'display_name') or method_id, reason=reason))
            return

        config = self._preprocessing_config
        method_field = _PREPROCESSING_METHOD_FIELDS[stage]
        if stage == "validity":
            config = replace(config, **{method_field: str(method_id)})
        else:
            # Carry over values the new method shares with the old one (e.g. window/gap).
            # A different default means the value has another purpose, so it starts fresh;
            # parameters that the new method does not declare are dropped.
            old_defaults = {
                str(_val(p, "name") or ""): _val(p, "default")
                for p in self._stage_parameters(stage)
            }
            carried: dict[str, Any] = {}
            for p in _val(method, "parameters") or ():
                name = str(_val(p, "name") or "")
                default = _val(p, "default")
                shared = name in old_defaults and old_defaults[name] == default
                value = self._effective_param_value(stage, p) if shared else default
                if value is not None and name:
                    carried[name] = _coerce_param(str(_val(p, "kind") or "float"), value)
            params_field = "smoothing_params" if stage == "smoothing" else "interpolation_params"
            config = replace(config, **{method_field: str(method_id), params_field: carried})
        self._apply_preprocessing(_sync_legacy_preprocessing_fields(config), replaced=(stage,))

    @Slot(str, str, str)
    def draftPreprocessingParam(self, stage: str, name: str, text: str) -> None:
        """Remember typed text, so it also counts when a button is clicked right away."""
        if self._param_draft is not None and self._param_draft[:2] != (stage, name):
            self.commitPreprocessingParam()
        self._param_draft = (stage, name, str(text))

    @Slot()
    def commitPreprocessingParam(self) -> None:
        """Apply the typed text, if any."""
        if self._param_draft is None:
            return
        stage, name, raw = self._param_draft
        self._param_draft = None
        text = raw.strip()
        current = next(
            (p for p in self._build_preprocessing_stage(stage)["params"] if p["name"] == name),
            None,
        )
        if current is None:
            return
        if not text and current["value"] is None and not current["required"]:
            return
        try:
            number = float(text)
        except ValueError:
            number = math.nan
        self._set_preprocessing_param(stage, name, number, raw)

    @Slot(str, str, float)
    def setPreprocessingParam(self, stage: str, name: str, value: float) -> None:
        self.commitPreprocessingParam()
        self._set_preprocessing_param(stage, name, value, "" if value is None else _format_number(value))

    def _set_preprocessing_param(self, stage: str, name: str, value: float, text: str) -> None:
        if not self._preprocessing_editable_stage(stage):
            return
        _, method_id = self._stage_state(stage)
        method = self._preprocessing_method(stage, method_id)
        if method is None and stage != "validity":
            self._reject_preprocessing(self.tr("Select a {value} method first.").format(value=self.tr(_PREPROCESSING_TITLES[stage]).lower()))
            return
        param = next(
            (p for p in self._stage_parameters(stage) if str(_val(p, "name") or "") == name),
            None,
        )
        if param is None:
            self._reject_preprocessing(self.tr("'{name}' is not a parameter of the selected method.").format(name=name))
            return
        label = str(_val(param, "label") or name)
        kind = str(_val(param, "kind") or "float")
        number = float(value) if value is not None else math.nan
        if not math.isfinite(number):
            self._reject_preprocessing(self.tr("{label} must be a number.").format(label=label), (stage, name), text)
            return
        if kind == "int":
            if not number.is_integer():
                self._reject_preprocessing(self.tr("{label} must be a whole number.").format(label=label), (stage, name), text)
                return
            number = int(number)
        minimum = _val(param, "minimum")
        maximum = _val(param, "maximum")
        if minimum is not None and number < float(minimum):
            self._reject_preprocessing(self.tr("{label} must be at least {minimum}.").format(label=label, minimum=_format_number(minimum)), (stage, name), text)
            return
        if maximum is not None and number > float(maximum):
            self._reject_preprocessing(self.tr("{label} must be at most {maximum}.").format(label=label, maximum=_format_number(maximum)), (stage, name), text)
            return

        if stage == "validity":
            self._apply_preprocessing(
                replace(self._preprocessing_config, **{name: number}), param=(stage, name)
            )
            return
        params_field = "smoothing_params" if stage == "smoothing" else "interpolation_params"
        params = dict(self._stage_param_values(stage))
        params[name] = number
        config = replace(self._preprocessing_config, **{params_field: params})
        self._apply_preprocessing(
            _sync_legacy_preprocessing_fields(config), param=(stage, name)
        )

    @Slot()
    def toggleGaze(self) -> None:
        self._show_gaze = not self._show_gaze
        self._refresh_video_overlays()

    @Slot()
    def toggleGazeTrail(self) -> None:
        self._show_gaze_trail = not self._show_gaze_trail
        self._refresh_video_overlays()

    @Slot()
    def runDetection(self) -> None:
        if self._task_running:
            if self._active_task_id and not self.taskCancelling:
                self.cancel_requested.emit(self._active_task_id)
            return
        self.commitPreprocessingParam()
        if self._param_error_applies():
            # Never run with the old value while the page shows a refused one.
            self._set_source_error("settings", self._param_error[2])
            return
        # Only checked recordings run; the highlighted row is just the preview.
        selected_ids = sorted(self._checked_recording_ids)
        if not selected_ids:
            self._set_selection_hint(bool(self._recordings))
            return
        source_mode = (
            EventSourceMode.DEVICE_NATIVE
            if self._source_mode_index == 0
            else EventSourceMode.RECOMPUTE
        )
        if source_mode == EventSourceMode.DEVICE_NATIVE:
            detector_id = next(
                (self._detector_id(d) for d in self._detectors if self._is_native_detector(d)),
                "vendor",
            )
            params: dict[str, Any] = {}
        else:
            detector_id = self._selected_detector_id
            params = {
                self._velocity_parameter()[0]: self.velocityThreshold,
                "min_fixation_duration_ms": self._min_fixation_ms,
            }
        cmd = EventExtractionCommand(
            project_id=self._project_id,
            recording_id=selected_ids[0],
            source_mode=source_mode,
            detector_id=detector_id,
            parameters=params,
            preprocessing_config=self._preprocessing_config,
            processing_scope=ProcessingScope(
                mode=ProcessingScopeMode.SELECTED,
                recording_ids=tuple(selected_ids),
            ),
        )
        # Drop the previous run's message and state; a new failure is reported after this.
        self._clear_errors(("settings", "run"))
        self._clear_task()
        self.pipeline_requested.emit(cmd)

    @Slot()
    def continueToSync(self) -> None:
        self.continue_to_preview_requested.emit()

    @Slot()
    def manageVersions(self) -> None:
        """Open the data panel on this recording's event detection runs."""
        request_data_manager(self._visual_recording_id or self._current_recording_id or "", ("event_run",))
