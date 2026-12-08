"""View-model for the QML Epoch Labels page (Q4)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from hmet_analyzer.app.epoch_source_catalog import (
    build_epoch_source_choices,
    epoch_source_choice_key,
)
from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.theme.palette import AOI_DEFAULT, NEUTRAL, cool_tone
from hmet_analyzer.app.viewmodels._base import PageViewModel, same_items
from hmet_analyzer.app.viewmodels._data_manager import request_data_manager
from hmet_analyzer.app.viewmodels.recording_list_model import build_recording_rows
from hmet_analyzer.app.viewmodels.timeline_model import LaneSet, build_event_lanes
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.dto.epoch import (
    EditEpochDesignCommand,
    EpochFactorAssignmentView,
    SaveEpochSectionCommand,
)
from hmet_analyzer.application.dto.sync_preview import (
    PlaybackState,
    SyncPreviewSettingsView,
)


_LIGHT = COLORS["light"]


def _item_val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _catalog_run(recording_id: str, run: Any) -> dict[str, Any]:
    """Normalize one Event run for the shared video x event source menu."""
    algorithm = str(_item_val(run, "algorithm_id") or "event")
    mode = _item_val(run, "source_mode")
    mode = str(getattr(mode, "value", mode) or "").casefold()
    native = "native" in mode or algorithm.casefold() in {"vendor", "vendor_events"}
    return {
        "event_run_id": str(_item_val(run, "event_run_id") or _item_val(run, "run_id") or ""),
        "recording_id": recording_id,
        "source_kind": "NATIVE" if native else "RECOMPUTED",
        "status": str(_item_val(run, "status") or "completed"),
        "algorithm_id": algorithm,
        "created_at_utc": str(_item_val(run, "created_at_utc") or ""),
        "total_events": int(_item_val(run, "total_events") or 0),
    }


class EpochLabelsViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``EpochLabelingPage``'s contract."""

    hold_notifies_when_hidden = True

    # --- Original EpochLabelingPage signals (23) ---
    draft_state_changed = Signal(bool)
    recording_selected = Signal(str)
    analysis_source_changed = Signal(str, str)
    event_source_selected = Signal(str, str, str)
    revision_selected = Signal(object)
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    seek_and_play_requested = Signal(int)
    step_frames_requested = Signal(int)
    design_edit_requested = Signal(object)  # EditEpochDesignCommand
    save_section_requested = Signal(object)
    delete_section_requested = Signal(str)
    finalize_sections_requested = Signal()
    reopen_sections_requested = Signal()
    export_sections_requested = Signal()
    event_run_selected = Signal(object)
    overlay_options_changed = Signal(object)
    mapping_overlay_options_changed = Signal(bool, bool)
    playback_rate_changed = Signal(float)
    page_deactivated = Signal()
    statistics_navigation_requested = Signal()
    gps_entry_requested = Signal()
    epoch_review_requested = Signal()
    marker_dialog_requested = Signal()

    # --- QML notify signals ---
    recordingsChanged = Signal()
    sourceChanged = Signal()
    playbackChanged = Signal()
    frameChanged = Signal()
    designChanged = Signal()
    sectionsChanged = Signal()
    draftChanged = Signal()
    timelineChanged = Signal()
    overlayChanged = Signal()
    headerStateChanged = Signal()
    designBusyChanged = Signal()
    removalPromptChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._video_item: Any = None
        self._recordings: list[dict[str, Any]] = []
        self._raw_recordings: tuple[Any, ...] = ()
        self._selected_recording_id = ""
        self._selected_recording_index = -1
        self._selected_recording_ids_set: set[str] = set()
        self._checked_indexes: list[int] = []
        self._project_id = ""

        self._analysis_sources_by_recording: dict[str, tuple[Any, ...]] = {}
        self._selected_source_by_recording: dict[str, str] = {}
        self._event_run_options_by_recording: dict[str, tuple[Any, ...]] = {}
        self._event_source_by_recording: dict[str, str] = {}
        self._event_run_catalog_errors: set[str] = set()

        self._source: Any = None
        self._frame_timeline: Any = None
        self._total_frames = 0
        self._fps = 30.0
        self._duration_s = 0.0
        self._current_frame = 0
        self._current_time_s = 0.0
        self._playback_state = PlaybackState.EMPTY
        self._playback_rate = 1.0
        self._annotation_context_ready = False

        self._design: Any = None
        # Where an added factor/level goes once saved ("draft", "zone", "review");
        # None while no edit is pending.
        self._design_edit_target: str | None = None
        # A removal that saved work still uses, waiting for the user's answer.
        self._pending_removal: Any = None
        self._removal_prompt: dict[str, Any] = {}
        self._section_revision: Any = None
        self._revision: Any = None
        self._labels: tuple[Any, ...] = ()
        self._marker_controller: Any = None

        self._start_frame = 0
        self._end_frame = 0
        self._draft_dirty = False
        self._draft_edited_section_id: str | None = None
        self._selected_factor_id = ""
        self._selected_level_id = ""
        self._save_state = ""
        self._save_state_text = ""
        self._gps_entry_available = False
        self._gps_entry_unavailable_reason = ""
        self._import_capable = True

        self._settings = SyncPreviewSettingsView()
        self._last_presentation: Any = None
        self._mask_renderer: Any = None
        self._mask_key: tuple[Any, ...] = ()
        self._mask_image: Any = None
        self._show_gaze = True
        self._show_gaze_trail = True
        self._show_events = True
        self._show_mapping = False
        self._show_mask = False
        self._show_semantic = False
        self._show_epochs = True
        self._overlay_label = ""
        self._overlay_meta = ""
        self._gaze_visible = False
        self._gaze_x = 0.5
        self._gaze_y = 0.5
        self._gaze_fixation = False

        self._timeline_events: tuple[Any, ...] = ()
        self._timeline_fixations: tuple[Any, ...] = ()
        self._timeline_aois: tuple[Any, ...] = ()
        self._timeline_lanes: list[dict[str, Any]] = []
        self._timeline_lane_set = LaneSet(self)
        self.timelineChanged.connect(self._publish_timeline_lanes)
        # Synced gaze that needs manual review, as lane blocks (seconds), for one source.
        self._review_blocks_source = ""
        self._review_blocks: list[list[float]] = []
        self._mapping_status_by_recording: dict[str, str] = {}
        self._epoch_status_by_recording: dict[str, str] = {}
        self._epoch_section_count_by_recording: dict[str, int] = {}
        self._synced_by_recording: dict[str, bool] = {}
        self._events_ready_by_recording: dict[str, bool] = {}
        self._explicit_line_by_recording: dict[str, str] = {}
        self._explicit_status_by_recording: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Video item binding
    # ------------------------------------------------------------------
    @Slot(QObject)
    def attach_video_item(self, item: QObject | None) -> None:
        self._video_item = item
        self._paint_presentation()

    def set_mask_renderer(self, renderer: Any) -> None:
        """Inject the Bridge callback that decodes persisted RLE masks."""
        self._mask_renderer = renderer

    # ------------------------------------------------------------------
    # Deep-access helpers (§4.3)
    # ------------------------------------------------------------------
    def mask_overlay_enabled(self) -> bool:
        return self._show_mask

    def semantic_overlay_enabled(self) -> bool:
        return self._show_semantic

    # ------------------------------------------------------------------
    # Public setters/getters matching EpochLabelingPage contract
    # ------------------------------------------------------------------
    def _compose_recording_status(self, rec_id: str) -> tuple[str, str, str]:
        epoch_st = self._epoch_status_by_recording.get(rec_id, "none").lower()
        mapping_st = self._mapping_status_by_recording.get(rec_id, "none").lower()
        sec_count = self._epoch_section_count_by_recording.get(rec_id)
        synced = bool(self._synced_by_recording.get(rec_id))
        has_events = bool(self._events_ready_by_recording.get(rec_id))
        exp_line = self._explicit_line_by_recording.get(rec_id, "")
        exp_status = self._explicit_status_by_recording.get(rec_id, "")

        aoi_detail = (
            self.tr("AOI reviewed")
            if mapping_st == "published"
            else (self.tr("AOI mapped") if mapping_st == "mapped" else "")
        )

        if epoch_st in {"finalized", "done"}:
            line = self.tr("Epoch done · {sec_count}").format(sec_count=sec_count) if sec_count is not None else self.tr("Epoch done")
            parts = [self.tr("Epoch complete")]
            if sec_count is not None:
                parts.append(f"{sec_count} interval{'s' if sec_count != 1 else ''}")
            if aoi_detail:
                parts.append(aoi_detail)
            return line, "done", " · ".join(parts)

        if epoch_st == "needs_review":
            parts = [self.tr("Epoch needs review")]
            if aoi_detail:
                parts.append(aoi_detail)
            return self.tr("Needs review"), "attention", " · ".join(parts)

        if epoch_st == "draft":
            has_secs = sec_count is not None and sec_count > 0
            line = self.tr("Epoch draft · {sec_count}").format(sec_count=sec_count) if has_secs else self.tr("Epoch draft")
            parts = [self.tr("Epoch draft")]
            if has_secs:
                parts.append(f"{sec_count} interval{'s' if sec_count != 1 else ''}")
            if aoi_detail:
                parts.append(aoi_detail)
            return line, "ready", " · ".join(parts)

        if mapping_st == "published":
            return self.tr("AOI reviewed"), "ready", self.tr("AOI reviewed & published · Ready for Epoch labeling")
        if mapping_st == "mapped":
            return self.tr("AOI mapped"), "ready", self.tr("AOI mapped (unreviewed) · Ready for Epoch labeling")
        if exp_line:
            dot = exp_status if exp_status in {"done", "ready", "attention", "error", "running"} else "none"
            return exp_line, dot, exp_line
        if synced:
            return self.tr("Sync · No AOI"), "none", self.tr("External video synced · No AOI mapping yet")
        if has_events:
            return self.tr("Events · No AOI"), "none", self.tr("Eye events ready · No AOI mapping yet")
        return self.tr("No AOI yet"), "none", self.tr("No AOI mapping yet")

    def _apply_recording_statuses(self) -> None:
        if not self._recordings:
            return
        updated: list[dict[str, Any]] = []
        for row in self._recordings:
            entry = dict(row)
            line, dot_status, detail = self._compose_recording_status(str(entry.get("id") or ""))
            entry["line"] = line
            entry["status"] = dot_status
            if detail:
                entry["detail"] = detail
            else:
                entry.pop("detail", None)
            updated.append(entry)
        self._recordings = updated

    def _refresh_recording_rows(self) -> None:
        if not self._recordings:
            return
        self._apply_recording_statuses()
        self.recordingsChanged.emit()

    def set_recordings(
        self,
        recordings: Iterable[Any],
        selected_recording_id: str | None = None,
    ) -> None:
        self._raw_recordings = tuple(recordings or ())
        project_id = next(
            (str(_item_val(r, "project_id")) for r in self._raw_recordings if _item_val(r, "project_id")),
            "",
        )
        if project_id:
            self._project_id = project_id
        for item in self._raw_recordings:
            rec_id = str(_item_val(item, "recording_id") or _item_val(item, "id") or "").strip()
            if not rec_id:
                continue
            mapping_st = str(_item_val(item, "mapping_status") or "").strip().lower()
            if mapping_st and mapping_st != "none":
                if not (mapping_st == "mapped" and self._mapping_status_by_recording.get(rec_id) == "published"):
                    self._mapping_status_by_recording[rec_id] = mapping_st
            epoch_st = str(_item_val(item, "epoch_status") or "").strip().lower()
            if epoch_st and epoch_st != "none":
                self._epoch_status_by_recording[rec_id] = epoch_st
            if bool(_item_val(item, "sync_transfer_available")) or int(_item_val(item, "available_source_count") or 0) > 1:
                self._synced_by_recording[rec_id] = True
            if (
                bool(_item_val(item, "event_run_available"))
                or bool(_item_val(item, "native_events_available"))
                or int(_item_val(item, "event_run_count") or 0) > 0
            ):
                self._events_ready_by_recording[rec_id] = True
            exp_line = str(
                _item_val(item, "epoch_summary")
                or _item_val(item, "line")
                or _item_val(item, "status_text")
                or ""
            ).strip()
            if exp_line:
                self._explicit_line_by_recording[rec_id] = exp_line
            if epoch_st:
                self._explicit_status_by_recording[rec_id] = epoch_st
        self._recordings = build_recording_rows(
            self._raw_recordings,
            line_builder=lambda r: str(
                _item_val(r, "epoch_summary")
                or _item_val(r, "line")
                or _item_val(r, "status_text")
                or ""
            ),
            status_builder=lambda r: str(_item_val(r, "epoch_status") or "none"),
        )
        self._apply_recording_statuses()
        if selected_recording_id is not None:
            self._selected_recording_id = str(selected_recording_id or "")
        elif not self._selected_recording_id and self._recordings:
            self._selected_recording_id = self._recordings[0]["id"]
        valid_ids = {row["id"] for row in self._recordings}
        self._selected_recording_ids_set &= valid_ids
        self._sync_checked_indexes()
        self._sync_selected_index()
        self.recordingsChanged.emit()
        self.sourceChanged.emit()

    def set_recording_stage_statuses(self, summary_recordings: Iterable[Any]) -> None:
        """Update per-recording AOI mapping and Epoch status from Summary rows."""
        items = list(summary_recordings or ())
        if not items:
            self._mapping_status_by_recording.clear()
            self._epoch_status_by_recording.clear()
            self._synced_by_recording.clear()
            self._events_ready_by_recording.clear()
            self._refresh_recording_rows()
            return
        for item in items:
            rec_id = str(_item_val(item, "recording_id") or _item_val(item, "id") or "").strip()
            if not rec_id:
                continue
            mapping_st = str(_item_val(item, "mapping_status") or "").strip().lower()
            if mapping_st:
                self._mapping_status_by_recording[rec_id] = mapping_st
            epoch_st = str(_item_val(item, "epoch_status") or "").strip().lower()
            if epoch_st:
                self._epoch_status_by_recording[rec_id] = epoch_st
            if _item_val(item, "available_source_count") is not None:
                self._synced_by_recording[rec_id] = int(_item_val(item, "available_source_count") or 0) > 1
            if _item_val(item, "event_run_count") is not None or _item_val(item, "native_events_available") is not None:
                self._events_ready_by_recording[rec_id] = (
                    int(_item_val(item, "event_run_count") or 0) > 0
                    or bool(_item_val(item, "native_events_available"))
                )
        self._refresh_recording_rows()

    def set_mapping_runs_by_recording(self, mapping: Mapping[str, Iterable[Any]]) -> None:
        """Reflect discovered AOI mapping runs when full Summary rows haven't arrived yet."""
        for raw_id, runs in (mapping or {}).items():
            rec_id = str(raw_id or "").strip()
            if not rec_id:
                continue
            if tuple(runs or ()):
                if self._mapping_status_by_recording.get(rec_id, "none").lower() != "published":
                    self._mapping_status_by_recording[rec_id] = "mapped"
            elif rec_id not in self._mapping_status_by_recording:
                self._mapping_status_by_recording[rec_id] = "none"
        self._refresh_recording_rows()

    def mark_recording_mapping_published(self, recording_id: str) -> None:
        """Update a recording live right after AOI Review publish completes."""
        rec_id = str(recording_id or "").strip()
        if not rec_id:
            return
        self._mapping_status_by_recording[rec_id] = "published"
        self._refresh_recording_rows()

    def mark_recording_mapped(self, recording_id: str) -> None:
        """Update a recording live right after AOI mapping completes."""
        rec_id = str(recording_id or "").strip()
        if not rec_id:
            return
        if self._mapping_status_by_recording.get(rec_id, "none").lower() != "published":
            self._mapping_status_by_recording[rec_id] = "mapped"
            self._refresh_recording_rows()

    def _sync_checked_indexes(self) -> None:
        self._checked_indexes = [
            index
            for index, row in enumerate(self._recordings)
            if row["id"] in self._selected_recording_ids_set
        ]

    def select_recording(self, recording_id: str | None) -> None:
        target = str(recording_id or "")
        if target != self._selected_recording_id:
            self._selected_recording_id = target
            self._reset_draft()
            self._sync_selected_index()
            self.recordingsChanged.emit()
            self.sourceChanged.emit()

    def _reset_draft(self) -> None:
        self._draft_edited_section_id = None
        self._start_frame = 0
        self._end_frame = 0
        self._set_draft_dirty(False)
        self.draftChanged.emit()
        self.sectionsChanged.emit()

    def _sync_selected_index(self) -> None:
        idx = -1
        for i, row in enumerate(self._recordings):
            if row["id"] == self._selected_recording_id:
                idx = i
                break
        self._selected_recording_index = idx

    def selected_recording_ids(self) -> tuple[str, ...]:
        if self._selected_recording_ids_set:
            return tuple(sorted(self._selected_recording_ids_set))
        return (self._selected_recording_id,) if self._selected_recording_id else ()

    def set_selected_recording_ids(self, recording_ids: Iterable[str]) -> None:
        self._selected_recording_ids_set = {str(x) for x in (recording_ids or ()) if x}
        self._sync_checked_indexes()
        self.recordingsChanged.emit()

    def set_analysis_sources_by_recording(self, sources_by_recording: Mapping[str, Iterable[Any]]) -> None:
        self._analysis_sources_by_recording = {
            str(k): tuple(v or ()) for k, v in (sources_by_recording or {}).items()
        }
        for rec_id, sources in self._analysis_sources_by_recording.items():
            self._synced_by_recording[rec_id] = any(
                (
                    str(_item_val(s, "source_id") or "").startswith("sync:")
                    or str(_item_val(s, "kind") or "") == "synced_external"
                )
                and bool(_item_val(s, "available", True))
                for s in sources
            )
        self._refresh_recording_rows()
        self.sourceChanged.emit()

    def set_event_run_options_for_recording(
        self,
        _project_id: str,
        recording_id: str,
        options: Iterable[Any],
        selected_run_id: str | None = None,
    ) -> None:
        rec_id = str(recording_id or "")
        self._event_run_options_by_recording[rec_id] = tuple(options or ())
        self._event_run_catalog_errors.discard(rec_id)
        if selected_run_id is not None:
            self._event_source_by_recording[rec_id] = str(selected_run_id)
        self.sourceChanged.emit()

    def set_event_run_catalog_error(self, _project_id: str, recording_id: str, error: Any = None) -> None:
        self._event_run_catalog_errors.add(str(recording_id or ""))
        if error:
            self.set_error(str(getattr(error, "message", error)))
        self.sourceChanged.emit()

    def clear_event_run_catalog(self, recording_id: str | None = None) -> None:
        if recording_id is None:
            self._event_run_options_by_recording.clear()
            self._event_run_catalog_errors.clear()
        else:
            rec_id = str(recording_id or "")
            self._event_run_options_by_recording.pop(rec_id, None)
            self._event_run_catalog_errors.discard(rec_id)
        self.sourceChanged.emit()

    def bind_marker_controller(self, controller: Any) -> None:
        self._marker_controller = controller

    def set_gps_entry_available(self, available: bool, reason: str = "") -> None:
        self._gps_entry_available = bool(available)
        self._gps_entry_unavailable_reason = str(reason or "")
        self.headerStateChanged.emit()

    def _same_design(self, design: Any) -> bool:
        """Revision updates re-send the design they carry; an equal one changes nothing."""
        return design is not None and self._design is not None and design == self._design

    def set_experiment_design(self, design: Any) -> None:
        if self._same_design(design):
            return
        self._design = design
        active = self._active_factors()
        if active:
            if not any(f.factor_id == self._selected_factor_id for f in active):
                self._selected_factor_id = active[0].factor_id
            self._ensure_valid_level()
        else:
            self._selected_factor_id = ""
            self._selected_level_id = ""
        self.designChanged.emit()
        self.draftChanged.emit()

    def set_section_revision(self, revision: Any) -> None:
        self._section_revision = revision
        if revision is not None and getattr(revision, "design", None) is not None:
            self.set_experiment_design(revision.design)
        known = {str(getattr(sec, "section_id", "")) for sec in getattr(revision, "sections", ()) or ()}
        if self._draft_edited_section_id not in known:
            self._draft_edited_section_id = None
        if revision is not None:
            rec_id = str(getattr(revision, "recording_id", "") or self._selected_recording_id or "").strip()
            if rec_id:
                status = str(getattr(revision, "status", "") or "").strip().lower()
                sec_count = len(tuple(getattr(revision, "sections", ()) or ()))
                self._epoch_section_count_by_recording[rec_id] = sec_count
                if status == "finalized":
                    self._epoch_status_by_recording[rec_id] = "finalized"
                elif status == "needs_review":
                    self._epoch_status_by_recording[rec_id] = "needs_review"
                elif status == "draft" and sec_count > 0:
                    self._epoch_status_by_recording[rec_id] = "draft"
                else:
                    self._epoch_status_by_recording[rec_id] = "none"
                self._refresh_recording_rows()
        self._rebuild_timeline_lanes()
        self._paint_presentation()
        self.sectionsChanged.emit()
        self.draftChanged.emit()
        self.headerStateChanged.emit()

    def set_export_result(self, result: Any) -> None:
        if result is None:
            return
        self._save_state_text = self.tr("Exported: {result}").format(result=getattr(result, 'export_dir', ''))
        self.set_notice(self._save_state_text)
        self.draftChanged.emit()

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
        self.timelineChanged.emit()

    def set_source(self, source: Any) -> None:
        self._source = source
        if source is not None:
            self._total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
            fps = float(getattr(source, "fps", 0.0) or 0.0)
            self._fps = fps if fps > 0 else 30.0
            dur_us = int(getattr(source, "duration_us", 0) or 0)
            self._duration_s = dur_us / 1_000_000.0 if dur_us > 0 else (self._total_frames / self._fps if self._total_frames else 0.0)
            rec_id = str(getattr(source, "recording_id", "") or "")
            project_id = str(getattr(source, "project_id", "") or "")
            if project_id:
                self._project_id = project_id
            if rec_id:
                if rec_id != self._selected_recording_id:
                    self._reset_draft()
                self._selected_recording_id = rec_id
                self._selected_source_by_recording[rec_id] = str(
                    getattr(source, "analysis_source_id", "original_scene") or "original_scene"
                )
                self._sync_selected_index()
                self.recordingsChanged.emit()
        else:
            self._total_frames = 0
            self._duration_s = 0.0
        self._last_presentation = None
        self._rebuild_timeline_lanes()
        self.sourceChanged.emit()
        self.frameChanged.emit()
        self.timelineChanged.emit()

    def set_annotation_context_ready(self, ready: bool) -> None:
        self._annotation_context_ready = bool(ready)
        self.draftChanged.emit()

    def set_video_source(self, source: Any) -> None:
        self.set_source(source)

    def set_review_blocks(self, source_id: str, blocks: Iterable[Any]) -> None:
        """Time ranges where the synced gaze of ``source_id`` needs manual review.

        The gaze marker looks the same there; this lane is where the review
        status is shown.
        """
        self._review_blocks_source = str(source_id or "")
        self._review_blocks = [list(block) for block in (blocks or ())]
        self._rebuild_timeline_lanes()

    def _review_lane(self) -> dict[str, Any] | None:
        current = str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene")
        if not self._review_blocks or current != self._review_blocks_source:
            return None
        return {"name": self.tr("Needs review"), "color": _LIGHT["data-5"], "blocks": self._review_blocks}

    def set_labels(self, labels: Iterable[Any]) -> None:
        self._labels = tuple(labels or ())
        self.sectionsChanged.emit()

    def set_revision(self, revision: Any) -> None:
        self._revision = revision
        self.sectionsChanged.emit()

    def set_event_runs(self, event_runs: Iterable[Any], selected_id: str | None = None) -> None:
        rec_id = self._selected_recording_id
        self._event_run_options_by_recording[rec_id] = tuple(event_runs or ())
        if selected_id is not None:
            self._event_source_by_recording[rec_id] = str(selected_id)
        self.sourceChanged.emit()

    def set_settings(self, settings: Any) -> None:
        if not isinstance(settings, SyncPreviewSettingsView):
            return
        self._settings = settings
        self._show_gaze = settings.gaze_overlay_enabled
        self._show_gaze_trail = settings.gaze_trail_enabled
        self._show_events = settings.event_overlay_enabled
        if self._source is not None and self._selected_recording_id:
            self._event_source_by_recording[self._selected_recording_id] = str(
                settings.selected_event_run_id or NATIVE_EVENT_RUN_ID
            )
        self._paint_presentation()
        self.sourceChanged.emit()
        self.overlayChanged.emit()

    def set_overlay_window(self, *_args: Any, **_kwargs: Any) -> None:
        self.overlayChanged.emit()

    def set_presentation(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        frame_index = max(0, int(getattr(frame, "frame_index", 0)))
        self._current_frame = frame_index
        time_us = getattr(presentation, "frame_time_us", None)
        if time_us is not None:
            self._current_time_s = float(time_us) / 1_000_000.0
        else:
            self._current_time_s = frame_index / max(1.0, self._fps)
        self._overlay_meta = self.tr("Frame {frame_index:06d}").format(frame_index=frame_index)
        self._last_presentation = presentation
        self._paint_presentation()
        self.frameChanged.emit()

    @staticmethod
    def _sample_point(sample: Any) -> tuple[float, float, bool] | None:
        x, y = _item_val(sample, "gaze_x"), _item_val(sample, "gaze_y")
        if x is None or y is None:
            return None
        return (float(x), float(y), bool(_item_val(sample, "gaze_valid", True)))

    def _paint_presentation(self) -> None:
        presentation = self._last_presentation
        if presentation is None:
            return
        labels: list[str] = []
        if self._show_events and getattr(presentation, "event_label", None):
            labels.append(str(presentation.event_label))
        if self._show_epochs:
            labels.extend(self._active_section_labels(self._current_frame))
        self._overlay_label = " · ".join(labels)
        if self._video_item is not None:
            self._video_item.set_frame(presentation.frame)
            overlays: dict[str, Any] = {}
            sample = getattr(presentation, "primary_sample", None)
            gaze = self._sample_point(sample) if sample is not None else getattr(presentation, "gaze", None)
            if self._show_gaze and gaze is not None:
                overlays["gaze"] = gaze
                if bool(getattr(sample, "manual_review_required", False)):
                    overlays["gaze_manual_review_required"] = True
            if self._show_gaze_trail:
                samples = getattr(presentation, "trail_samples", None)
                if samples is not None:
                    trail = [point for point in map(self._sample_point, samples) if point is not None]
                else:
                    trail = list(getattr(presentation, "gaze_trail", None) or ())
                if trail:
                    overlays["gaze_trail"] = trail
            masks = tuple(getattr(presentation, "mapping_masks", ()) or ())
            if self._show_mask and masks:
                if masks != self._mask_key:
                    self._mask_key = masks
                    self._mask_image = self._mask_renderer(masks) if self._mask_renderer else None
                if self._mask_image is not None:
                    overlays["mask_image"] = self._mask_image
            if self._show_semantic:
                semantic = getattr(presentation, "semantic_annotations", None)
                if semantic:
                    overlays["semantic_annotations"] = semantic
            self._video_item.set_overlays(overlays)
        self.overlayChanged.emit()

    def _condition_names(self) -> dict[str, tuple[str, str]]:
        return {
            str(getattr(condition, "condition_id", "")): (
                str(getattr(condition, "display_name", "") or ""),
                cool_tone(getattr(condition, "color_hex", ""), default=NEUTRAL),
            )
            for condition in getattr(self._section_revision, "conditions", ()) or ()
        }

    def _active_section_labels(self, frame_index: int) -> list[str]:
        names = self._condition_names()
        return [
            names.get(str(getattr(section, "condition_id", "")), ("", ""))[0]
            for section in getattr(self._section_revision, "sections", ()) or ()
            if int(getattr(section, "start_frame_idx", 0)) <= frame_index <= int(getattr(section, "end_frame_idx", -1))
            and names.get(str(getattr(section, "condition_id", "")), ("", ""))[0]
        ]

    # Tab switches between the Epoch pages re-send cached snapshots; an
    # identical one keeps the current lanes instead of rebuilding them.
    def set_timeline_events(self, events: Iterable[Any]) -> None:
        events = tuple(events or ())
        if events and same_items(self._timeline_events, events):
            return
        self._timeline_events = events
        self._rebuild_timeline_lanes()

    def set_timeline_fixations(self, fixations: Iterable[Any]) -> None:
        fixations = tuple(fixations or ())
        if fixations and same_items(self._timeline_fixations, fixations):
            return
        self._timeline_fixations = fixations
        self._rebuild_timeline_lanes()

    def set_timeline_aois(self, aois: Iterable[Any]) -> None:
        aois = tuple(aois or ())
        if aois and same_items(self._timeline_aois, aois):
            return
        self._timeline_aois = aois
        self._rebuild_timeline_lanes()

    def set_playback_state(self, state: Any) -> None:
        value = getattr(state, "value", state)
        try:
            self._playback_state = PlaybackState(str(value).lower())
        except ValueError:
            self._playback_state = PlaybackState.EMPTY
        self.playbackChanged.emit()
        self._note_playback_loading(self._playback_state == PlaybackState.LOADING)

    def set_save_state(self, state: Any) -> None:
        value = getattr(state, "value", state)
        self._save_state = str(value).upper()
        messages = {"SAVING": self.tr("Saving…"), "SAVED": self.tr("Saved"), "CONFLICT": self.tr("Version conflict")}
        self._save_state_text = messages.get(self._save_state, "")
        if self._save_state == "SAVED":
            self._draft_edited_section_id = None
            self._set_draft_dirty(False)
            self.sectionsChanged.emit()
        self.draftChanged.emit()
        self.headerStateChanged.emit()

    def set_import_capability(self, available: bool, _reason: str = "") -> None:
        self._import_capable = bool(available)
        self.headerStateChanged.emit()

    def begin_add_label(self) -> None:
        self._draft_edited_section_id = None
        self._start_frame = self._current_frame
        self._end_frame = self._current_frame
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    def set_draft_label(self, factor_id: str, level_id: str) -> None:
        self._selected_factor_id = str(factor_id or "")
        self._selected_level_id = str(level_id or "")
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    def set_draft_range(self, start_frame: int, end_frame: int) -> None:
        self._start_frame = max(0, int(start_frame))
        self._end_frame = max(self._start_frame, int(end_frame))
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    def resizeEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def eventFilter(self, *_args: Any) -> bool:  # noqa: N802
        return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _set_draft_dirty(self, dirty: bool) -> None:
        flag = bool(dirty)
        if flag != self._draft_dirty:
            self._draft_dirty = flag
            self.draft_state_changed.emit(flag)

    def _active_factors(self) -> list[Any]:
        if self._design is None:
            return []
        return sorted(
            [f for f in getattr(self._design, "factors", ()) if getattr(f, "active", True)],
            key=lambda f: (getattr(f, "order", 0), getattr(f, "factor_id", "")),
        )

    def _ensure_valid_level(self) -> None:
        factor = next((f for f in self._active_factors() if f.factor_id == self._selected_factor_id), None)
        if factor is None:
            self._selected_level_id = ""
            return
        levels = sorted(
            [lv for lv in getattr(factor, "levels", ()) if getattr(lv, "active", True)],
            key=lambda lv: (getattr(lv, "order", 0), getattr(lv, "level_id", "")),
        )
        if not any(lv.level_id == self._selected_level_id for lv in levels):
            self._selected_level_id = levels[0].level_id if levels else ""

    def _rebuild_timeline_lanes(self) -> None:
        if self._defer_until_shown("timeline_lanes", self._rebuild_timeline_lanes):
            return
        lanes = build_event_lanes(self._timeline_events)
        mapped: list[list[float]] = []
        fixation_blocks: list[list[float]] = []
        for fixation in self._timeline_fixations:
            onset, offset = _item_val(fixation, "onset_us"), _item_val(fixation, "offset_us")
            if onset is None or offset is None:
                continue
            block = [float(onset) / 1_000_000.0, float(offset) / 1_000_000.0]
            fixation_blocks.append(block)
            decision = str(_item_val(fixation, "effective_decision") or "AUTO").upper()
            aoi_id = _item_val(fixation, "effective_aoi_id") or _item_val(fixation, "automatic_aoi_id")
            if aoi_id and decision not in {"UNASSIGNED", "MANUAL_UNASSIGNED", "NON_FIXATION"}:
                mapped.append(block)
        if not lanes[0]["blocks"]:
            lanes[0]["blocks"] = fixation_blocks
        lanes.append({"name": "AOI", "color": AOI_DEFAULT, "blocks": mapped})
        if self._show_epochs:
            epochs: list[list[float]] = []
            for sec in getattr(self._section_revision, "sections", ()) or ():
                s_us = getattr(sec, "start_time_us", None)
                e_us = getattr(sec, "end_time_exclusive_us", None)
                if s_us is not None and e_us is not None:
                    epochs.append([s_us / 1_000_000.0, e_us / 1_000_000.0])
                else:
                    sf = getattr(sec, "start_frame_idx", 0)
                    ef = getattr(sec, "end_frame_idx", 0)
                    epochs.append([sf / max(1.0, self._fps), (ef + 1) / max(1.0, self._fps)])
            lanes.extend(self._epoch_lanes(epochs))
        if (review_lane := self._review_lane()) is not None:
            lanes.append(review_lane)
        self._timeline_lanes = lanes
        self.timelineChanged.emit()

    def _epoch_lanes(self, blocks: list[Any]) -> list[dict[str, Any]]:
        """Epoch timeline lanes: one lane, or one per factor when several are used.

        Intervals of different factors may overlap (a frame-labelled task phase
        inside a GPS road zone), so each factor gets its own row; ``blocks``
        line up with the revision's sections.
        """
        sections = list(getattr(self._section_revision, "sections", ()) or ())
        factor_by_condition = {
            str(getattr(c, "condition_id", "")): str(getattr(a[0], "factor_id", "") or "")
            for c in (getattr(self._section_revision, "conditions", ()) or ())
            if (a := tuple(getattr(c, "assignments", ()) or ()))
        }
        grouped: dict[str, list[Any]] = {}
        for section, block in zip(sections, blocks):
            factor = factor_by_condition.get(str(getattr(section, "condition_id", "") or ""), "")
            grouped.setdefault(factor, []).append(block)
        if len(grouped) <= 1:
            return [{"name": self.tr("Epoch"), "color": _LIGHT["primary"], "blocks": list(blocks)}]
        design = self._design or getattr(self._section_revision, "design", None)
        factors = list(getattr(design, "factors", ()) or ())
        order = {str(getattr(f, "factor_id", "")): i for i, f in enumerate(factors)}
        names = {str(getattr(f, "factor_id", "")): str(getattr(f, "display_name", "") or "") for f in factors}
        return [
            {
                "name": names.get(factor) or self.tr("Epoch"),
                "color": _LIGHT["primary"],
                "blocks": items,
            }
            for factor, items in sorted(grouped.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0]))
        ]

    def _epoch_time_bounds(self, start: int, end: int) -> tuple[int | None, int | None, str]:
        if self._frame_timeline is not None:
            start_time = self._frame_timeline.time_for_frame(start)
            end_time = self._frame_timeline.time_for_frame(end)
            durations = getattr(self._frame_timeline, "frame_durations_us", ())
            if start_time is not None and end_time is not None and end < len(durations):
                end_exclusive = end_time + durations[end]
                quality = (
                    "indexed"
                    if getattr(self._frame_timeline, "source", "") == "ffprobe_best_effort_pts"
                    else "cfr_derived"
                )
                return int(start_time), int(end_exclusive), quality
        fps = self._fps if self._fps > 0 else 30.0
        return int(round(start * 1_000_000.0 / fps)), int(round((end + 1) * 1_000_000.0 / fps)), "cfr_derived"

    # ------------------------------------------------------------------
    # Workflow guard hints (see PageViewModel guard API)
    # ------------------------------------------------------------------
    def _save_busy(self) -> bool:
        """Loading or saving: nothing for the user to fix, so Save is plainly disabled."""
        return (
            self._source is None
            or not self._annotation_context_ready
            or self._total_frames <= 0
            or self._save_state == "SAVING"
        )

    def _save_block_reason(self) -> str:
        """Guard key when a save is blocked by something the user can fix, else ""."""
        if self._save_busy():
            return ""
        if self.isFinalized:
            return "finalized"
        if (
            self._design is None
            or not getattr(self._design, "design_revision_id", None)
            or not self._active_factors()
        ):
            return "no_design"
        if not self._selected_factor_id or not self._selected_level_id:
            return "pick_level"
        if self._start_frame > self._end_frame:
            return "frame_order"
        if self._end_frame >= self._total_frames:
            return "frame_range"
        return ""

    def _finalize_block_reason(self) -> str:
        """Guard key when marking the recording complete is blocked by a fixable cause, else ""."""
        if not self._annotation_context_ready or self._save_state == "SAVING" or self.isFinalized:
            return ""
        if not bool(getattr(self._section_revision, "sections", ()) or ()):
            return "no_sections"
        return ""

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == "finalized":
            return (
                self.tr("Recording is locked"),
                self.tr("This recording is marked complete, so its intervals are locked. Click Reopen to edit it."),
            )
        if key == "no_design":
            return (
                self.tr("Add a factor first"),
                self.tr(
                    "Open the Factor list and use + Add factor at its bottom, then add its "
                    "levels in the Level list. Every recording of the project shares them."
                ),
            )
        if key == "pick_level":
            return (
                self.tr("Choose a factor and a level"),
                self.tr(
                    "Pick the Factor and Level of this interval in the panel on the right. "
                    "Saved conditions follow A1, A2, B1… coding."
                ),
            )
        if key == "frame_order":
            return (
                self.tr("Fix the frame range"),
                self.tr("The start frame is after the end frame. Move the start frame back or the end frame forward."),
            )
        if key == "frame_range":
            return (
                self.tr("Fix the frame range"),
                self.tr("The end frame is past the last frame of this recording. Set the end frame to {last} or lower.").format(
                    last=max(0, self._total_frames - 1)
                ),
            )
        if key == "no_sections":
            return (
                self.tr("Save an interval first"),
                self.tr("Save at least one interval, then mark the recording complete. Completing locks the saved intervals."),
            )
        return super()._guard_text(key)

    def _guard_action(self, key: str) -> tuple[str, str]:
        if key == "no_design":
            return self.tr("Add factor"), "#add-factor"
        return super()._guard_action(key)

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------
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

    @Property(float, notify=playbackChanged)
    def playbackRate(self) -> float:
        return self._playback_rate

    @Property(int, notify=playbackChanged)
    def speedIndex(self) -> int:
        rates = (0.5, 1.0, 2.0)
        return min(range(len(rates)), key=lambda i: abs(self._playback_rate - rates[i]))

    @Property(int, notify=frameChanged)
    def currentFrame(self) -> int:
        return self._current_frame

    @Property(int, notify=frameChanged)
    def totalFrames(self) -> int:
        return self._total_frames

    @Property(float, notify=frameChanged)
    def currentTimeSeconds(self) -> float:
        return self._current_time_s

    @Property(float, notify=frameChanged)
    def durationSeconds(self) -> float:
        return self._duration_s

    @Property(int, notify=draftChanged)
    def startFrame(self) -> int:
        return self._start_frame

    @Property(int, notify=draftChanged)
    def endFrame(self) -> int:
        return self._end_frame

    @Property(str, notify=draftChanged)
    def saveStateText(self) -> str:
        return self._save_state_text

    @Property(bool, notify=draftChanged)
    def canSave(self) -> bool:
        # Only loading / saving disable Save; a fixable block stays clickable (saveBlocked).
        return not self._save_busy()

    @Property(bool, notify=draftChanged)
    def saveBlocked(self) -> bool:
        return bool(self._save_block_reason())

    @Property(bool, notify=draftChanged)
    def isEditingSection(self) -> bool:
        return bool(self._draft_edited_section_id)

    @Property(str, notify=draftChanged)
    def saveButtonText(self) -> str:
        return self.tr("Update epoch") if self._draft_edited_section_id else self.tr("Save epoch")

    @Property("QVariantList", notify=designChanged)
    def factorOptions(self) -> list[dict[str, str]]:
        return [
            {"value": f.factor_id, "text": f.display_name}
            for f in self._active_factors()
        ]

    @Property(str, notify=draftChanged)
    def selectedFactorId(self) -> str:
        return self._selected_factor_id

    @Property("QVariantList", notify=draftChanged)
    def levelOptions(self) -> list[dict[str, str]]:
        factor = next((f for f in self._active_factors() if f.factor_id == self._selected_factor_id), None)
        if factor is None:
            return []
        return [
            {"value": lv.level_id, "text": lv.display_name}
            for lv in sorted(
                [item for item in getattr(factor, "levels", ()) if getattr(item, "active", True)],
                key=lambda item: (getattr(item, "order", 0), getattr(item, "level_id", "")),
            )
        ]

    @Property(str, notify=draftChanged)
    def selectedLevelId(self) -> str:
        return self._selected_level_id

    @Property(int, notify=designChanged)
    def designFactorCount(self) -> int:
        return len(self._active_factors())

    @Property(int, notify=designChanged)
    def designLevelCount(self) -> int:
        return sum(
            1
            for factor in self._active_factors()
            for level in getattr(factor, "levels", ())
            if getattr(level, "active", True)
        )

    @Property(str, notify=designChanged)
    def designSummary(self) -> str:
        factors = self._active_factors()
        if not factors:
            return self.tr("No design")
        cond_count = sum(len([lv for lv in f.levels if lv.active]) for f in factors)
        return self.tr("{factors} factor(s) · {cond_count} level(s)").format(factors=len(factors), cond_count=cond_count)

    @Property("QVariantList", notify=sectionsChanged)
    def savedSections(self) -> list[dict[str, Any]]:
        if self._section_revision is None:
            return []
        names = self._condition_names()
        out: list[dict[str, Any]] = []
        sections = sorted(
            getattr(self._section_revision, "sections", ()) or (),
            key=lambda item: (int(getattr(item, "start_frame_idx", 0)), int(getattr(item, "end_frame_idx", 0))),
        )
        for sec in sections:
            sec_id = str(getattr(sec, "section_id", "") or "")
            sf = int(getattr(sec, "start_frame_idx", 0))
            ef = int(getattr(sec, "end_frame_idx", 0))
            name, color = names.get(str(getattr(sec, "condition_id", "")), ("", "#64748B"))
            out.append(
                {
                    "id": sec_id,
                    "label": name or sec_id,
                    "color": color,
                    "range": f"{sf} – {ef}",
                    "startFrame": sf,
                    "endFrame": ef,
                    "gps": str(getattr(sec, "origin", "") or "") == "gps_geofence",
                    "editing": sec_id == self._draft_edited_section_id,
                }
            )
        return out

    @Property(bool, notify=headerStateChanged)
    def isFinalized(self) -> bool:
        status = getattr(self._section_revision, "status", "")
        return self._section_revision is not None and str(getattr(status, "value", status)) == "FINALIZED"

    @Property(bool, notify=headerStateChanged)
    def canFinalize(self) -> bool:
        return self._annotation_context_ready and self._save_state != "SAVING"

    @Property(bool, notify=headerStateChanged)
    def finalizeBlocked(self) -> bool:
        return bool(self._finalize_block_reason())

    @Property(bool, notify=headerStateChanged)
    def gpsEntryAvailable(self) -> bool:
        return self._gps_entry_available

    @Property("QVariantList", notify=sourceChanged)
    def eventRunOptions(self) -> list[dict[str, str]]:
        return [
            {
                "value": choice.key,
                "text": choice.label,
                "detail": choice.detail,
                "stamp": choice.stamp,
                "tooltip": choice.tooltip,
                "disabled": not choice.available,
            }
            for choice in self._source_choices()
        ]

    def _source_choices(self) -> tuple[Any, ...]:
        rec_id = self._selected_recording_id
        runs = tuple(
            _catalog_run(rec_id, run)
            for run in self._event_run_options_by_recording.get(rec_id, ())
        )
        return build_epoch_source_choices(
            rec_id,
            self._analysis_sources_by_recording.get(rec_id, ()),
            runs,
            rec_id in self._event_run_catalog_errors,
        )

    @Property(str, notify=sourceChanged)
    def selectedEventRunId(self) -> str:
        rec_id = self._selected_recording_id
        key = epoch_source_choice_key(
            self._selected_source_by_recording.get(rec_id, "original_scene"),
            self._event_source_by_recording.get(rec_id, NATIVE_EVENT_RUN_ID),
        )
        choices = self._source_choices()
        return key if any(c.key == key and c.available for c in choices) else "original_scene"

    @Property("QVariantList", notify=timelineChanged)
    def timelineLanes(self) -> list[dict[str, Any]]:
        return self._timeline_lanes

    @Property(QObject, constant=True)
    def timelineLaneSet(self) -> QObject:
        """The lanes as a Python object for the Timeline (no QML conversion)."""
        return self._timeline_lane_set

    def _publish_timeline_lanes(self) -> None:
        self._timeline_lane_set.set_lanes(self._timeline_lanes)

    @Property(bool, notify=overlayChanged)
    def showGaze(self) -> bool:
        return self._show_gaze

    @Property(bool, notify=overlayChanged)
    def showGazeTrail(self) -> bool:
        return self._show_gaze_trail

    @Property(bool, notify=overlayChanged)
    def showEvents(self) -> bool:
        return self._show_events

    @Property(bool, notify=overlayChanged)
    def showMapping(self) -> bool:
        return self._show_mapping

    @Property(bool, notify=overlayChanged)
    def showEpochs(self) -> bool:
        return self._show_epochs

    @Property(bool, notify=overlayChanged)
    def showMask(self) -> bool:
        return self._show_mask

    @Property(bool, notify=overlayChanged)
    def showSemantic(self) -> bool:
        return self._show_semantic

    @Property(str, notify=overlayChanged)
    def overlayLabel(self) -> str:
        return self._overlay_label

    @Property(str, notify=overlayChanged)
    def overlayMeta(self) -> str:
        return self._overlay_meta

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def activateRecording(self, index: int) -> None:
        if 0 <= index < len(self._recordings):
            rec_id = self._recordings[index]["id"]
            self.select_recording(rec_id)
            self.recording_selected.emit(rec_id)

    @Slot("QVariantList")
    def setCheckedIndexes(self, indexes: list[int]) -> None:
        self._checked_indexes = [int(i) for i in (indexes or ())]
        self._selected_recording_ids_set = {
            self._recordings[i]["id"]
            for i in self._checked_indexes
            if 0 <= i < len(self._recordings)
        }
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
        self.playback_rate_changed.emit(self._playback_rate)
        self.playbackChanged.emit()

    @Slot()
    def setInFrame(self) -> None:
        self._start_frame = self._current_frame
        if self._end_frame < self._start_frame:
            self._end_frame = self._start_frame
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    @Slot()
    def setOutFrame(self) -> None:
        self._end_frame = max(self._start_frame, self._current_frame)
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    @Slot(int)
    def setStartFrame(self, frame: int) -> None:
        self._start_frame = max(0, int(frame))
        self._end_frame = max(self._end_frame, self._start_frame)
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    @Slot(int)
    def setEndFrame(self, frame: int) -> None:
        self._end_frame = max(self._start_frame, int(frame))
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    @Slot(str)
    def selectFactor(self, factor_id: str) -> None:
        self._selected_factor_id = str(factor_id or "")
        self._ensure_valid_level()
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    @Slot(str)
    def selectLevel(self, level_id: str) -> None:
        self._selected_level_id = str(level_id or "")
        self._set_draft_dirty(True)
        self.draftChanged.emit()

    @Slot(str)
    def selectEventRun(self, choice_key: str) -> None:
        """Select one video x event source from the shared Epoch menu."""
        rec_id = self._selected_recording_id
        choice = next((c for c in self._source_choices() if c.key == choice_key), None)
        if not rec_id or choice is None or not choice.available:
            self.sourceChanged.emit()
            return
        current_source = self._selected_source_by_recording.get(rec_id, "original_scene")
        current_event = self._event_source_by_recording.get(rec_id, NATIVE_EVENT_RUN_ID)
        if choice.key == epoch_source_choice_key(current_source, current_event):
            return
        if self._draft_edited_section_id or self._draft_dirty:
            self.set_error(self.tr("The current Epoch draft is not saved. Save or discard it before switching the data source."))
            self.sourceChanged.emit()
            return
        self._selected_source_by_recording[rec_id] = choice.source_id
        self._event_source_by_recording[rec_id] = choice.event_run_id
        self.sourceChanged.emit()
        def start() -> None:
            if choice.source_id != current_source:
                self.analysis_source_changed.emit(rec_id, choice.source_id)
            self.event_source_selected.emit(rec_id, choice.source_id, choice.event_run_id)
            if choice.source_id == "original_scene":
                run_id = None if choice.event_run_id == NATIVE_EVENT_RUN_ID else choice.event_run_id
                self.event_run_selected.emit(run_id)

        if choice.source_id != current_source:
            self._switch_after_paint(start)
        else:
            start()

    def _update_overlay_settings(self, **changes: Any) -> None:
        self._settings = replace(self._settings, **changes)
        self._show_gaze = self._settings.gaze_overlay_enabled
        self._show_gaze_trail = self._settings.gaze_trail_enabled
        self._show_events = self._settings.event_overlay_enabled
        self._paint_presentation()
        self.overlayChanged.emit()
        self.overlay_options_changed.emit(self._settings)

    @Slot()
    def toggleGaze(self) -> None:
        self._update_overlay_settings(gaze_overlay_enabled=not self._show_gaze)

    @Slot()
    def toggleGazeTrail(self) -> None:
        self._update_overlay_settings(gaze_trail_enabled=not self._show_gaze_trail)

    @Slot()
    def toggleEvents(self) -> None:
        self._update_overlay_settings(event_overlay_enabled=not self._show_events)

    @Slot()
    def toggleMapping(self) -> None:
        self._show_mapping = not self._show_mapping
        self.overlayChanged.emit()

    @Slot()
    def toggleEpochs(self) -> None:
        self._show_epochs = not self._show_epochs
        self._rebuild_timeline_lanes()
        self._paint_presentation()
        self.overlayChanged.emit()

    @Slot()
    def toggleMask(self) -> None:
        self._show_mask = not self._show_mask
        self.mapping_overlay_options_changed.emit(self._show_mask, self._show_semantic)
        self._paint_presentation()
        self.overlayChanged.emit()

    @Slot()
    def toggleSemantic(self) -> None:
        self._show_semantic = not self._show_semantic
        self.mapping_overlay_options_changed.emit(self._show_mask, self._show_semantic)
        self._paint_presentation()
        self.overlayChanged.emit()

    @Slot()
    def saveEpoch(self) -> None:
        if reason := self._save_block_reason():
            self._show_guard(reason)
            return
        if not self.canSave:
            return
        project_id = str(getattr(self._source, "project_id", "") or "")
        start_time_us, end_time_exclusive_us, time_quality = self._epoch_time_bounds(
            self._start_frame, self._end_frame
        )
        source_id = str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene")
        cmd = SaveEpochSectionCommand(
            project_id=project_id,
            recording_id=str(getattr(self._source, "recording_id", "") or ""),
            based_on_revision_id=getattr(self._section_revision, "epoch_revision_id", None),
            design_revision_id=self._design.design_revision_id,
            assignments=(EpochFactorAssignmentView(self._selected_factor_id, self._selected_level_id),),
            start_frame_idx=self._start_frame,
            end_frame_idx=self._end_frame,
            start_time_us=start_time_us,
            end_time_exclusive_us=end_time_exclusive_us,
            time_quality=time_quality,
            frame_rate=float(getattr(self._source, "fps", 0.0) or 0.0) or None,
            video_sha256=str(getattr(self._source, "video_sha256", "") or ""),
            total_frames=self._total_frames,
            edited_section_id=self._draft_edited_section_id,
            note=None,
            analysis_source_id=source_id,
            analysis_source_kind="synced_external" if source_id != "original_scene" else "original_scene",
            event_projection_id=getattr(self._source, "event_projection_id", None),
        )
        self.save_section_requested.emit(cmd)
        self._save_state_text = self.tr("Saving condition interval…")
        self.draftChanged.emit()

    @Slot(str)
    def deleteSection(self, section_id: str) -> None:
        if section_id and not self.isFinalized:
            if section_id == self._draft_edited_section_id:
                self._draft_edited_section_id = None
                self._set_draft_dirty(False)
                self.draftChanged.emit()
            self.delete_section_requested.emit(section_id)

    @Slot(str)
    def editSection(self, section_id: str) -> None:
        """Load a saved interval into the draft form and jump to it."""
        section = next(
            (
                item
                for item in getattr(self._section_revision, "sections", ()) or ()
                if str(getattr(item, "section_id", "")) == section_id
            ),
            None,
        )
        if section is None:
            return
        start = int(section.start_frame_idx)
        if self.isFinalized:
            self.seek_frame_requested.emit(start)
            return
        condition = next(
            (
                item
                for item in getattr(self._section_revision, "conditions", ()) or ()
                if item.condition_id == section.condition_id
            ),
            None,
        )
        assignments = tuple(getattr(condition, "assignments", ()) or ())
        self._draft_edited_section_id = section_id
        self._start_frame = start
        self._end_frame = int(section.end_frame_idx)
        if len(assignments) == 1:
            self._selected_factor_id = str(assignments[0].factor_id)
            self._selected_level_id = str(assignments[0].level_id)
            self._save_state_text = ""
        else:
            self._save_state_text = self.tr("This earlier interval has several factor levels; the original revision was kept. Select one factor and one level, then save.")
        self._set_draft_dirty(False)
        self.draftChanged.emit()
        self.sectionsChanged.emit()
        self.seek_frame_requested.emit(start)

    @Slot()
    def cancelEdit(self) -> None:
        self._draft_edited_section_id = None
        self._save_state_text = ""
        self._set_draft_dirty(False)
        self.draftChanged.emit()
        self.sectionsChanged.emit()

    @Slot()
    def openMarkerDialog(self) -> None:
        self.marker_dialog_requested.emit()

    @Slot(int)
    def seekToFrame(self, frame: int) -> None:
        self.seek_frame_requested.emit(max(0, int(frame)))

    @Slot()
    def finalizeSections(self) -> None:
        if reason := self._finalize_block_reason():
            self._show_guard(reason)
            return
        self.finalize_sections_requested.emit()

    @Slot()
    def reopenSections(self) -> None:
        self.reopen_sections_requested.emit()

    @Slot()
    def exportSections(self) -> None:
        self.export_sections_requested.emit()

    @Slot()
    def openGpsEpoch(self) -> None:
        self.gps_entry_requested.emit()

    @Slot()
    def openEpochReview(self) -> None:
        self.epoch_review_requested.emit()

    # ------------------------------------------------------------------
    # Factors and levels, edited from the drop-down lists
    # ------------------------------------------------------------------
    @Property(bool, notify=designBusyChanged)
    def designBusy(self) -> bool:
        return self._design_edit_target is not None

    def _request_design_edit(self, target: str, action: str, *, cascade: bool = False, **fields: str) -> None:
        if self._design_edit_target is not None:
            return
        project_id = str(
            getattr(self._source, "project_id", "")
            or self._project_id
            or getattr(self._design, "project_id", "")
            or ""
        )
        if not project_id:
            self.set_error(self.tr("Select a project first"))
            return
        self._design_edit_target = target
        self.designBusyChanged.emit()
        self.design_edit_requested.emit(
            EditEpochDesignCommand(
                project_id=project_id,
                action=action,
                expected_design_revision_id=getattr(self._design, "design_revision_id", None),
                cascade=cascade,
                **fields,
            )
        )

    @Slot(str, str)
    def addFactor(self, name: str, target: str = "draft") -> None:
        if str(name or "").strip():
            self._request_design_edit(str(target or "draft"), "add_factor", name=str(name).strip())

    @Slot(str, str, str)
    def addLevel(self, factor_id: str, name: str, target: str = "draft") -> None:
        if str(factor_id or "") and str(name or "").strip():
            self._request_design_edit(
                str(target or "draft"), "add_level", factor_id=str(factor_id), name=str(name).strip()
            )

    @Slot(str)
    def removeFactor(self, factor_id: str) -> None:
        if str(factor_id or ""):
            self._request_design_edit("", "remove_factor", factor_id=str(factor_id))

    @Slot(str, str)
    def removeLevel(self, factor_id: str, level_id: str) -> None:
        if str(factor_id or "") and str(level_id or ""):
            self._request_design_edit(
                "", "remove_level", factor_id=str(factor_id), level_id=str(level_id)
            )

    def _design_item_name(self, factor_id: str, level_id: str) -> str:
        factor = next(
            (f for f in getattr(self._design, "factors", ()) or () if f.factor_id == factor_id), None
        )
        if factor is None:
            return ""
        if not level_id:
            return str(factor.display_name)
        level = next((lv for lv in getattr(factor, "levels", ()) or () if lv.level_id == level_id), None)
        return f"{factor.display_name} · {level.display_name}" if level is not None else str(factor.display_name)

    def ask_design_removal(self, command: Any, usage: Any) -> None:
        """The controller found saved work that uses the item: ask before releasing it."""
        if self._design_edit_target is None:
            return  # another page sharing the controller asked
        is_factor = getattr(command, "action", "") == "remove_factor"
        name = self._design_item_name(str(command.factor_id), "" if is_factor else str(command.level_id))
        lines: list[str] = []
        sections = int(getattr(usage, "sections", 0) or 0)
        if sections:
            lines.append(
                self.tr("{sections} saved epoch(s) in {recordings} recording(s) use it and will be deleted.").format(
                    sections=sections, recordings=int(getattr(usage, "recordings", 0) or 0)
                )
            )
        finalized = int(getattr(usage, "finalized_recordings", 0) or 0)
        if finalized:
            lines.append(
                self.tr("{count} of these recording(s) are marked complete and will be reopened as drafts.").format(
                    count=finalized
                )
            )
        zones = int(getattr(usage, "zones", 0) or 0)
        if zones:
            lines.append(
                (
                    self.tr("{count} GPS zone(s) bound to it will be unbound. Their shapes are kept.")
                    if is_factor
                    else self.tr("{count} GPS zone(s) bound to it will lose their level. Their shapes are kept.")
                ).format(count=zones)
            )
        rules = int(getattr(usage, "rules", 0) or 0)
        if rules:
            lines.append(self.tr("{count} marker rule(s) that use it will be removed.").format(count=rules))
        self._pending_removal = command
        self._removal_prompt = {
            "title": (
                self.tr("Remove factor “{name}”?") if is_factor else self.tr("Remove level “{name}”?")
            ).format(name=name),
            "lines": lines,
            "confirmText": self.tr("Remove and release"),
        }
        self.removalPromptChanged.emit()

    @Property("QVariantMap", notify=removalPromptChanged)
    def removalPrompt(self) -> dict[str, Any]:
        return dict(self._removal_prompt)

    @Slot()
    def confirmDesignRemoval(self) -> None:
        command = self._pending_removal
        self._pending_removal = None
        self._removal_prompt = {}
        self.removalPromptChanged.emit()
        if command is None:
            return
        fields = {"factor_id": str(command.factor_id)}
        if command.action == "remove_level":
            fields["level_id"] = str(command.level_id)
        self._request_design_edit("", str(command.action), cascade=True, **fields)

    @Slot()
    def cancelDesignRemoval(self) -> None:
        self._pending_removal = None
        if self._removal_prompt:
            self._removal_prompt = {}
            self.removalPromptChanged.emit()

    def finish_design_edit(self, result: Any) -> None:
        """The controller's answer (``None`` when it failed); the design itself arrives separately."""
        target = self._design_edit_target
        if target is None:
            return  # another page sharing the controller asked
        self._design_edit_target = None
        self.designBusyChanged.emit()
        if result is None or target == "":
            return
        self._select_added_design_item(
            target, str(getattr(result, "factor_id", "") or ""), str(getattr(result, "level_id", "") or "")
        )

    def _select_added_design_item(self, target: str, factor_id: str, level_id: str) -> None:
        """Select what was just added, so it is ready to use."""
        if target != "draft" or not factor_id:
            return
        if factor_id != self._selected_factor_id:
            self.selectFactor(factor_id)
        if level_id:
            self.selectLevel(level_id)

    @Slot()
    def manageVersions(self) -> None:
        """Open the data panel on this recording's epoch revisions (GPS Epoch and Epoch Review inherit it)."""
        request_data_manager(self._selected_recording_id, ("epoch_revision",))
