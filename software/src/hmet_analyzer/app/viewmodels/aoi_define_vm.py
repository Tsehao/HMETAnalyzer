"""View-model for the QML AOI Define page (Q5.3)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from enum import StrEnum
from math import isfinite
import time
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from hmet_analyzer.app.analysis_source_display import (
    analysis_source_option,
    event_run_option,
    vendor_events_option,
)
from hmet_analyzer.app.run_progress_text import (
    RemainingTimeEstimator,
    parse_progress,
    progress_summary,
)
from hmet_analyzer.app.theme.palette import cool_categorical, cool_tone
from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.viewmodels._base import GUARD_SELECT_RECORDS, PageViewModel
from hmet_analyzer.app.viewmodels._data_manager import request_data_manager
from hmet_analyzer.app.viewmodels.photo_model_flow import (
    MAPPING_REASONS,
    REASON_CANCELLED,
    REASON_CONFIRMED,
    REASON_DISCARDED,
    REASON_FAILED,
    REASON_PREVIEWED,
    REASON_RUN,
    REASON_TRAINED,
    is_photo_yolo_aoi,
    photo_count_of,
    photo_yolo_scope,
    preview_recording_id,
    skip_is_offered,
    training_reason,
    whole_minutes,
)
from hmet_analyzer.app.viewmodels.recording_list_model import build_recording_rows
from hmet_analyzer.app.viewmodels.timeline_model import LaneSet, build_event_lanes
from hmet_analyzer.app.viewmodels.derived_cache import gaze_index
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.dto.aoi import (
    AoiCompositeMappingSettingsView,
    WeightedMappingV3SettingsView,
)
from hmet_analyzer.application.services.hardware_profile_service import (
    describe_slow_run_warning,
)

# Coverage selector order (25 % / 50 % / 100 % of candidate frames), matching
# the backend names: slow = 0.25, medium = 0.5, fast = 1.0.
_COVERAGE_MODES = ("slow", "medium", "fast")
from hmet_analyzer.application.dto.sync_preview import PlaybackState
from PySide6.QtCore import QCoreApplication, QUrl


class MappingAvailabilityState(StrEnum):
    """Lifecycle of the persisted mapping registry used by Review gates."""

    LOADING = "LOADING"
    READY = "READY"
    NO_MAPPING = "NO_MAPPING"
    ERROR = "ERROR"


_COMPLETED_RUN_STATES = frozenset({"completed", "succeeded", "success"})
_GAZE_MATCH_WINDOW_MS = 60.0
_GAZE_TRAIL_MS = 500.0
_GAZE_TRAIL_POINTS = 24


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _error_text(error: Any) -> str:
    return str(getattr(error, "message", error) or "")


def _run_id(run: Any) -> str:
    return str(_val(run, "event_run_id") or _val(run, "run_id") or _val(run, "id") or "").strip()


def _is_usable_local_run(run: Any) -> bool:
    run_id = _run_id(run)
    if not run_id or run_id == NATIVE_EVENT_RUN_ID or run_id.startswith("sync:"):
        return False
    if str(_val(run, "algorithm_id") or "").casefold() in {"vendor", "vendor_events"}:
        return False
    return str(_val(run, "status") or "completed").casefold() in _COMPLETED_RUN_STATES


def _aoi_kind_tag(aoi: Any) -> str:
    if _val(aoi, "semantic_binding") is not None or _val(aoi, "semantic_label"):
        return "YOLO"
    kind = str(_val(aoi, "source_kind") or _val(aoi, "kind") or _val(aoi, "method") or "").lower()
    if "yolo" in kind:
        return QCoreApplication.translate("AoiDefineViewModel", "Pretrained YOLO") if "pre" in kind else QCoreApplication.translate("AoiDefineViewModel", "Custom YOLO")
    references = tuple(_val(aoi, "references") or ())
    source_type = str(_val(references[0], "source_type") or "").upper() if references else ""
    if "PHOTO" in source_type or "IMAGE" in source_type or "UPLOAD" in source_type:
        return QCoreApplication.translate("AoiDefineViewModel", "Photo")
    return QCoreApplication.translate("AoiDefineViewModel", "Frame") if source_type else QCoreApplication.translate("AoiDefineViewModel", "Similarity")


# Turns the Photo button on the AOI page on or off.
_PHOTO_AOI_AVAILABLE = True


class AoiDefineViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``AOIPage``'s contract."""

    hold_notifies_when_hidden = True

    # --- Original AOIPage signals (36) ---
    save_requested = Signal(object)
    vision_save_requested = Signal(object)
    reference_upload_requested = Signal()
    matching_requested = Signal()
    event_source_selected = Signal(str, str, str)
    review_requested = Signal()
    new_aoi_requested = Signal()
    semantic_save_requested = Signal(object)
    new_frame_aoi_requested = Signal()
    new_photo_aoi_requested = Signal()
    # Photo-model check before mapping (requests go to PhotoModelController through the page coordinator).
    photo_status_requested = Signal(object)  # AOI ids in scope
    photo_train_requested = Signal(bool, object)  # assume_no_overlap, AOI ids in scope
    photo_preview_requested = Signal(str, object)  # pending revision id, AOI ids in scope
    photo_confirm_requested = Signal(str, object)  # revision id, AOI ids in scope
    photo_discard_requested = Signal(str, object)  # revision id, AOI ids in scope
    photo_cancel_requested = Signal()
    photoModelChanged = Signal()
    photoImagesChanged = Signal()
    new_semantic_aoi_requested = Signal()
    edit_semantic_aoi_requested = Signal(object)
    cancel_new_frame_aoi_requested = Signal()
    recording_selected = Signal(str)
    analysis_source_changed = Signal(str, str)
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    playback_rate_changed = Signal(float)
    sam_point_requested = Signal(float, float)
    undo_point_requested = Signal()
    clear_points_requested = Signal()
    save_aoi_requested = Signal(object)
    tracking_anchor_requested = Signal(str, int, str)
    define_tracking_anchor_requested = Signal(str, str)
    sam_cancel_requested = Signal()
    mode_changed = Signal(str)
    aoi_selected = Signal(str)
    edit_group_requested = Signal(str, str)
    edit_scope_requested = Signal(str, str)
    create_override_requested = Signal(str)
    delete_override_requested = Signal(str)
    create_group_requested = Signal(str)
    delete_aoi_requested = Signal(str)
    track_full_video_requested = Signal()

    # --- Deep-access replacement signal (§4.3) ---
    open_run_monitor_requested = Signal()
    aoi_save_dialog_requested = Signal()

    # --- QML notify signals ---
    recordingsChanged = Signal()
    aoisChanged = Signal()
    playbackChanged = Signal()
    frameChanged = Signal()
    runsChanged = Signal()
    settingsChanged = Signal()
    overlayChanged = Signal()
    timelineChanged = Signal()
    mappingStateChanged = Signal()
    samStateChanged = Signal()
    capabilityChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._video_item: Any = None
        self._project_id = ""
        self._project_name = ""
        self._library_asset_root = ""
        self._page6_current_recording_id = ""
        self._selected_recording_index = -1
        self._recordings: list[dict[str, Any]] = []
        self._base_recording_meta: dict[str, tuple[str, str]] = {}
        self._stage_summary_by_recording: dict[str, dict[str, Any]] = {}
        self._choice_flags_by_recording: dict[str, dict[str, bool]] = {}
        self._published_recording_ids: set[str] = set()
        self._checked_indexes: list[int] = []
        self._checked_recording_ids: set[str] = set()

        self._aois: tuple[Any, ...] = ()
        self._aoi_rows: list[dict[str, Any]] = []
        self._selected_aoi_id = ""

        self._analysis_sources_by_recording: dict[str, tuple[Any, ...]] = {}
        self._selected_source_by_recording: dict[str, str] = {}
        self._event_run_by_recording: dict[str, str] = {}
        self._event_run_options_by_recording: dict[str, tuple[Any, ...]] = {}
        self._mapping_runs_by_recording: dict[str, tuple[Any, ...]] = {}
        self._external_videos_by_recording: dict[str, Any] = {}

        self._source: Any = None
        self._frame_timeline: Any = None
        self._total_frames = 0
        self._fps = 30.0
        self._duration_s = 0.0
        self._current_frame = 0
        self._current_time_s = 0.0
        self._playback_state = PlaybackState.EMPTY
        self._playback_rate = 1.0

        self._coverage_mode = "slow"  # one of _COVERAGE_MODES
        self._spatial_shortlist_max = 4
        self._matched_score_min = 0.60
        self._matched_margin_min = 0.06
        self._v3_settings_touched = False

        self._show_gaze = True
        self._show_gaze_trail = False
        self._show_masks = True
        self._overlay_label = ""
        self._overlay_meta = ""
        self._mapping_running = False
        # True between the Run click and the controller's "started" reply.
        self._mapping_preparing = False
        self._mapping_progress = 0.0
        self._mapping_started_at: float | None = None
        self._mapping_eta = RemainingTimeEstimator()
        # Text shown by the last failed automatic input check, so a later
        # successful check can clear it without hiding other errors.
        self._preflight_error = ""
        self._mapping_percent_text = ""
        self._mapping_availability: Any = None

        self._timeline_events: tuple[Any, ...] = ()
        self._timeline_lanes: list[dict[str, Any]] = []
        self._timeline_lane_set = LaneSet(self)
        self.timelineChanged.connect(self._publish_timeline_lanes)

        self._editor_state_name = ""
        self._candidate: Any = None
        # Clicks sent to SAM2 but not yet echoed back in a candidate, so the
        # dot appears at once instead of after segmentation.
        self._pending_points: list[tuple[float, float]] = []
        self._candidate_mask_image: Any = None
        self._last_overlays: dict[str, Any] = {}
        self._resolution: Any = None
        self._frame_time_ms: float | None = None
        self._frame_index: int | None = None
        self._raw_events: tuple[Any, ...] = ()
        self._raw_gaze: tuple[Any, ...] = ()
        self._overlay_source_id = "original_scene"
        # Synced gaze that needs manual review, as lane blocks (seconds), for one source.
        self._review_blocks_source = ""
        self._review_blocks: list[list[float]] = []
        self._overlay_gaze: tuple[Any, ...] = ()
        self._overlay_events: tuple[Any, ...] = ()
        self._pending_source_overlay: tuple[str, Any, Any] | None = None
        self._gaze_samples: tuple[Any, ...] = ()
        self._gaze_timestamps: list[float] = []
        self._gaze_by_action_frame: dict[int, Any] = {}
        self._mapping_status_text = ""
        # Recordings of the run in flight, and of the last run that completed
        # (the button then offers "Map again" and a Review shortcut).
        self._mapping_run_ids: frozenset[str] = frozenset()
        self._mapping_done_ids: frozenset[str] | None = None

        # Adaptive hardware capability state
        self._adaptive_profile: Any = None
        self._adaptive_tier = "full"
        self._frame_aoi_deemphasized = False
        self._pending_slow_action = ""
        self._slow_warning_open = False
        self._slow_warning_title = ""
        self._slow_warning_message = ""
        self._slow_warning_show_yolo = False
        self._pipeline_badge_text = ""
        self._init_photo_flow()

    @Slot(QObject)
    def attach_video_item(self, item: QObject | None) -> None:
        self._video_item = item
        self._apply_video_overlays()

    @property
    def library(self) -> AoiDefineViewModel:
        """Bridge compatibility: AOI scope flows read ``_aois`` and ``_resolution``."""
        return self

    # ------------------------------------------------------------------
    # Contract methods (56+ called methods on AOIPage)
    # ------------------------------------------------------------------
    def resizeEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def showEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def hideEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def eventFilter(self, *_args: Any) -> bool:  # noqa: N802
        return False

    def enable_deferred_projection(self, _enabled: bool) -> None:
        pass

    def flush_deferred_projection(self) -> None:
        pass

    def set_inline_mapping_progress_visible(self, _visible: bool) -> None:
        pass

    def set_mapping_availability_state(self, state: Any, *_args: Any) -> None:
        self._mapping_availability = state
        self.mappingStateChanged.emit()

    def mapping_availability_state(self) -> Any:
        return self._mapping_availability

    def mapping_v3_settings(self) -> WeightedMappingV3SettingsView:
        return WeightedMappingV3SettingsView(
            config_overrides={
                "coverage_mode": self._coverage_mode,
                "spatial_shortlist_max_per_frame": int(self._spatial_shortlist_max),
                "matched_score_minimum": float(self._matched_score_min),
                "matched_margin_minimum": float(self._matched_margin_min),
            }
        )

    def mapping_plan_settings(self) -> AoiCompositeMappingSettingsView:
        """Composite execution settings for the Run button (as the Widgets page sent).

        The composite config rejects V3-only fields, so the shortlist and score
        controls map onto its candidate limit and reference/custom thresholds.
        """
        return AoiCompositeMappingSettingsView(
            coverage_mode=self._coverage_mode,
            candidate_limit=int(self._spatial_shortlist_max),
            reference_min_score=float(self._matched_score_min),
            reference_lead_margin=float(self._matched_margin_min),
        )

    def set_mapping_v3_defaults(
        self,
        *,
        coverage_mode: str,
        spatial_shortlist_max_per_frame: int,
        matched_score_minimum: float,
        matched_margin_minimum: float,
    ) -> None:
        self._coverage_mode = str(coverage_mode or "slow")
        self._spatial_shortlist_max = int(spatial_shortlist_max_per_frame)
        self._matched_score_min = float(matched_score_minimum)
        self._matched_margin_min = float(matched_margin_minimum)
        self.settingsChanged.emit()

    def install_mapping_v3_touch_guard(self) -> None:
        self._v3_settings_touched = False

    def has_mapping_v3_operator_edits(self) -> bool:
        return self._v3_settings_touched

    def set_mapping_preflight_started(self) -> None:
        self.set_busy(True)

    def set_mapping_preflight_result(self, *_args: Any) -> None:
        self.set_busy(False)
        if self._preflight_error and self._error == self._preflight_error:
            self.set_error("")
        self._preflight_error = ""

    def set_mapping_preflight_error(self, message: Any = None) -> None:
        self.set_busy(False)
        if message:
            self._preflight_error = _error_text(message)
            self.set_error(self._preflight_error)

    def set_mapping_plan_preflight(self, *_args: Any) -> None:
        pass

    def mapping_aoi_ids(self, recording_id: str | None = None) -> tuple[str, ...]:
        return tuple(
            str(_val(a, "aoi_id") or _val(a, "id") or "")
            for a in self._aois
            if (_val(a, "aoi_id") or _val(a, "id")) and _val(a, "enabled", True) is not False
        )

    def enabled_mapping_aoi_ids(self, recording_id: str | None = None) -> tuple[str, ...]:
        return self.mapping_aoi_ids(recording_id)

    def fixation_event_run_id(self) -> str | None:
        return self._event_run_by_recording.get(self._page6_current_recording_id)

    def set_event_run_options_for_recording(
        self,
        project_id: str,
        recording_id: str,
        options: Iterable[Any],
        selected_run_id: str | None = None,
    ) -> None:
        known_project = str(self._project_id or "").strip()
        if known_project and str(project_id or "").strip() != known_project:
            return
        rec_id = str(recording_id or "")
        runs = tuple(options or ())
        self._event_run_options_by_recording[rec_id] = runs
        previous = self._event_run_by_recording.get(rec_id)
        selected = str(selected_run_id or "").strip() or self._default_event_run(rec_id, runs)
        self._event_run_by_recording[rec_id] = selected
        if self._recordings:
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()
        self.runsChanged.emit()
        if rec_id == self._page6_current_recording_id and selected != previous:
            self._emit_event_source(rec_id, selected)

    def _default_event_run(self, recording_id: str, runs: tuple[Any, ...]) -> str:
        """Remembered source first, then the newest local run, then native events."""
        remembered = self._event_run_by_recording.get(recording_id)
        if remembered:
            return str(remembered)
        for run in reversed(runs):
            if _is_usable_local_run(run):
                return _run_id(run)
        return NATIVE_EVENT_RUN_ID

    def _emit_event_source(self, recording_id: str, run_id: str) -> None:
        kind = "device_native" if run_id == NATIVE_EVENT_RUN_ID else "event_run"
        self.event_source_selected.emit(str(recording_id), kind, str(run_id))

    def set_event_run_options(self, options: Iterable[Any], selected_run_id: str | None = None) -> None:
        self.set_event_run_options_for_recording(
            self._project_id, self._page6_current_recording_id, options, selected_run_id
        )

    def set_event_run_catalog_error(self, project_id: str, recording_id: str, error: Any = None) -> None:
        known_project = str(self._project_id or "").strip()
        if known_project and str(project_id or "").strip() != known_project:
            return
        if error and str(recording_id or "") == self._page6_current_recording_id:
            self.set_error(_error_text(error))

    def clear_event_run_catalog(self, recording_id: str | None = None) -> None:
        if recording_id is None:
            self._event_run_options_by_recording.clear()
        else:
            self._event_run_options_by_recording.pop(str(recording_id or ""), None)
        self.runsChanged.emit()

    def event_run_catalog_state(self) -> str:
        return "ready"

    def expected_events_context(self) -> tuple[str, str] | None:
        """Return ``(recording, run)`` while review events own the lanes."""
        recording_id = self._page6_current_recording_id
        if not recording_id or self._overlay_source_id.startswith("sync:"):
            return None
        return (recording_id, self._event_run_by_recording.get(recording_id, NATIVE_EVENT_RUN_ID))

    def set_event_run_context(
        self,
        _project_id: str | None = None,
        recording_id: str | None = None,
        event_run_id: str | None = None,
    ) -> None:
        """Mirror the Events page's source and reload lanes when it changed."""
        rec_id = str(recording_id or "")
        if not rec_id:
            return
        selected = str(event_run_id or "").strip() or NATIVE_EVENT_RUN_ID
        previous = self._event_run_by_recording.get(rec_id)
        self._event_run_by_recording[rec_id] = selected
        if self._recordings:
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()
        self.runsChanged.emit()
        if rec_id == self._page6_current_recording_id and selected != previous:
            self._emit_event_source(rec_id, selected)

    def show_aoi_definition(self) -> None:
        pass

    def set_aois(self, aois: Iterable[Any]) -> None:
        self._aois = tuple(aois or ())
        rows: list[dict[str, Any]] = []
        for idx, a in enumerate(self._aois):
            aoi_id = str(_val(a, "aoi_id") or _val(a, "id") or "")
            name = str(_val(a, "display_name") or _val(a, "name") or aoi_id)
            references = len(tuple(_val(a, "references") or ()))
            semantic = str(_val(a, "semantic_label") or "")
            fallback = semantic or (
                f"{references} reference{'s' if references != 1 else ''}" if references else self.tr("No reference")
            )
            tag = _aoi_kind_tag(a)
            subtitle = str(_val(a, "subtitle") or _val(a, "description") or fallback)
            if is_photo_yolo_aoi(a):
                tag = QCoreApplication.translate("AoiDefineViewModel", "Photo")
                if not str(_val(a, "subtitle") or _val(a, "description") or "").strip():
                    subtitle = QCoreApplication.translate(
                        "AoiDefineViewModel", "Photo YOLO · {n} photos"
                    ).format(n=photo_count_of(a))
            rows.append(
                {
                    "id": aoi_id,
                    "name": name,
                    "tag": tag,
                    "subtitle": subtitle,
                    "color": cool_tone(_val(a, "color_hex"), default=cool_categorical(idx)),
                }
            )
        self._aoi_rows = rows
        self.aoisChanged.emit()
        self.mappingStateChanged.emit()

    def set_events(self, events: Iterable[Any], **_kwargs: Any) -> None:
        self._raw_events = tuple(events or ())
        if not self._overlay_source_id.startswith("sync:"):
            self._timeline_events = self._raw_events
            self._rebuild_timeline()

    def set_gaze_samples(self, samples: Iterable[Any]) -> None:
        self._raw_gaze = tuple(samples or ())
        if not self._overlay_source_id.startswith("sync:"):
            self._set_visible_gaze(self._raw_gaze)

    def _set_visible_gaze(self, samples: tuple[Any, ...]) -> None:
        # Built once per sample tuple (usually already in the loader's worker)
        # and shared with the other AOI page; see derived_cache.
        index = gaze_index(samples)
        self._gaze_timestamps = index.timestamps
        self._gaze_samples = index.samples
        self._gaze_by_action_frame = index.by_action_frame
        self._refresh_gaze_overlays()

    @staticmethod
    def _sample_point(sample: Any) -> tuple[float, float, bool] | None:
        x, y = _val(sample, "x_px"), _val(sample, "y_px")
        if x is None or y is None:
            return None
        fx, fy = float(x), float(y)
        if not (isfinite(fx) and isfinite(fy)):
            return None
        valid = bool(_val(sample, "valid", True))
        if not valid and not _val(sample, "candidate_available", False):
            return None
        return (fx, fy, valid)

    def _refresh_gaze_overlays(self) -> None:
        overlays: dict[str, Any] = {}
        time_ms = self._frame_time_ms
        if time_ms is not None:
            nearest = None
            if self._overlay_source_id.startswith("sync:"):
                frame = int(self._frame_index or 0)
                # A single synced frame the frame sync map stepped over (gaze on both
                # sides) shows the previous frame's point instead of no gaze.
                nearest = self._gaze_by_action_frame.get(frame)
                if nearest is None and frame + 1 in self._gaze_by_action_frame:
                    nearest = self._gaze_by_action_frame.get(frame - 1)
            elif self._gaze_timestamps:
                index = bisect_left(self._gaze_timestamps, time_ms)
                candidates = [i for i in (index - 1, index) if 0 <= i < len(self._gaze_timestamps)]
                best = min(candidates, key=lambda i: abs(self._gaze_timestamps[i] - time_ms))
                if abs(self._gaze_timestamps[best] - time_ms) <= _GAZE_MATCH_WINDOW_MS:
                    nearest = self._gaze_samples[best]
            point = self._sample_point(nearest) if nearest is not None else None
            if self._show_gaze and point is not None:
                overlays["gaze"] = point
                if bool(_val(nearest, "manual_review_required", False)):
                    overlays["gaze_manual_review_required"] = True
            if self._show_gaze_trail and self._gaze_timestamps:
                start = bisect_left(self._gaze_timestamps, time_ms - _GAZE_TRAIL_MS)
                end = bisect_right(self._gaze_timestamps, time_ms)
                trail = [
                    trail_point
                    for trail_point in map(self._sample_point, self._gaze_samples[start:end])
                    if trail_point is not None
                ][-_GAZE_TRAIL_POINTS:]
                if trail:
                    overlays["gaze_trail"] = trail
        self._last_overlays = overlays
        self._apply_video_overlays()

    def set_analysis_source_overlay(
        self,
        source_id: str | None = None,
        gaze_samples: Iterable[Any] | None = None,
        events: Iterable[Any] | None = None,
    ) -> None:
        """Apply source-specific rows only after the matching video is loaded."""
        target = str(source_id or "original_scene")
        gaze = tuple(gaze_samples) if gaze_samples is not None else None
        event_rows = tuple(events) if events is not None else None
        current = str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene")
        if self._source is None or current != target:
            pending = self._pending_source_overlay
            if pending is not None and pending[0] == target:
                gaze = gaze if gaze is not None else pending[1]
                event_rows = event_rows if event_rows is not None else pending[2]
            self._pending_source_overlay = (target, gaze, event_rows)
            return
        self._pending_source_overlay = None
        self._apply_source_overlay(target, gaze, event_rows)

    def shows_source_gaze(self, source_id: str, samples: Any) -> bool:
        """Whether these exact samples are already on screen."""
        return self._overlay_source_id == source_id and self._overlay_gaze is samples

    def _apply_source_overlay(self, source_id: str, gaze: Any, events: Any) -> None:
        if source_id != self._overlay_source_id:
            self._overlay_gaze = ()
            self._overlay_events = ()
        self._overlay_source_id = source_id
        # The review lane belongs to one source; the rebuild below redraws it.
        if source_id.startswith("sync:"):
            if gaze is not None:
                self._overlay_gaze = gaze
            if events is not None:
                self._overlay_events = events
            self._set_visible_gaze(self._overlay_gaze)
            self._timeline_events = self._overlay_events
        else:
            self._set_visible_gaze(self._raw_gaze)
            self._timeline_events = self._raw_events
        self._rebuild_timeline()
        self.overlayChanged.emit()

    def set_library_asset_root(self, root: Any) -> None:
        self._library_asset_root = str(root or "")

    def set_mapping_runs_by_recording(self, mapping: Mapping[str, Iterable[Any]]) -> None:
        self._mapping_runs_by_recording = {str(k): tuple(v or ()) for k, v in (mapping or {}).items()}
        if any(self._mapping_runs_by_recording.values()) and self._mapping_availability in {
            None,
            MappingAvailabilityState.LOADING,
            MappingAvailabilityState.NO_MAPPING,
        }:
            self._mapping_availability = MappingAvailabilityState.READY
            self.mappingStateChanged.emit()
        if self._recordings:
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()
        self.runsChanged.emit()

    def set_mapping_runs(
        self,
        first: Any,
        second: Any = None,
        *,
        recording_id: str | None = None,
    ) -> None:
        if isinstance(first, str):
            rec_id = first.strip()
            runs_iter = second or ()
        else:
            runs_iter = first or ()
            rec_id = str(second or recording_id or self._page6_current_recording_id or "").strip()
        runs = tuple(runs_iter)
        self._mapping_runs_by_recording[rec_id] = runs
        if runs and self._mapping_availability in {
            None,
            MappingAvailabilityState.LOADING,
            MappingAvailabilityState.NO_MAPPING,
        }:
            self._mapping_availability = MappingAvailabilityState.READY
            self.mappingStateChanged.emit()
        if self._recordings:
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()
        self.runsChanged.emit()

    def mapping_runs_for_recording(self, recording_id: str | None = None) -> tuple[Any, ...]:
        rec_id = str(recording_id or self._page6_current_recording_id or "")
        return self._mapping_runs_by_recording.get(rec_id, ())

    def mapping_review_recording_ids(self) -> tuple[str, ...]:
        return tuple(k for k, v in self._mapping_runs_by_recording.items() if v)

    def has_mapping_for_review(self) -> bool:
        return bool(self.mapping_review_recording_ids())

    def set_analysis_sources_by_recording(self, mapping: Mapping[str, Iterable[Any]]) -> None:
        self._analysis_sources_by_recording = {str(k): tuple(v or ()) for k, v in (mapping or {}).items()}
        for rec_id, selected in tuple(self._selected_source_by_recording.items()):
            sources = self._analysis_sources_by_recording.get(rec_id)
            if sources is not None and not any(
                str(_val(s, "source_id") or "") == selected and _val(s, "available", True)
                for s in sources
            ):
                self._selected_source_by_recording.pop(rec_id, None)
        if self._recordings:
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()
        self.runsChanged.emit()

    def _has_synced_source(self, rec_id: str) -> bool:
        sources = self._analysis_sources_by_recording.get(rec_id, ())
        if any(
            (
                str(_val(s, "source_id") or "").startswith("sync:")
                or str(_val(s, "kind") or "") == "synced_external"
            )
            and bool(_val(s, "available", True))
            for s in sources
        ):
            return True
        if self._choice_flags_by_recording.get(rec_id, {}).get("sync_transfer_available"):
            return True
        summary = self._stage_summary_by_recording.get(rec_id, {})
        return int(summary.get("available_source_count") or 0) > 1

    def _has_external_video(self, rec_id: str) -> bool:
        if bool(self._external_videos_by_recording.get(rec_id)):
            return True
        if self._choice_flags_by_recording.get(rec_id, {}).get("has_external_video"):
            return True
        summary = self._stage_summary_by_recording.get(rec_id, {})
        return str(summary.get("external_video_status") or "").strip().lower() == "detected"

    def _has_eye_events(self, rec_id: str) -> bool:
        summary = self._stage_summary_by_recording.get(rec_id, {})
        if int(summary.get("event_run_count") or 0) > 0 or bool(summary.get("native_events_available")):
            return True
        if self._choice_flags_by_recording.get(rec_id, {}).get("event_run_available"):
            return True
        runs = self._event_run_options_by_recording.get(rec_id, ())
        return any(_is_usable_local_run(run) for run in runs)

    def _compose_define_recording_status(
        self,
        rec_id: str,
        base_line: str,
        base_status: str,
    ) -> tuple[str, str, str]:
        synced = self._has_synced_source(rec_id)
        has_ext = self._has_external_video(rec_id)
        has_events = self._has_eye_events(rec_id)
        summary = self._stage_summary_by_recording.get(rec_id, {})
        summary_map = str(summary.get("mapping_status") or "").strip().lower()
        if rec_id in self._published_recording_ids or summary_map == "published":
            mapping_st = "published"
        elif summary_map == "mapped" or bool(self._mapping_runs_by_recording.get(rec_id)):
            mapping_st = "mapped"
        else:
            mapping_st = "none"

        video_prefix = self.tr("External video synced · ") if synced else self.tr("Scene video · ")
        events_prefix = self.tr("Events ready · ") if has_events else ""

        if mapping_st == "published":
            line = self.tr("Sync · Reviewed") if synced else self.tr("AOI reviewed")
            return line, "done", self.tr("{video_prefix}{events_prefix}AOI reviewed & published").format(video_prefix=video_prefix, events_prefix=events_prefix)
        if mapping_st == "mapped":
            line = self.tr("Sync · Mapped") if synced else self.tr("AOI mapped")
            return line, "done", self.tr("{video_prefix}{events_prefix}AOI mapped (pending review)").format(video_prefix=video_prefix, events_prefix=events_prefix)
        if synced and has_events:
            return self.tr("Sync · Events"), "ready", self.tr("External video synced · Eye events ready")
        if synced:
            return self.tr("Ext synced"), "ready", self.tr("External video synced · No eye events yet")
        if has_events:
            if has_ext:
                return self.tr("Events · No sync"), "ready", self.tr("Eye events ready · External video not synced yet")
            return self.tr("Scene · Events"), "ready", self.tr("Scene video · Eye events ready")
        if base_line:
            return base_line, base_status or "none", base_line
        if has_ext:
            return self.tr("Ext · No events"), "attention", self.tr("External video not synced · No eye events yet")
        if rec_id in self._stage_summary_by_recording or rec_id in self._choice_flags_by_recording:
            return self.tr("No events yet"), "none", self.tr("Scene video · No eye events detected yet")
        return "", base_status or "none", ""

    def _refresh_recording_statuses(self) -> None:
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
            line, dot_status, detail = self._compose_define_recording_status(rec_id, base_line, base_status)
            entry["line"] = line
            entry["status"] = dot_status
            if detail:
                entry["detail"] = detail
            else:
                entry.pop("detail", None)
            updated.append(entry)
        self._recordings = updated

    def set_recording_stage_statuses(self, summary_recordings: Iterable[Any]) -> None:
        """Update per-recording prerequisite/stage hints from Summary rows."""
        items = list(summary_recordings or ())
        if not items:
            self._stage_summary_by_recording.clear()
            self._published_recording_ids.clear()
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()
            return
        published: set[str] = set()
        for item in items:
            rec_id = str(_val(item, "recording_id") or _val(item, "id") or "").strip()
            if not rec_id:
                continue
            mapping_st = str(_val(item, "mapping_status") or "").strip().lower()
            if mapping_st == "published":
                published.add(rec_id)
            self._stage_summary_by_recording[rec_id] = {
                "mapping_status": mapping_st,
                "event_run_count": int(_val(item, "event_run_count") or 0),
                "native_events_available": bool(_val(item, "native_events_available")),
                "available_source_count": int(_val(item, "available_source_count") or 0),
                "external_video_status": str(_val(item, "external_video_status") or ""),
                "gaze_valid_percent": _val(item, "gaze_valid_percent"),
            }
        self._published_recording_ids = published
        self._refresh_recording_statuses()
        self.recordingsChanged.emit()

    def mark_recording_mapping_published(self, recording_id: str) -> None:
        """Mark one recording as review-published immediately after publish."""
        rec_id = str(recording_id or "").strip()
        if not rec_id:
            return
        self._published_recording_ids.add(rec_id)
        if rec_id in self._stage_summary_by_recording:
            self._stage_summary_by_recording[rec_id]["mapping_status"] = "published"
        self._refresh_recording_statuses()
        self.recordingsChanged.emit()

    def set_recordings(
        self,
        recordings: Iterable[Any],
        selected_recording_id: str | None = None,
    ) -> None:
        items = list(recordings or ())
        for item in items:
            rec_id = str(_val(item, "recording_id") or _val(item, "id") or "").strip()
            if not rec_id:
                continue
            flags = dict(self._choice_flags_by_recording.get(rec_id) or {})
            updated_flags = False
            for key in ("has_external_video", "sync_transfer_available", "event_run_available", "video_available"):
                raw_val = _val(item, key)
                if raw_val is not None:
                    flags[key] = bool(raw_val)
                    updated_flags = True
            if updated_flags:
                self._choice_flags_by_recording[rec_id] = flags

            has_summary_fields = any(
                _val(item, k) is not None
                for k in ("event_run_count", "native_events_available", "available_source_count", "external_video_status")
            ) or _val(item, "mapping_status") in {"published", "mapped"}
            if has_summary_fields:
                summary = dict(self._stage_summary_by_recording.get(rec_id) or {})
                for key in ("event_run_count", "native_events_available", "available_source_count", "external_video_status"):
                    raw_val = _val(item, key)
                    if raw_val is not None:
                        summary[key] = raw_val
                mapping_st = str(_val(item, "mapping_status") or "").strip().lower()
                if mapping_st in {"published", "mapped"}:
                    summary["mapping_status"] = mapping_st
                    if mapping_st == "published":
                        self._published_recording_ids.add(rec_id)
                self._stage_summary_by_recording[rec_id] = summary

        self._recordings = build_recording_rows(
            items,
            line_builder=lambda r: str(
                _val(r, "mapping_summary") or _val(r, "line") or _val(r, "status_text") or ""
            ),
            status_builder=lambda r: str(
                _val(r, "mapping_status") or _val(r, "status") or "none"
            ),
        )
        self._base_recording_meta = {
            r["id"]: (str(r.get("line") or ""), str(r.get("status") or "none"))
            for r in self._recordings
        }
        self._refresh_recording_statuses()
        if selected_recording_id is not None:
            self._page6_current_recording_id = str(selected_recording_id or "")
        elif not self._page6_current_recording_id and self._recordings:
            self._page6_current_recording_id = self._recordings[0]["id"]
        self._sync_checked_indexes()
        if not self._recordings:
            self._set_selection_hint(False)
        self._sync_selected_index()
        self.recordingsChanged.emit()

    def recording_label(self, recording_id: str) -> str:
        """Display name of a recording in this page's list (for task rows)."""
        rid = str(recording_id or "")
        row = next((r for r in self._recordings if r.get("id") == rid), None)
        return str((row or {}).get("name") or rid)

    def selected_recording_ids(self) -> tuple[str, ...]:
        """Only checked recordings run; the highlighted row is just the preview."""
        return tuple(sorted(self._checked_recording_ids))

    def set_selected_recording_ids(self, recording_ids: Iterable[str]) -> None:
        self._checked_recording_ids = {str(x) for x in (recording_ids or ()) if x}
        self._sync_checked_indexes()
        if self._checked_recording_ids:
            self._set_selection_hint(False)
        self.recordingsChanged.emit()
        self.mappingStateChanged.emit()

    def _sync_checked_indexes(self) -> None:
        """Rows can be reordered by a refresh; the recording id owns the check."""
        known = {row["id"] for row in self._recordings}
        self._checked_recording_ids &= known
        self._checked_indexes = [
            i for i, row in enumerate(self._recordings) if row["id"] in self._checked_recording_ids
        ]

    def set_project_context(
        self,
        project_id: str | None = None,
        project_name: str | None = None,
    ) -> None:
        """Bridge contract: identify the project; recordings arrive separately."""
        target = str(project_id or "").strip()
        changed = target != self._project_id
        self._project_id = target
        self._project_name = str(project_name or "").strip()
        if changed:
            self.reset_photo_flow()
            self._page6_current_recording_id = ""
            self._checked_indexes = []
            self._checked_recording_ids = set()
            self._sync_selected_index()
            self.recordingsChanged.emit()

    def set_external_videos_by_recording(self, mapping: Mapping[str, Any]) -> None:
        self._external_videos_by_recording = dict(mapping or {})
        if self._recordings:
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()

    def set_current_recording(self, recording_id: str | None) -> None:
        target = str(recording_id or "")
        if target:
            changed = target != self._page6_current_recording_id
            self._page6_current_recording_id = target
            self._sync_selected_index()
            self.recordingsChanged.emit()
            if changed:
                self._raw_events = ()
                self._raw_gaze = ()
                self._timeline_events = ()
                self._set_visible_gaze(())
                self._rebuild_timeline()
                self.runsChanged.emit()
                remembered = self._event_run_by_recording.get(target)
                if remembered:
                    self._emit_event_source(target, remembered)

    def analysis_source_id_for_recording(self, recording_id: str | None) -> str:
        return self._selected_source_by_recording.get(str(recording_id or ""), "original_scene")

    def photo_dialog_context(self) -> dict[str, Any]:
        """What the Photo AOI dialog needs: the page's recordings (id and name) and the current recording id."""
        return {
            "recordings": [
                {"recording_id": row["id"], "display_name": row["name"]} for row in self._recordings
            ],
            "recording_id": self._page6_current_recording_id,
            "used_colors": self.used_aoi_colors(),
        }

    def used_aoi_colors(self) -> list[str]:
        """Colours the library's AOIs are shown in, for picking an unused default."""
        return [str(row.get("color") or "") for row in self._aoi_rows if row.get("color")]

    def activate_sam_prompt(self, *_args: Any) -> None:
        pass

    def set_source(self, source: Any) -> None:
        self._source = source
        if source is not None:
            self._total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
            fps = float(getattr(source, "fps", 0.0) or 0.0)
            self._fps = fps if fps > 0 else 30.0
            dur_us = int(getattr(source, "duration_us", 0) or 0)
            self._duration_s = dur_us / 1_000_000.0 if dur_us > 0 else (self._total_frames / self._fps if self._total_frames else 0.0)
            rec_id = str(getattr(source, "recording_id", "") or "")
            if rec_id:
                self.set_current_recording(rec_id)
                source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
                self._selected_source_by_recording[rec_id] = source_id
                pending = self._pending_source_overlay
                if pending is not None and pending[0] == source_id:
                    self._pending_source_overlay = None
                    self._apply_source_overlay(source_id, pending[1], pending[2])
                elif source_id != self._overlay_source_id:
                    self._apply_source_overlay(source_id, None, None)
                self.runsChanged.emit()
        else:
            self._total_frames = 0
            self._duration_s = 0.0
        self.frameChanged.emit()
        self._rebuild_timeline()

    def set_frame_timeline(self, timeline: Any) -> None:
        self._frame_timeline = timeline
        if timeline is not None:
            total = int(getattr(timeline, "total_frames", 0) or len(getattr(timeline, "frame_times_us", ())))
            if total > 0:
                self._total_frames = total
            dur_us = int(getattr(timeline, "duration_us", 0) or 0)
            if dur_us > 0:
                self._duration_s = dur_us / 1_000_000.0
        self.frameChanged.emit()

    def ensure_page6_source(self, *_args: Any) -> None:
        pass

    def restore_page6_playback_position(self, *_args: Any) -> None:
        pass

    def set_error(self, message: object | None) -> None:
        super().set_error(message)
        # An error before the run started (empty scope, preflight, dispatch)
        # ends the "Preparing" state; errors during a run arrive separately.
        if self._error and self._mapping_preparing:
            self._mapping_preparing = False
            self._mapping_running = False
            self._mapping_started_at = None
            self._mapping_percent_text = ""
            self._mapping_status_text = ""
            self.mappingStateChanged.emit()

    def set_fixation_attribution_error(self, message: Any = None) -> None:
        self._mapping_preparing = False
        self._mapping_running = False
        self._mapping_started_at = None
        self._mapping_percent_text = ""
        if message:
            text = _error_text(message)
            self.set_error(text)
            self._mapping_status_text = self.tr("Mapping failed: {text}").format(text=text)
        self._mapping_done_ids = None
        self.mappingStateChanged.emit()

    def set_fixation_attribution_started(self, *_args: Any) -> None:
        self._mapping_preparing = False
        self._mapping_running = True
        if self._mapping_started_at is None:
            self._mapping_started_at = time.monotonic()
        self._mapping_eta.reset()
        self._mapping_progress = 0.0
        self._mapping_percent_text = "0%"
        self._mapping_status_text = self.tr("Running AOI mapping…")
        self.mappingStateChanged.emit()

    def set_fixation_attribution_progress(self, progress: Any, stage: Any = None) -> None:
        """Controller signal is ``(percent: int, stage: str)``; a ProgressView also works."""
        was_running = self._mapping_running
        self._mapping_running = True
        if not was_running or self._mapping_started_at is None:
            self._mapping_started_at = time.monotonic()
            if not was_running:
                self._mapping_eta.reset()
                self._mapping_progress = 0.0
        if isinstance(progress, (int, float)):
            pct: Any = progress
            message = str(stage or "")
        else:
            pct = getattr(progress, "percent", None)
            message = str(getattr(progress, "message", "") or getattr(progress, "stage", "") or stage or "")
        parsed = parse_progress(float(pct) if pct is not None else 0.0, message)
        frac = max(self._mapping_progress, parsed.fraction)
        self._mapping_progress = max(0.0, min(1.0, frac))
        if parsed.processed is not None and parsed.total:
            self._mapping_percent_text = f"{self._mapping_progress * 100:.1f}%"
            elapsed = max(0.0, time.monotonic() - self._mapping_started_at)
            self._mapping_status_text = progress_summary(parsed, elapsed, self._mapping_eta)
        else:
            self._mapping_percent_text = f"{int(round(self._mapping_progress * 100))}%"
            if message:
                self._mapping_status_text = message
        self.mappingStateChanged.emit()

    def set_fixation_attribution_result(self, *_args: Any) -> None:
        self._mapping_preparing = False
        self._mapping_running = False
        self._mapping_started_at = None
        self._mapping_progress = 1.0
        self._mapping_percent_text = "100%"
        self._mapping_status_text = self.tr("Mapping complete")
        self._mapping_done_ids = self._mapping_run_ids
        self.set_notice(self.tr("Mapping complete"))
        self.mappingStateChanged.emit()

    def set_fixation_attribution_cancelled(self, *_args: Any) -> None:
        self._mapping_preparing = False
        self._mapping_running = False
        self._mapping_started_at = None
        self._mapping_percent_text = ""
        self._mapping_status_text = self.tr("Mapping cancelled")
        self._mapping_done_ids = None
        self.mappingStateChanged.emit()

    def set_fixation_attribution_batch_item_result(self, *_args: Any) -> None:
        pass

    def set_fixation_attribution_batch_finished(self, *_args: Any) -> None:
        self._mapping_preparing = False
        self._mapping_running = False
        self._mapping_started_at = None
        self.mappingStateChanged.emit()

    def set_composite_matching_result(self, *_args: Any) -> None:
        self._mapping_preparing = False
        self._mapping_running = False
        self._mapping_started_at = None
        self.mappingStateChanged.emit()

    def set_frame_presentation(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        frame_index = max(0, int(getattr(frame, "frame_index", 0)))
        self._current_frame = frame_index
        time_us = getattr(presentation, "frame_time_us", None)
        self._current_time_s = (
            float(time_us) / 1_000_000.0
            if time_us is not None
            else frame_index / max(1.0, self._fps)
        )
        self._frame_index = frame_index
        self._frame_time_ms = self._current_time_s * 1000.0
        self._overlay_meta = self.tr("Frame {frame_index} · {fps:.0f} fps").format(frame_index=frame_index, fps=self._fps)
        if self._video_item is not None:
            self._video_item.set_frame(frame)
        self._refresh_gaze_overlays()
        self.frameChanged.emit()
        self.overlayChanged.emit()

    def _apply_video_overlays(self) -> None:
        if self._video_item is None:
            return
        overlays = dict(self._last_overlays)
        if self._show_masks and self._candidate_mask_image is not None:
            overlays["mask_image"] = self._candidate_mask_image
        points = tuple(self._pending_points) or tuple(getattr(self._candidate, "points", None) or ())
        if points and self.samEditing:
            overlays["prompt_points"] = points
        self._video_item.set_overlays(overlays)

    def set_candidate_mask_image(self, image: Any) -> None:
        """Show the Bridge-rendered SAM candidate mask on the paused frame."""
        self._candidate_mask_image = image
        self._apply_video_overlays()

    def show_frame_editor(self, *_args: Any) -> None:
        pass

    def set_tracking_anchor_target(self, *_args: Any) -> None:
        pass

    def set_tracking_anchor_saved(self, *_args: Any) -> None:
        self.set_notice(self.tr("Anchor saved"))

    def set_playback_state(self, state: Any) -> None:
        value = getattr(state, "value", state)
        try:
            self._playback_state = PlaybackState(str(value).lower())
        except ValueError:
            self._playback_state = PlaybackState.EMPTY
        self.playbackChanged.emit()
        self._note_playback_loading(self._playback_state == PlaybackState.LOADING)

    def set_editor_state(self, state: Any = None, *_args: Any) -> None:
        self._editor_state_name = str(getattr(state, "value", state) or "")
        if not self.samEditing:
            self._pending_points.clear()
        self.samStateChanged.emit()
        self._apply_video_overlays()

    def set_sam_progress(self, *_args: Any) -> None:
        pass

    def set_sam_preload_status(self, *_args: Any) -> None:
        pass

    def set_candidate(self, candidate: Any = None, *_args: Any) -> None:
        self._candidate = candidate
        if candidate is not None:
            # The candidate now carries the authoritative prompt points.
            self._pending_points.clear()
        self.samStateChanged.emit()
        self._apply_video_overlays()

    def set_resolution(self, resolution: Any = None, *_args: Any) -> None:
        self._resolution = resolution

    def set_adaptive_capability_profile(self, profile: Any) -> None:
        """Apply hardware-tier policy to Frame AOI presentation & run warnings."""
        if profile is None:
            return
        tier_obj = getattr(profile, "detected_tier", getattr(profile, "effective_tier", "full"))
        tier = str(getattr(tier_obj, "value", tier_obj) or "full").strip().lower()
        deemphasized = bool(getattr(profile, "frame_aoi_slow_warning", tier != "full"))
        self._adaptive_profile = profile
        self._adaptive_tier = tier
        self._frame_aoi_deemphasized = deemphasized
        if deemphasized:
            if self._slow_warning_open and self._pending_slow_action:
                title, message = describe_slow_run_warning(
                    profile, action=self._pending_slow_action
                )
                self._slow_warning_title = title
                self._slow_warning_message = message
            self._pipeline_badge_text = (
                self.tr("V3 pipeline · CPU (Slow)")
                if not getattr(profile, "cuda_available", False)
                else self.tr("V3 pipeline · Low VRAM")
            )
        else:
            self._pending_slow_action = ""
            self._slow_warning_open = False
            self._slow_warning_title = ""
            self._slow_warning_message = ""
            self._slow_warning_show_yolo = False
            self._pipeline_badge_text = self.tr("V3 pipeline · GPU")
        self.capabilityChanged.emit()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _sync_selected_index(self) -> None:
        idx = -1
        for i, row in enumerate(self._recordings):
            if row["id"] == self._page6_current_recording_id:
                idx = i
                break
        self._selected_recording_index = idx

    def _rebuild_timeline(self) -> None:
        if self._defer_until_shown("timeline", self._rebuild_timeline):
            return
        lanes = build_event_lanes(self._timeline_events)
        if self._review_blocks and self._overlay_source_id == self._review_blocks_source:
            lanes.append({"name": self.tr("Needs review"), "color": COLORS["light"]["data-5"], "blocks": self._review_blocks})
        self._timeline_lanes = lanes
        self.timelineChanged.emit()

    def set_review_blocks(self, source_id: str, blocks: Iterable[Any]) -> None:
        """Time ranges where the synced gaze of ``source_id`` needs manual review (lane only)."""
        self._review_blocks_source = str(source_id or "")
        self._review_blocks = [list(block) for block in (blocks or ())]
        self._rebuild_timeline()

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == GUARD_SELECT_RECORDS:
            return self.tr("Check the recordings to map"), super()._guard_text(key)[1]
        if key == "no_aoi":
            return (
                self.tr("Define an AOI first"),
                self.tr(
                    "Mapping needs at least one AOI in the AOI library. Define one on the "
                    "video with Frame or YOLO first."
                ),
            )
        if key == "no_candidate":
            return (
                self.tr("Add points on the video first"),
                self.tr(
                    "Pause the video, then click the object on the paused frame to add points. "
                    "Save AOI unlocks when SAM2 has segmented the object."
                ),
            )
        if key == "sync_event_preview":
            return (
                self.tr("The preview uses the Sync event projection"),
                self.tr(
                    "External video sources use the event projection saved during Sync, so the event "
                    "run cannot be changed here. To choose another event run, select a scene source "
                    "under Video source."
                ),
            )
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

    @Property("QVariantList", notify=aoisChanged)
    def aois(self) -> list[dict[str, Any]]:
        return self._aoi_rows

    @Property(str, notify=aoisChanged)
    def selectedAoiId(self) -> str:
        return self._selected_aoi_id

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
    def eventRunOptions(self) -> list[dict[str, str]]:
        runs = self._event_run_options_by_recording.get(self._page6_current_recording_id, ())
        options = [vendor_events_option(NATIVE_EVENT_RUN_ID)]
        for run in runs:
            if not _is_usable_local_run(run):
                continue
            options.append(
                event_run_option(
                    _run_id(run),
                    algorithm=str(_val(run, "algorithm_id") or "event"),
                    created_at_utc=_val(run, "created_at_utc") or "",
                    label=str(_val(run, "label") or ""),
                    total_events=int(_val(run, "total_events") or 0),
                )
            )
        return options

    @Property(str, notify=runsChanged)
    def selectedEventRunId(self) -> str:
        return self._event_run_by_recording.get(self._page6_current_recording_id, NATIVE_EVENT_RUN_ID)

    @Property("QVariantList", notify=runsChanged)
    def analysisSourceOptions(self) -> list[dict[str, Any]]:
        return self._analysis_source_options()

    def _analysis_source_options(self) -> list[dict[str, Any]]:
        sources = self._analysis_sources_by_recording.get(self._page6_current_recording_id, ())
        options = [
            analysis_source_option(s)
            for s in sources
            if _val(s, "available", True) and _val(s, "source_id")
        ]
        return options or [{"value": "original_scene", "text": self.tr("Original scene")}]

    def _can_select_analysis_source(self, recording_id: str, source_id: str) -> bool:
        return True

    @Property(str, notify=runsChanged)
    def selectedAnalysisSourceId(self) -> str:
        return self.analysis_source_id_for_recording(self._page6_current_recording_id)

    @Property(int, notify=settingsChanged)
    def coverageModeIndex(self) -> int:
        return _COVERAGE_MODES.index(self._coverage_mode) if self._coverage_mode in _COVERAGE_MODES else 0

    @Property(int, notify=settingsChanged)
    def shortlistMax(self) -> int:
        return self._spatial_shortlist_max

    @Property(float, notify=settingsChanged)
    def matchedScoreMin(self) -> float:
        return self._matched_score_min

    @Property(float, notify=settingsChanged)
    def matchedMarginMin(self) -> float:
        return self._matched_margin_min

    @Property(bool, notify=overlayChanged)
    def showGaze(self) -> bool:
        return self._show_gaze

    @Property(bool, notify=overlayChanged)
    def showGazeTrail(self) -> bool:
        return self._show_gaze_trail

    @Property(bool, notify=overlayChanged)
    def showMasks(self) -> bool:
        return self._show_masks

    @Property(str, notify=overlayChanged)
    def overlayLabel(self) -> str:
        return self._overlay_label

    @Property(str, notify=overlayChanged)
    def overlayMeta(self) -> str:
        return self._overlay_meta

    @Property("QVariantList", notify=timelineChanged)
    def timelineLanes(self) -> list[dict[str, Any]]:
        return self._timeline_lanes

    @Property(QObject, constant=True)
    def timelineLaneSet(self) -> QObject:
        """The lanes as a Python object for the Timeline (no QML conversion)."""
        return self._timeline_lane_set

    def _publish_timeline_lanes(self) -> None:
        self._timeline_lane_set.set_lanes(self._timeline_lanes)

    @Property(bool, notify=mappingStateChanged)
    def mappingRunning(self) -> bool:
        return self._mapping_running

    @Property(float, notify=mappingStateChanged)
    def mappingProgress(self) -> float:
        return self._mapping_progress

    @Property(str, notify=mappingStateChanged)
    def mappingStatusText(self) -> str:
        return self._mapping_status_text

    @Property(str, notify=mappingStateChanged)
    def mappingPercentText(self) -> str:
        return self._mapping_percent_text

    @Property(bool, notify=mappingStateChanged)
    def mappingDone(self) -> bool:
        """The last run completed for exactly the recordings that are checked now."""
        return (
            not self._mapping_running
            and self._mapping_done_ids is not None
            and self._mapping_done_ids == frozenset(self._checked_recording_ids)
        )

    @Property(bool, notify=mappingStateChanged)
    def canRunMapping(self) -> bool:
        # No usable AOI is fixable: the button stays clickable and shows the guard hint.
        # A photo-model check or training blocks a second run until it has ended.
        return not self._mapping_running and not self._photo_awaiting

    @Property(bool, notify=mappingStateChanged)
    def mappingBlocked(self) -> bool:
        return bool(self._mapping_block_reason())

    def _mapping_block_reason(self) -> str:
        """Guard key when a mapping run needs an AOI first, else ""."""
        if self._mapping_running or self.mapping_aoi_ids():
            return ""
        return "no_aoi"

    @Property(str, notify=capabilityChanged)
    def adaptiveTier(self) -> str:
        return self._adaptive_tier

    @Property(bool, constant=True)
    def photoAoiAvailable(self) -> bool:
        return _PHOTO_AOI_AVAILABLE

    @Property(bool, notify=capabilityChanged)
    def frameAoiDeemphasized(self) -> bool:
        return self._frame_aoi_deemphasized

    @Property(bool, notify=capabilityChanged)
    def slowWarningOpen(self) -> bool:
        return self._slow_warning_open

    @Property(str, notify=capabilityChanged)
    def slowWarningTitle(self) -> str:
        return self._slow_warning_title

    @Property(str, notify=capabilityChanged)
    def slowWarningMessage(self) -> str:
        return self._slow_warning_message

    @Property(bool, notify=capabilityChanged)
    def slowWarningShowYolo(self) -> bool:
        return self._slow_warning_show_yolo

    @Property(bool, notify=capabilityChanged)
    def frameAoiWarningOpen(self) -> bool:
        return self._slow_warning_open

    @Property(str, notify=capabilityChanged)
    def pipelineBadgeText(self) -> str:
        return self._pipeline_badge_text or self.tr("V3 pipeline · GPU")

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def activateRecording(self, index: int) -> None:
        if 0 <= index < len(self._recordings):
            rec_id = self._recordings[index]["id"]
            self.set_current_recording(rec_id)
            self.recording_selected.emit(rec_id)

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
        self.mappingStateChanged.emit()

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
        self.playback_rate_changed.emit(self._playback_rate)

    @Slot(float, float)
    def clickVideo(self, x: float, y: float) -> None:
        if self.samEditing and not self.samSegmenting:
            current = list(getattr(self._candidate, "points", None) or ())
            self._pending_points = current + [(float(x), float(y))]
            self._apply_video_overlays()
            self.sam_point_requested.emit(float(x), float(y))

    @Slot(str)
    def selectEventRun(self, run_id: str) -> None:
        rec_id = self._page6_current_recording_id
        selected = str(run_id or "").strip()
        if not rec_id or not selected or selected == self._event_run_by_recording.get(rec_id):
            return
        self._event_run_by_recording[rec_id] = selected
        if self._recordings:
            self._refresh_recording_statuses()
            self.recordingsChanged.emit()
        self.runsChanged.emit()
        self._emit_event_source(rec_id, selected)

    @Slot(str)
    def selectAnalysisSource(self, source_id: str) -> None:
        rec_id = self._page6_current_recording_id
        selected = str(source_id or "").strip()
        if not rec_id or not selected or selected == self.analysis_source_id_for_recording(rec_id):
            return
        if not self._can_select_analysis_source(rec_id, selected):
            return
        self._selected_source_by_recording[rec_id] = selected
        self.runsChanged.emit()
        self._switch_after_paint(lambda: self.analysis_source_changed.emit(rec_id, selected))

    def _open_slow_warning(self, action: str) -> None:
        if self._adaptive_profile is not None:
            title, message = describe_slow_run_warning(
                self._adaptive_profile, action=action
            )
        else:
            title = self.tr("Performance notice")
            message = self.tr(
                "Current hardware does not meet the requirements; running will be very slow."
            )
        self._pending_slow_action = action
        self._slow_warning_title = title
        self._slow_warning_message = message
        self._slow_warning_show_yolo = action == "frame_aoi" and self._adaptive_tier != "low"
        self._slow_warning_open = True
        self.capabilityChanged.emit()

    @Slot()
    def newFrameAoi(self) -> None:
        if self._frame_aoi_deemphasized:
            self._open_slow_warning("frame_aoi")
            return
        self.new_frame_aoi_requested.emit()

    @Slot()
    def confirmSlowAction(self) -> None:
        action = self._pending_slow_action
        self._pending_slow_action = ""
        if self._slow_warning_open:
            self._slow_warning_open = False
            self.capabilityChanged.emit()
        if action == "mapping":
            self._start_mapping_now()
        else:
            self.new_frame_aoi_requested.emit()

    @Slot()
    def switchToYoloFromWarning(self) -> None:
        self._pending_slow_action = ""
        if self._slow_warning_open:
            self._slow_warning_open = False
            self.capabilityChanged.emit()
        self.new_semantic_aoi_requested.emit()

    @Slot()
    def dismissSlowWarning(self) -> None:
        self._pending_slow_action = ""
        if self._slow_warning_open:
            self._slow_warning_open = False
            self.capabilityChanged.emit()

    @Slot()
    def confirmSlowFrameAoi(self) -> None:
        self.confirmSlowAction()

    @Slot()
    def switchToYoloFromFrameWarning(self) -> None:
        self.switchToYoloFromWarning()

    @Slot()
    def dismissFrameAoiWarning(self) -> None:
        self.dismissSlowWarning()

    @Slot()
    def newPhotoAoi(self) -> None:
        if not _PHOTO_AOI_AVAILABLE:
            return
        self.new_photo_aoi_requested.emit()

    @Slot()
    def newYoloAoi(self) -> None:
        self.new_semantic_aoi_requested.emit()

    @Slot(str)
    def selectAoi(self, aoi_id: str) -> None:
        self._selected_aoi_id = str(aoi_id or "")
        self.aoisChanged.emit()
        self.aoi_selected.emit(self._selected_aoi_id)

    @Slot(str)
    def deleteAoi(self, aoi_id: str) -> None:
        if aoi_id:
            self.delete_aoi_requested.emit(aoi_id)

    @Slot(int)
    def setCoverageModeIndex(self, idx: int) -> None:
        self._coverage_mode = _COVERAGE_MODES[max(0, min(2, int(idx)))]
        self._v3_settings_touched = True
        self.settingsChanged.emit()

    @Slot(int)
    def setShortlistMax(self, val: int) -> None:
        self._spatial_shortlist_max = int(val)
        self._v3_settings_touched = True
        self.settingsChanged.emit()

    @Slot(float)
    def setMatchedScoreMin(self, val: float) -> None:
        self._matched_score_min = float(val)
        self._v3_settings_touched = True
        self.settingsChanged.emit()

    @Slot(float)
    def setMatchedMarginMin(self, val: float) -> None:
        self._matched_margin_min = float(val)
        self._v3_settings_touched = True
        self.settingsChanged.emit()

    @Property(bool, notify=samStateChanged)
    def samEditing(self) -> bool:
        return self._editor_state_name in {"SAM_EDITING", "SEGMENTING"}

    @Property(bool, notify=samStateChanged)
    def samSegmenting(self) -> bool:
        return self._editor_state_name == "SEGMENTING"

    @Property(bool, notify=samStateChanged)
    def canSaveFrameAoi(self) -> bool:
        # Without a segmentation candidate yet this is fixable: the button stays clickable and shows the guard.
        return self._editor_state_name == "SAM_EDITING"

    @Property(bool, notify=samStateChanged)
    def saveFrameAoiBlocked(self) -> bool:
        return bool(self._save_block_reason())

    def _save_block_reason(self) -> str:
        """Guard key when Save AOI waits for a segmentation candidate, else ""."""
        if self._editor_state_name == "SAM_EDITING" and self._candidate is None:
            return "no_candidate"
        return ""

    @Slot()
    def undoSamPoint(self) -> None:
        self.undo_point_requested.emit()

    @Slot()
    def clearSamPoints(self) -> None:
        self._pending_points.clear()
        self._apply_video_overlays()
        self.clear_points_requested.emit()

    @Slot()
    def cancelFrameAoi(self) -> None:
        if self._editor_state_name == "SEGMENTING":
            self.sam_cancel_requested.emit()
        else:
            self.cancel_new_frame_aoi_requested.emit()

    @Slot()
    def saveFrameAoi(self) -> None:
        if reason := self._save_block_reason():
            self._show_guard(reason)
            return
        if self.canSaveFrameAoi:
            self.aoi_save_dialog_requested.emit()

    @Slot()
    def explainEventPreviewLocked(self) -> None:
        """A click on the locked event-run picker of a synced source explains why."""
        if self.selectedAnalysisSourceId.startswith("sync:"):
            self._show_guard("sync_event_preview")

    @Slot()
    def toggleGaze(self) -> None:
        self._show_gaze = not self._show_gaze
        self._refresh_gaze_overlays()
        self.overlayChanged.emit()

    @Slot()
    def toggleGazeTrail(self) -> None:
        self._show_gaze_trail = not self._show_gaze_trail
        self._refresh_gaze_overlays()
        self.overlayChanged.emit()

    @Slot()
    def toggleMasks(self) -> None:
        self._show_masks = not self._show_masks
        self._apply_video_overlays()
        self.overlayChanged.emit()

    @Slot()
    def runMapping(self) -> None:
        if not self.canRunMapping:
            return
        if not self._checked_recording_ids:
            self._set_selection_hint(bool(self._recordings))
            return
        if reason := self._mapping_block_reason():
            self._show_guard(reason)
            return
        if self._frame_aoi_deemphasized:
            self._open_slow_warning("mapping")
            return
        self._start_mapping_now()

    def _start_mapping_now(self) -> None:
        """Run mapping: first the photo-model check when a photo AOI in scope needs it."""
        if self._photo_awaiting:
            return
        scope = photo_yolo_scope(self._aois, self._checked_recording_ids)
        if not scope:
            self._begin_mapping()
            return
        self._start_photo_check(scope)

    # ------------------------------------------------------- photo model flow

    def _init_photo_flow(self) -> None:
        self._photo_phase = ""  # "" | checking | check_failed | confirm | training | review_building | review | preview_failed | failed
        self._photo_reason = ""
        self._photo_message = ""
        self._photo_rows: list[dict[str, Any]] = []
        self._photo_total_photos = 0
        self._photo_minutes = (0, 0)
        self._photo_skip_offered = False
        self._photo_skip_names = ""
        self._photo_overlap_visible = False
        self._photo_overlap_checked = True
        self._photo_progress = 0.0
        self._photo_stage = ""
        self._photo_images: list[dict[str, Any]] = []
        self._photo_review_rows: list[dict[str, Any]] = []
        self._photo_frames_checked = 0
        self._photo_scope: tuple[str, ...] = ()
        self._photo_key: Any = None  # project, checked recordings and AOI library when the request started
        self._photo_revision_id = ""
        self._photo_awaiting = ""  # kind of the task in flight: status | train | preview | confirm | discard
        self._photo_cancelling = False
        self._photo_status_reason = ""
        self._photo_auto_preview = False

    def _photo_request_key(self) -> tuple[Any, ...]:
        return (self._project_id, tuple(sorted(self._checked_recording_ids)), self._aois)

    def _photo_is_stale(self) -> bool:
        return self._photo_key is None or self._photo_key != self._photo_request_key()

    def _checking_text(self) -> str:
        return self.tr("Checking the photo YOLO model…")

    def _hide_check_text(self) -> None:
        """Clear the run-area line only when it is the check line (a mapping line is never touched)."""
        if self._mapping_status_text == self._checking_text():
            self._mapping_status_text = ""

    def _photo_clear(self) -> None:
        self._hide_check_text()
        self._photo_phase = ""
        self._photo_reason = ""
        self._photo_message = ""
        self._photo_rows = []
        self._photo_images = []
        self._photo_review_rows = []
        self._photo_revision_id = ""
        self._photo_awaiting = ""
        self._photo_cancelling = False
        self._photo_key = None
        self._photo_progress = 0.0
        self._photo_stage = ""
        self._photo_auto_preview = False
        self.photoImagesChanged.emit()

    def _photo_changed(self) -> None:
        self.photoModelChanged.emit()
        self.mappingStateChanged.emit()

    def reset_photo_flow(self) -> None:
        """Project switch or close: the dialog closes and late answers are ignored."""
        self._photo_clear()
        self._mapping_status_text = ""
        self._mapping_done_ids = None
        self._photo_changed()

    def photo_preview_recording_id(self) -> str:
        """First checked recording (page order) to which a photo-model AOI in scope applies."""
        checked_in_order = [row["id"] for row in self._recordings if row["id"] in self._checked_recording_ids]
        return preview_recording_id(self._aois, checked_in_order, self._photo_scope)

    def _start_photo_check(self, scope: tuple[str, ...]) -> None:
        """A Run or Retry click starts a check. Only this first check may start the automatic preview."""
        self._photo_clear()
        self._photo_scope = scope
        self._photo_key = self._photo_request_key()
        self._photo_awaiting = "status"
        self._photo_status_reason = REASON_RUN
        self._photo_auto_preview = True
        self._photo_phase = "checking"
        self._mapping_status_text = self._checking_text()
        self._photo_skip_offered = skip_is_offered(self._aois, self._checked_recording_ids, ())
        self._photo_skip_names = ", ".join(self._aoi_name(aoi_id) for aoi_id in scope)
        self._photo_changed()
        self.photo_status_requested.emit(scope)

    def _aoi_name(self, aoi_id: str) -> str:
        for row in self._aoi_rows:
            if row.get("id") == aoi_id:
                return str(row.get("name") or aoi_id)
        return aoi_id

    def _aoi_color(self, aoi_id: str, fallback: str = "") -> str:
        for row in self._aoi_rows:
            if row.get("id") == aoi_id:
                return str(row.get("color") or fallback)
        return fallback

    def _apply_photo_status(self, status: Any, reason: str) -> None:
        """Choose the next phase from a status. ``reason`` says what produced it.

        Mapping starts only for a READY status after a Run/Retry check or a confirm (see MAPPING_REASONS).
        """
        scope = self._photo_scope
        self._hide_check_text()
        states = {
            str(_val(view, "aoi_id") or ""): str(_val(view, "state") or "")
            for view in tuple(_val(status, "aois") or ())
        }
        ready_ids = [aoi_id for aoi_id in scope if states.get(aoi_id) == "READY"]
        if scope and len(ready_ids) == len(scope):
            self._photo_clear()
            # Always publish the cleared phase: the dialog closes on photoDialogOpen,
            # which is notified only by photoModelChanged (not by the mapping start).
            self._photo_changed()
            if reason in MAPPING_REASONS:
                self._begin_mapping()
            return
        self._photo_reason = training_reason(states.get(aoi_id, "UNTRAINED") for aoi_id in scope)
        self._photo_total_photos = int(_val(status, "photo_count") or 0)
        self._photo_minutes = (
            whole_minutes(int(_val(status, "estimated_seconds_min") or 0)),
            whole_minutes(int(_val(status, "estimated_seconds_max") or 0)),
        )
        self._photo_skip_offered = skip_is_offered(self._aois, self._checked_recording_ids, ready_ids)
        not_ready = [aoi_id for aoi_id in scope if aoi_id not in ready_ids]
        self._photo_skip_names = ", ".join(self._aoi_name(aoi_id) for aoi_id in not_ready)
        enabled_photo_aois = [a for a in self._aois if is_photo_yolo_aoi(a) and _val(a, "enabled", True) is not False]
        self._photo_overlap_visible = len(enabled_photo_aois) >= 2
        self._photo_rows = [
            {
                "aoi_id": aoi_id,
                "name": self._aoi_name(aoi_id),
                "color": self._aoi_color(aoi_id),
                "photo_count": next(
                    (int(_val(v, "photo_count") or 0) for v in tuple(_val(status, "aois") or ()) if _val(v, "aoi_id") == aoi_id),
                    0,
                ),
                "state": states.get(aoi_id, "UNTRAINED"),
            }
            for aoi_id in not_ready
        ]
        self._photo_revision_id = str(_val(status, "pending_revision_id") or "")
        if self._photo_revision_id and str(_val(status, "state") or "") == "NEEDS_REVIEW":
            preview = _val(status, "preview")
            if preview is not None:
                self._open_photo_review(preview)
                return
            if reason == REASON_RUN and self._photo_auto_preview:
                # The one automatic preview of this Run click; a second one needs a new click.
                self._photo_auto_preview = False
                self._photo_begin_preview()
                return
            self._photo_no_preview(reason)
            return
        self._photo_phase = "confirm"
        self._photo_message = ""
        self._photo_awaiting = ""
        self._photo_cancelling = False
        self._photo_changed()

    def _photo_no_preview(self, reason: str) -> None:
        """A pending model without images. It is never used, and nothing rebuilds it by itself."""
        self._photo_phase = "preview_failed"
        self._photo_awaiting = ""
        self._photo_cancelling = False
        if reason == REASON_CANCELLED:
            self._photo_message = self.tr("The check images were not created.")
        else:
            self._photo_message = self.tr("The check images could not be read.")
        self._photo_changed()

    def _open_photo_review(self, preview: Any) -> None:
        self._photo_phase = "review"
        self._photo_awaiting = ""
        self._photo_cancelling = False
        self._photo_frames_checked = int(_val(preview, "frames_checked") or 0)
        self._photo_review_rows = [
            {
                "aoi_id": str(_val(view, "aoi_id") or ""),
                "name": str(_val(view, "name") or ""),
                "color": str(_val(view, "color_hex") or self._aoi_color(str(_val(view, "aoi_id") or ""))),
                "found": int(_val(view, "found") or 0),
            }
            for view in tuple(_val(preview, "aois") or ())
        ]
        self._photo_images = [
            {"url": QUrl.fromLocalFile(str(path)).toString()} for path in tuple(_val(preview, "image_paths") or ())
        ]
        self.photoImagesChanged.emit()
        self._photo_changed()

    def _photo_begin_train(self) -> None:
        if self._mapping_running:
            self._photo_message = self.tr("A mapping is running. Wait for it to finish, then train the photo model.")
            self._photo_changed()
            return
        self._photo_awaiting = "train"
        self._photo_phase = "training"
        self._photo_message = ""
        self._photo_cancelling = False
        self._photo_progress = 0.0
        self._photo_stage = self.tr("Preparing training…")
        self._photo_key = self._photo_request_key()
        overlap = self._photo_overlap_checked if self._photo_overlap_visible else True
        self._photo_changed()
        self.photo_train_requested.emit(overlap, self._photo_scope)

    def _photo_begin_preview(self) -> None:
        self._photo_awaiting = "preview"
        self._photo_phase = "review_building"
        self._photo_message = ""
        self._photo_progress = 0.0
        self._photo_stage = self.tr("Preparing the review images…")
        self._photo_key = self._photo_request_key()
        self._photo_changed()
        self.photo_preview_requested.emit(self._photo_revision_id, self._photo_scope)

    def on_photo_status(self, status: Any) -> None:
        """Answer to a check (started by Run/Retry, or read again after an operation)."""
        if self._photo_awaiting != "status":
            return
        self._photo_awaiting = ""
        if self._photo_is_stale():
            self._photo_clear()
            self._photo_changed()
            return
        self._apply_photo_status(status, self._photo_status_reason)

    def on_photo_check_failed(self, message: str) -> None:
        if self._photo_awaiting != "status":
            return
        self._photo_awaiting = ""
        if self._photo_is_stale():
            self._photo_clear()
            self._photo_changed()
            return
        self._hide_check_text()
        self._photo_phase = "check_failed"
        self._photo_message = str(message or "")
        self._photo_changed()

    def on_photo_progress(self, percent: int, stage: str) -> None:
        if self._photo_awaiting in ("train", "preview"):
            self._photo_progress = max(0.0, min(1.0, float(percent) / 100.0))
            self._photo_stage = str(stage or "")
            self._photo_changed()

    def _read_photo_status_again(self, reason: str) -> None:
        """The status after an operation is missing: read it again; ``reason`` is the operation's outcome."""
        self._photo_awaiting = "status"
        self._photo_status_reason = reason
        self._photo_changed()
        self.photo_status_requested.emit(self._photo_scope)

    def _is_photo_task(self, kind: str) -> bool:
        """The controller reports the preview step of a training with the kind "preview"."""
        return kind == self._photo_awaiting or (kind == "preview" and self._photo_awaiting == "train")

    def _end_photo_task(self) -> bool:
        """Common start of a result. Returns False when the result is stale and the dialog was cleared."""
        self._photo_awaiting = ""
        self._photo_cancelling = False
        if self._photo_is_stale():
            self._photo_clear()
            self._photo_changed()
            return False
        return True

    def on_photo_task_finished(self, kind: str, status: Any) -> None:
        if kind != self._photo_awaiting:
            return
        if not self._end_photo_task():
            return
        reason = {"train": REASON_TRAINED, "preview": REASON_PREVIEWED, "confirm": REASON_CONFIRMED}.get(
            kind, REASON_DISCARDED
        )
        if status is None:
            self._read_photo_status_again(reason)
            return
        self._apply_photo_status(status, reason)

    def on_photo_task_failed(self, kind: str, message: str, status: Any) -> None:
        if not self._is_photo_task(kind):
            return
        if not self._end_photo_task():
            return
        text = str(message or "")
        if kind == "train":
            self._photo_phase = "failed"
            self._photo_message = text
            self._photo_changed()
        elif kind == "preview":
            if status is not None:
                self._photo_revision_id = str(_val(status, "pending_revision_id") or self._photo_revision_id)
            self._photo_phase = "preview_failed"
            self._photo_message = text
            self._photo_changed()
        else:  # confirm / discard: keep the review with the reason, then read the status again
            if status is not None:
                self._apply_photo_status(status, REASON_FAILED)
            self._photo_message = text
            self._photo_changed()

    def on_photo_task_cancelled(self, kind: str, status: Any) -> None:
        if not self._is_photo_task(kind):
            return
        if not self._end_photo_task():
            return
        if self._photo_phase == "":
            self._photo_clear()
            self._photo_changed()
            return
        if status is None:
            self._read_photo_status_again(REASON_CANCELLED)
            return
        self._apply_photo_status(status, REASON_CANCELLED)

    @Slot()
    def photoRetryCheck(self) -> None:
        if self._photo_phase == "check_failed" and not self._photo_awaiting:
            self._photo_clear()
            self._start_mapping_now()

    @Slot()
    def photoTrain(self) -> None:
        if self._photo_phase in ("confirm", "failed") and not self._photo_awaiting:
            self._photo_begin_train()

    @Slot()
    def photoCancelTraining(self) -> None:
        if self._photo_awaiting == "train" and not self._photo_cancelling:
            self._photo_cancelling = True
            self._photo_changed()
            self.photo_cancel_requested.emit()

    @Slot()
    def photoUseModel(self) -> None:
        if self._photo_phase == "review" and not self._photo_awaiting:
            self._photo_awaiting = "confirm"
            self._photo_message = ""
            self._photo_changed()
            self.photo_confirm_requested.emit(self._photo_revision_id, self._photo_scope)

    @Slot()
    def photoDiscardModel(self) -> None:
        if self._photo_phase in ("review", "preview_failed") and not self._photo_awaiting:
            self._photo_awaiting = "discard"
            self._photo_message = ""
            self._photo_changed()
            self.photo_discard_requested.emit(self._photo_revision_id, self._photo_scope)

    @Slot()
    def photoRetryPreview(self) -> None:
        if self._photo_phase == "preview_failed" and not self._photo_awaiting:
            self._photo_begin_preview()

    @Slot()
    def photoRetryTraining(self) -> None:
        self.photoTrain()

    @Slot()
    def photoSkipAois(self) -> None:
        """Map without the AOIs that are not ready; Core excludes them itself."""
        if self._photo_awaiting or not self._photo_skip_offered or self._photo_phase not in (
            "confirm", "failed", "check_failed"
        ):
            return
        self._photo_clear()
        self._photo_changed()
        self._begin_mapping()

    def _can_close(self) -> bool:
        return self._photo_phase not in ("", "checking") and self._photo_awaiting not in (
            "train", "confirm", "discard", "status"
        )

    @Property(bool, notify=photoModelChanged)
    def photoCanClose(self) -> bool:
        """Esc and Close work only when photoCloseDialog() would really close the dialog."""
        return self._can_close()

    @Slot()
    def photoCloseDialog(self) -> None:
        if not self._can_close():
            return  # training ends only with its Cancel; confirm, discard and status finish first
        if self._photo_awaiting == "preview":
            self.photo_cancel_requested.emit()
        self._photo_clear()
        self._photo_changed()

    @Slot(bool)
    def setPhotoOverlapChecked(self, checked: bool) -> None:
        self._photo_overlap_checked = bool(checked)
        self._photo_changed()

    @Property(str, notify=photoModelChanged)
    def photoPhase(self) -> str:
        return self._photo_phase

    @Property(bool, notify=photoModelChanged)
    def photoDialogOpen(self) -> bool:
        return self._photo_phase not in ("", "checking")

    @Property(bool, notify=photoModelChanged)
    def photoBusy(self) -> bool:
        return bool(self._photo_awaiting)

    @Property(str, notify=photoModelChanged)
    def photoReason(self) -> str:
        return self._photo_reason

    @Property(str, notify=photoModelChanged)
    def photoMessage(self) -> str:
        return self._photo_message

    @Property("QVariantList", notify=photoModelChanged)
    def photoRows(self) -> list[dict[str, Any]]:
        return self._photo_rows

    @Property(int, notify=photoModelChanged)
    def photoTotalPhotos(self) -> int:
        return self._photo_total_photos

    @Property(int, notify=photoModelChanged)
    def photoMinutesMin(self) -> int:
        return self._photo_minutes[0]

    @Property(int, notify=photoModelChanged)
    def photoMinutesMax(self) -> int:
        return self._photo_minutes[1]

    @Property(bool, notify=photoModelChanged)
    def photoSkipOffered(self) -> bool:
        return self._photo_skip_offered

    @Property(str, notify=photoModelChanged)
    def photoSkipNames(self) -> str:
        return self._photo_skip_names

    @Property(bool, notify=photoModelChanged)
    def photoOverlapVisible(self) -> bool:
        return self._photo_overlap_visible

    @Property(bool, notify=photoModelChanged)
    def photoOverlapChecked(self) -> bool:
        return self._photo_overlap_checked

    @Property(float, notify=photoModelChanged)
    def photoProgress(self) -> float:
        return self._photo_progress

    @Property(str, notify=photoModelChanged)
    def photoStage(self) -> str:
        return self._photo_stage

    @Property(bool, notify=photoModelChanged)
    def photoCancelling(self) -> bool:
        return self._photo_cancelling

    @Property("QVariantList", notify=photoModelChanged)
    def photoImages(self) -> list[dict[str, Any]]:
        return self._photo_images

    @Property("QVariantList", notify=photoModelChanged)
    def photoReviewRows(self) -> list[dict[str, Any]]:
        return self._photo_review_rows

    @Property(int, notify=photoModelChanged)
    def photoFramesChecked(self) -> int:
        return self._photo_frames_checked

    def _begin_mapping(self) -> None:
        # Feedback before the backend preflight and the run start reply.
        self._mapping_preparing = True
        self._mapping_running = True
        self._mapping_started_at = time.monotonic()
        self._mapping_progress = 0.0
        self._mapping_percent_text = ""
        self._mapping_status_text = self.tr("Preparing AOI mapping…")
        self._mapping_run_ids = frozenset(self._checked_recording_ids)
        self._mapping_done_ids = None
        self.set_error("")
        self.mappingStateChanged.emit()
        self.matching_requested.emit()

    @Slot()
    def openRunMonitor(self) -> None:
        self.open_run_monitor_requested.emit()

    @Slot()
    def openReview(self) -> None:
        self.review_requested.emit()

    @Slot()
    def manageVersions(self) -> None:
        """Open the data panel on this recording's AOI tracking runs and mapping versions."""
        request_data_manager(
            self._page6_current_recording_id, ("aoi_tracking_run", "mapping_version")
        )
