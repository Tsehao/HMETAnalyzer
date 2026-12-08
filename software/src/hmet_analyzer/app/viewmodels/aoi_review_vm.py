"""View-model for the QML AOI Review page (Q5.4), including folded Review workspace (D11)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import is_dataclass, replace
from types import SimpleNamespace
from typing import Any

from PySide6.QtCore import Property, QObject, Qt, Signal, Slot

from hmet_analyzer.app.pages.analysis.review_fixation_index import (
    build_fixation_frame_index,
    fixation_identity,
    select_fixation_for_frame,
)
from hmet_analyzer.app.viewmodels._base import same_items
from hmet_analyzer.app.viewmodels._local_time import local_time_text
from hmet_analyzer.app.viewmodels.aoi_define_vm import (
    AoiDefineViewModel,
    MappingAvailabilityState,
)
from hmet_analyzer.application.dto.sync_preview import PlaybackState

FIXATION_REVIEW_OPERATIONS = frozenset(
    {
        "ASSIGN_FIXATION_AOI",
        "UNASSIGN_FIXATION_AOI",
        "MARK_NON_FIXATION",
        "RESTORE_AUTO_DECISION",
    }
)
from hmet_analyzer.app.viewmodels.timeline_model import build_event_lanes
from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.theme.palette import AOI_DEFAULT, CONFIDENCE, FIXATION, MANUAL, cool_tone
from PySide6.QtCore import QT_TRANSLATE_NOOP


_CONFIDENCE_COLORS = CONFIDENCE
_CONFIDENCE_LABELS = {
    "high": QT_TRANSLATE_NOOP("AoiReviewViewModel", "High"),
    "medium": QT_TRANSLATE_NOOP("AoiReviewViewModel", "Medium"),
    "low": QT_TRANSLATE_NOOP("AoiReviewViewModel", "Low"),
}
_CLEARED_DECISIONS = frozenset({"UNASSIGNED", "MANUAL_UNASSIGNED", "NON_FIXATION", "MANUAL_NON_FIXATION"})
# Review range: how far a score may be from its method's match cutoff.
_DEFAULT_REVIEW_RANGE = 0.05
_REVIEW_RANGE_LIMITS = (0.01, 0.50)
_NON_FIXATION_DECISIONS = frozenset({"NON_FIXATION", "MANUAL_NON_FIXATION"})
_UNMATCHED_STATUSES = frozenset({"UNMATCHED", "UNMAPPED", "NOT_MATCHED", "NO_MATCH"})
# Source-data placeholders, never compared with translated display text.
_PLACEHOLDER_AOI_NAMES = frozenset({"", "unmapped", "unmatched", "unassigned", "not a fixation", "—"})


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _short_fixation_id(fixation_id: str) -> str:
    tail = fixation_id.rsplit(":", 1)[-1]
    return tail if tail.startswith("#") else f"#{tail}"


def _confidence_block_label(level: str, *, manual: bool, cleared: bool) -> str:
    if cleared:
        return "×"
    if manual and level not in _CONFIDENCE_LABELS:
        return "M"
    return {"high": "H", "medium": "M", "low": "L"}.get(level, "")


class AoiReviewViewModel(AoiDefineViewModel):
    """Pure Python + QtCore view-model preserving ``AOIReviewPage(AOIPage)``."""

    # --- AOIReviewPage signals (28) ---
    define_requested = Signal()
    remapping_requested = Signal(str)
    sam2_reselect_requested = Signal(str)
    sam2_cancel_requested = Signal()
    sam2_undo_requested = Signal()
    sam2_clear_requested = Signal()
    save_reference_requested = Signal()
    rebuild_requested = Signal()
    manual_inspection_requested = Signal(str)
    review_context_requested = Signal(str)
    unassign_requested = Signal(str)
    fixation_decision_requested = Signal(str)
    fixation_review_commit_requested = Signal(str, str, str)
    review_session_summary_requested = Signal()
    review_session_publish_requested = Signal(bool)
    review_object_selected = Signal(str)
    execute_pending_requested = Signal()
    cancel_pending_requested = Signal()
    withdraw_review_draft_requested = Signal(str)
    retry_review_draft_requested = Signal(str)
    review_version_selected = Signal(str)
    review_version_delete_requested = Signal(str, str)
    review_version_history_replayed = Signal(object)
    review_current_fixation_changed = Signal(object)
    frame_range_changed = Signal(int, int)
    frame_selected = Signal(int)
    thumbnail_frames_requested = Signal(object)

    # --- QML notify signals ---
    fixationsChanged = Signal()
    stagedChanged = Signal()
    versionsChanged = Signal()
    reviewOverlayChanged = Signal()
    currentAoiChanged = Signal()
    reviewTimelineChanged = Signal()
    reviewRangeChanged = Signal()
    # Re-evaluates the workflow gates (Confirm, review actions, publish); see __init__.
    reviewGateChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._current_frame_obj: Any = None
        self._selected_object_id = ""
        self._selected_review_aoi_id = ""
        self._reference_save_pending = False
        self._fixation_saving = False
        self._settlement_summary: Any = None
        self._review_publish_available = False
        self._fixation_commit_available = False
        self._review_publishing = False
        # Set by an edit until the refreshed summary arrives, so the page never
        # claims a finished review that the edit has just reopened.
        self._review_summary_stale = False
        # (recording_id, version_id) of a save that just finished. The reloads
        # after a save (history, summary, drafts) arrive one by one and some
        # briefly disagree, which made the finish button flash back; the page
        # stays "complete" until Core's summary for that version arrives or the
        # user edits again.
        self._published_hold: tuple[str, str] | None = None
        # Failed "Confirm review complete" reasons by recording.
        self._review_publish_errors: dict[str, str] = {}

        self._review_mapping_source_id = ""
        self._mapped_source_ids_by_recording: dict[str, Any] = {}
        self._review_reference: Any = None
        self._review_version_history: list[Any] = []
        self._pending_review_version_history: Any = None
        self._review_display_version_id = ""
        self._review_head_version_id = ""
        self._review_mapping_run_id = ""
        self._review_fixation_context: Any = None
        self._review_frame_index = 0
        self._review_is_paused = True

        self._fixations: list[dict[str, Any]] = []
        self._fixation_rows_by_id: dict[str, dict[str, Any]] = {}
        self._review_range = _DEFAULT_REVIEW_RANGE
        self._review_range_available = False
        self._raw_fixations: tuple[Any, ...] = ()
        self._selected_fixation_index = -1
        self._selected_fixation_id = ""
        self._pending_drafts: list[dict[str, Any]] = []
        self._pending_draft_count = 0
        self._review_batch_running = False
        self._review_revision_status = ""
        self._review_status_ready = False
        self._mapping_frame_data: Any = None
        self._selected_frame_range: tuple[int, int] = (0, 0)
        self._review_thumbnail_frames: list[Any] = []
        self._show_mapping_masks = True
        self._review_mapping_prefetch_key: Any = None
        self._review_version_context_loading = False
        self._review_fixation_index: Any = None
        self._mask_renderer: Any = None
        self._mapping_mask_image: Any = None
        self._mapping_annotations: tuple[Any, ...] = ()
        for changed in (self.fixationsChanged, self.aoisChanged, self.versionsChanged, self.stagedChanged):
            changed.connect(self.reviewGateChanged.emit)

    def set_mask_renderer(self, renderer: Any) -> None:
        """Inject the Bridge callback that decodes persisted RLE masks."""
        self._mask_renderer = renderer

    # ------------------------------------------------------------------
    # Deep-access replacements (§4.3)
    # ------------------------------------------------------------------
    def current_frame(self) -> Any:
        return self._current_frame_obj

    def selected_object_id(self) -> str:
        return self._selected_object_id

    def selected_aoi_id(self) -> str:
        return self._selected_review_aoi_id or self._selected_aoi_id

    def set_reference_save_pending(self, pending: bool) -> None:
        self._reference_save_pending = bool(pending)
        self.stagedChanged.emit()

    def set_fixation_saving(self, saving: bool) -> None:
        self._fixation_saving = bool(saving)
        self.stagedChanged.emit()

    def settlement_summary(self) -> Any:
        return self._settlement_summary

    def selected_mapping_run(self) -> str:
        return self._review_mapping_run_id

    # ------------------------------------------------------------------
    # AOIReviewPage contract methods (62+)
    # ------------------------------------------------------------------
    def closeEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def _loaded_source_id(self) -> str:
        return str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene").strip()

    def select_review_mapping_source(self, source_id: str | None) -> bool:
        """Switch the video to the source pinned by the active Mapping version."""
        target = str(source_id or "").strip()
        recording_id = str(self._page6_current_recording_id or "").strip()
        if not target or not recording_id:
            return False
        sources = self._analysis_sources_by_recording.get(recording_id, ())
        if target != "original_scene" and not any(
            str(_val(item, "source_id") or "") == target and _val(item, "available", True)
            for item in sources
        ):
            return False
        self._review_mapping_source_id = target
        if self.analysis_source_id_for_recording(recording_id) == target and self._loaded_source_id() == target:
            return True
        self._selected_source_by_recording[recording_id] = target
        self.runsChanged.emit()
        self.versionsChanged.emit()
        self._switch_after_paint(lambda: self.analysis_source_changed.emit(recording_id, target))
        return True

    def review_mapping_source_id(self, history: Any = None) -> str | None:
        """Return the source pinned by the head version of ``history``."""
        if history is None:
            return self._review_mapping_source_id or None
        versions = tuple(getattr(history, "versions", ()) or ())
        current_id = str(getattr(history, "current_version_id", "") or "").strip()
        head = next(
            (version for version in versions if str(getattr(version, "version_id", "") or "").strip() == current_id),
            None,
        )
        return str(getattr(head, "analysis_source_id", "") or "").strip() or None

    def _history_matches_loaded_source(self, history: Any) -> bool:
        pinned = self.review_mapping_source_id(history)
        return not pinned or pinned == self._loaded_source_id()

    def set_source(self, source: Any) -> None:
        super().set_source(source)
        history = self._pending_review_version_history
        if history is not None and self._history_matches_loaded_source(history):
            self._pending_review_version_history = None
            if self.set_review_version_history(history):
                self.review_version_history_replayed.emit(history)

    def set_mapped_source_ids_by_recording(self, mapping: Mapping[str, Any]) -> None:
        self._mapped_source_ids_by_recording = dict(mapping or {})
        self.runsChanged.emit()  # the picker marks sources without a mapping run

    def _mapped_source_ids(self, recording_id: str) -> frozenset[str] | None:
        """Sources of ``recording_id`` with an AOI mapping run; None while unknown.

        A recording without any mapping run also gives None: Review has nothing
        to show for any source then, so no source is singled out.
        """
        mapped = self._mapped_source_ids_by_recording.get(str(recording_id or ""))
        if not mapped:
            return None
        return frozenset(str(item) for item in mapped)

    def _analysis_source_options(self) -> list[dict[str, Any]]:
        options = super()._analysis_source_options()
        mapped = self._mapped_source_ids(self._page6_current_recording_id)
        if mapped is None:
            return options
        current = self.analysis_source_id_for_recording(self._page6_current_recording_id)
        marked: list[dict[str, Any]] = []
        for option in options:
            value = str(option.get("value") or "")
            if value in mapped or value == current:
                marked.append(option)
                continue
            # Review shows the video a mapping version was made on. Choosing a
            # source without one loaded it and then switched straight back to the
            # mapping's source: two loads, and the choice did not stick.
            row = dict(option)
            row["disabled"] = True
            row["detail"] = self.tr("No AOI mapping for this source")
            marked.append(row)
        return marked

    def _can_select_analysis_source(self, recording_id: str, source_id: str) -> bool:
        mapped = self._mapped_source_ids(recording_id)
        return mapped is None or source_id in mapped

    def set_fixation_commit_available(self, available: bool) -> None:
        self._fixation_commit_available = bool(available)
        self.stagedChanged.emit()

    def set_review_session_summary(self, summary: Any) -> None:
        hold = self._published_hold
        if (
            hold is not None
            and summary is not None
            and str(_val(summary, "head_version_id") or "") == hold[1]
        ):
            # Core's own summary of the saved version: from here it decides.
            self._published_hold = None
        self._settlement_summary = summary
        self._review_summary_stale = False
        self.versionsChanged.emit()
        self.stagedChanged.emit()

    def set_review_publishing(self, publishing: bool) -> None:
        self._review_publishing = bool(publishing)
        if publishing:
            self._review_publish_errors.pop(str(self._page6_current_recording_id or ""), None)
        self.versionsChanged.emit()

    def set_review_publish_failed(self, recording_id: str, message: str) -> None:
        """Keep the reason with its recording; the user may have switched meanwhile."""
        self._review_publishing = False
        self._review_publish_errors[str(recording_id or "")] = str(message or "")
        self.versionsChanged.emit()

    def apply_review_published(self, result: Any) -> None:
        """Follow the saved version: only it contains the edits that were staged on its parent."""
        version_id = str(_val(result, "published_version_id") or "")
        if not version_id:
            return
        if self._review_display_version_id != version_id:
            self._clear_review_mapping_data()
        self._review_display_version_id = version_id
        self._review_head_version_id = version_id
        self.set_review_session_summary(
            SimpleNamespace(
                head_version_id=version_id,
                published_version_id=version_id,
                published_at_utc=_val(result, "published_at_utc"),
                total_fixations=int(_val(result, "total_fixation_count", 0) or 0),
                confirmed_fixations=int(_val(result, "confirmed_fixation_count", 0) or 0),
                staged_fixation_count=0,
            )
        )
        self._published_hold = (str(self._page6_current_recording_id or ""), version_id)
        self.versionsChanged.emit()

    def set_review_publish_available(self, available: bool) -> None:
        self._review_publish_available = bool(available)
        self.versionsChanged.emit()

    def apply_fixation_review_result(self, *_args: Any) -> None:
        self._fixation_saving = False
        self._review_summary_stale = True
        self._published_hold = None
        self.fixationsChanged.emit()
        self.stagedChanged.emit()
        self.versionsChanged.emit()

    def clear_fixation_review_saving(self) -> None:
        self._fixation_saving = False
        self.stagedChanged.emit()

    def set_frame_presentation(self, presentation: Any) -> None:
        self._current_frame_obj = getattr(presentation, "frame", None)
        if self._current_frame_obj is not None:
            self._review_frame_index = max(0, int(getattr(self._current_frame_obj, "frame_index", 0)))
        cached = self._mapping_frame_data
        if cached is not None and int(getattr(cached, "frame_index", -1)) != self._review_frame_index:
            # Masks are frame-scoped and must not stay over a different frame.
            self._mapping_mask_image = None
            self._mapping_annotations = ()
        super().set_frame_presentation(presentation)
        self._sync_current_fixation(self._review_frame_index)

    def set_playback_state(self, state: Any) -> None:
        super().set_playback_state(state)
        self._review_is_paused = self._playback_state != PlaybackState.PLAYING

    def candidate(self) -> Any:
        return None

    def review_reference(self) -> Any:
        return self._review_reference

    def set_review_reference(self, ref: Any) -> None:
        self._review_reference = ref

    def clear_review_reference(self) -> None:
        self._review_reference = None

    def reset_review_reference_session(self) -> None:
        self._review_reference = None
        self._reference_save_pending = False

    def set_review_version_history(self, history: Any, *_args: Any) -> bool:
        """Apply one version lineage; False keeps a response for another recording out."""
        if history is not None and not isinstance(history, (list, tuple)):
            history_recording = str(getattr(history, "recording_id", "") or "").strip()
            active_recording = str(self._page6_current_recording_id or "").strip()
            if (
                not history_recording
                or not active_recording
                or history_recording == active_recording
            ) and not self._history_matches_loaded_source(history):
                # The source descriptor can arrive after this immutable DTO.
                self._pending_review_version_history = history
                return False
            self._pending_review_version_history = None
        self._review_version_context_loading = False
        if history is None:
            self._review_version_history = []
            self._review_display_version_id = ""
            self._settlement_summary = None
            self._clear_review_mapping_data()
            self.versionsChanged.emit()
            return True
        if isinstance(history, (list, tuple)):
            self._review_version_history = list(history)
            self.versionsChanged.emit()
            return True
        history_recording = str(getattr(history, "recording_id", "") or "").strip()
        current_recording = str(self._page6_current_recording_id or "").strip()
        if history_recording and current_recording and history_recording != current_recording:
            return False
        self._review_version_history = list(getattr(history, "versions", ()) or ())
        self._review_mapping_run_id = str(getattr(history, "mapping_run_id", "") or "")
        current_id = str(getattr(history, "current_version_id", "") or "")
        self._review_head_version_id = current_id
        known = {str(_val(v, "version_id", "")) for v in self._review_version_history}
        previous = self._review_display_version_id
        if previous not in known:
            self._review_display_version_id = current_id
        if self._review_display_version_id != previous:
            self._clear_review_mapping_data()
        self.versionsChanged.emit()
        self.review_session_summary_requested.emit()
        return True

    def on_mapping_version_deleted(self, recording_id: str, version_id: str) -> None:
        active = str(self._page6_current_recording_id or "").strip()
        if active and active != str(recording_id or "").strip():
            return
        self._review_version_history = [
            v for v in self._review_version_history if str(_val(v, "version_id", "")) != str(version_id)
        ]
        self.versionsChanged.emit()

    def set_review_display_version(self, version_id: str | None) -> None:
        self._review_display_version_id = str(version_id or "")
        self.versionsChanged.emit()

    def advance_review_head_version(self, version_id: str | None) -> None:
        self._review_head_version_id = str(version_id or "")
        self.versionsChanged.emit()

    @property
    def review_frame_index(self) -> int:
        return self._review_frame_index

    @property
    def review_mapping_run_id(self) -> str:
        return self._review_mapping_run_id

    @property
    def review_fixation_context(self) -> Any:
        return self._review_fixation_context

    @property
    def review_display_version_id(self) -> str:
        return self._review_display_version_id

    @property
    def review_head_version_id(self) -> str:
        return self._review_head_version_id

    @property
    def review_is_paused(self) -> bool:
        return self._review_is_paused

    def begin_review_recording_load(self, recording_id: str | None = None) -> None:
        if recording_id:
            self.set_current_recording(recording_id)

    def begin_review_version_history_load(
        self,
        recording_id: str | None,
        mapping_run_id: str | None = None,
    ) -> None:
        normalized = str(recording_id or "").strip()
        current = str(self._page6_current_recording_id or "").strip()
        if normalized and current and normalized != current:
            return
        self._review_version_context_loading = True
        if mapping_run_id:
            self._review_mapping_run_id = str(mapping_run_id)
        self.versionsChanged.emit()

    @property
    def review_version_context_loading(self) -> bool:
        return self._review_version_context_loading

    @property
    def review_version_context_loaded(self) -> bool:
        return not self._review_version_context_loading

    @property
    def review_version_history_mapping_run_id(self) -> str:
        return self._review_mapping_run_id

    def mark_review_version_history_failed(self, message: str | None = None) -> None:
        self._review_version_context_loading = False
        self.reviewGateChanged.emit()
        if message:
            self.set_error(message)

    def set_review_fixation_context(self, context: Any) -> None:
        self._review_fixation_context = context
        self.fixationsChanged.emit()

    def set_pending_review_draft_count(self, count: int) -> None:
        self._pending_draft_count = max(0, int(count))
        self.stagedChanged.emit()

    def set_pending_review_drafts(self, drafts: Iterable[Any]) -> None:
        self._pending_drafts = [
            {
                "id": str(_val(d, "draft_id") or _val(d, "fixation_id") or i),
                "text": str(_val(d, "summary") or _val(d, "label") or _val(d, "operation") or ""),
                "status": str(_val(d, "status") or "pending"),
            }
            for i, d in enumerate(drafts or ())
        ]
        self._pending_draft_count = len(self._pending_drafts)
        self.stagedChanged.emit()

    def upsert_pending_review_draft(self, draft: Any) -> None:
        did = str(_val(draft, "draft_id") or _val(draft, "fixation_id") or "")
        entry = {
            "id": did,
            "text": str(_val(draft, "summary") or _val(draft, "label") or ""),
            "status": str(_val(draft, "status") or "pending"),
        }
        self._pending_drafts = [d for d in self._pending_drafts if d["id"] != did] + [entry]
        self._pending_draft_count = len(self._pending_drafts)
        self.stagedChanged.emit()

    def remove_pending_review_drafts(self, draft_ids: Iterable[str]) -> None:
        drop = {str(x) for x in (draft_ids or ())}
        self._pending_drafts = [d for d in self._pending_drafts if d["id"] not in drop]
        self._pending_draft_count = len(self._pending_drafts)
        self.stagedChanged.emit()

    def set_review_batch_running(self, running: bool) -> None:
        self._review_batch_running = bool(running)
        self.stagedChanged.emit()

    def set_review_batch_progress(self, *_args: Any) -> None:
        pass

    def set_review_revision_status(self, status: Any, *_args: Any, ready: bool = False) -> None:
        """``ready``: the status only says that review can start, so "Completed" may replace it."""
        self._review_revision_status = str(status or "")
        self._review_status_ready = ready
        self.versionsChanged.emit()

    def set_mapping_frame_data(self, data: Any) -> None:
        if data is None:
            self._clear_review_mapping_data()
            return
        recording_id = str(getattr(data, "recording_id", "") or "")
        if self._page6_current_recording_id and recording_id and recording_id != self._page6_current_recording_id:
            return
        source_id = str(getattr(data, "analysis_source_id", "original_scene") or "original_scene")
        if source_id != self._overlay_source_id:
            return
        frame_index = getattr(data, "frame_index", None)
        if (
            self._current_frame_obj is not None
            and frame_index is not None
            and int(frame_index) != self._review_frame_index
        ):
            return
        version_id = str(getattr(data, "version_id", "") or "")
        if self._review_display_version_id and version_id != self._review_display_version_id:
            return
        self._mapping_frame_data = data
        masks = tuple(getattr(data, "masks", ()) or ())
        self._mapping_mask_image = self._mask_renderer(masks) if self._mask_renderer and masks else None
        self._refresh_mapping_annotations()
        self.reviewOverlayChanged.emit()

    def _refresh_mapping_annotations(self) -> None:
        """Rebuild the video result cards from the frame data and the current decisions."""
        data = self._mapping_frame_data
        if data is None or (
            self._current_frame_obj is not None
            and int(getattr(data, "frame_index", -1)) != self._review_frame_index
        ):
            self._mapping_annotations = ()
        else:
            named = self._named_annotations(
                tuple(getattr(data, "annotations", ()) or ()),
                tuple(getattr(data, "aoi_summaries", ()) or ()),
            )
            self._mapping_annotations = tuple(self._with_current_decision(item) for item in named)
        self._apply_video_overlays()

    def _with_current_decision(self, annotation: Any) -> Any:
        """Show the decision of the fixation list, which includes staged edits.

        Frame data is cached per version and has no staged decisions, so its own
        AOI is out of date once a fixation is edited or restored.
        """
        row = self._fixation_rows_by_id.get(str(_val(annotation, "fixation_id") or ""))
        if row is None or not is_dataclass(annotation):
            return annotation
        if row["manualCleared"]:
            status = "NON_FIXATION" if row["effectiveDecision"] in _NON_FIXATION_DECISIONS else "MANUAL_UNASSIGNED"
        elif row["manual"]:
            status = "MANUAL_AOI"
        else:
            status = row["automaticStatus"] or _val(annotation, "aoi_status")
        if not row["matched"]:
            return replace(annotation, aoi_id=None, aoi_name=None, aoi_status=status)
        return replace(
            annotation,
            aoi_id=row["aoiId"] or None,
            aoi_name=row["aoiName"],
            aoi_status=status,
        )

    def _named_annotations(
        self,
        annotations: tuple[Any, ...],
        summaries: tuple[Any, ...],
    ) -> tuple[Any, ...]:
        names = {row["id"]: row["name"] for row in self._aoi_rows}
        for summary in summaries:
            aoi_id = str(_val(summary, "aoi_id") or "")
            name = str(_val(summary, "aoi_name") or "")
            if aoi_id and name and name != aoi_id:
                names.setdefault(aoi_id, name)
        named: list[Any] = []
        for annotation in annotations:
            name = names.get(str(_val(annotation, "aoi_id") or ""))
            named.append(replace(annotation, aoi_name=name) if name and is_dataclass(annotation) else annotation)
        return tuple(named)

    def _apply_video_overlays(self) -> None:
        if self._video_item is None:
            return
        overlays = dict(self._last_overlays)
        if self._show_masks and self._candidate_mask_image is not None:
            overlays["mask_image"] = self._candidate_mask_image
        elif getattr(self, "_show_mapping_masks", True):
            if getattr(self, "_mapping_mask_image", None) is not None:
                overlays["mask_image"] = self._mapping_mask_image
        if getattr(self, "_show_mapping_masks", True) and getattr(self, "_mapping_annotations", ()):
            overlays["mapping_annotations"] = self._mapping_annotations
        self._video_item.set_overlays(overlays)

    def mapping_frame_data(self) -> Any:
        return self._mapping_frame_data

    def selected_frame_range(self) -> tuple[int, int]:
        return self._selected_frame_range

    def selected_frame_ranges(self) -> tuple[tuple[int, int], ...]:
        return (self._selected_frame_range,)

    def set_review_fixations(self, fixations: Iterable[Any]) -> None:
        fixations = tuple(fixations or ())
        # The shared fixation cache is re-sent whenever an Epoch page opens;
        # the same snapshot keeps the rows instead of rebuilding them.
        if fixations and same_items(self._raw_fixations, fixations):
            return
        self._raw_fixations = fixations
        self._review_fixation_index = None
        self._rebuild_fixation_rows()
        self._rebuild_review_timeline()
        self._refresh_mapping_annotations()
        self.fixationsChanged.emit()

    def _fixation_row(
        self,
        index: int,
        fixation: Any,
        names: Mapping[str, str],
        colors_by_id: Mapping[str, str] | None = None,
        colors_by_name: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        fid = str(_val(fixation, "fixation_id") or _val(fixation, "id") or f"#{index + 1}")
        decision = str(_val(fixation, "effective_decision") or "AUTO").strip().upper()
        manual = decision not in {"AUTO", ""}
        manual_cleared = decision in _CLEARED_DECISIONS
        aoi_id = str(
            _val(fixation, "effective_aoi_id")
            or _val(fixation, "automatic_aoi_id")
            or _val(fixation, "aoi_id")
            or ""
        )
        if manual_cleared:
            aoi_id = ""
        source_name = str(_val(fixation, "aoi_name") or "").strip()
        if source_name.lower() in _PLACEHOLDER_AOI_NAMES:
            source_name = ""
        aoi_name = (
            self.tr("Not a fixation")
            if decision in _NON_FIXATION_DECISIONS
            else (
                self.tr("Unassigned")
                if manual_cleared
                else names.get(aoi_id) or source_name or aoi_id or self.tr("Unmapped")
            )
        )
        status_raw = str(
            _val(fixation, "automatic_status") or _val(fixation, "match_status") or _val(fixation, "aoi_status") or ""
        ).upper()
        score = _val(fixation, "automatic_confidence", _val(fixation, "match_confidence"))
        confidence_class = str(_val(fixation, "automatic_confidence_class") or "").strip().upper()
        # Decided from the data, not from ``aoi_name``, which is translated.
        # A manual assignment wins over an automatic "unmatched" status.
        matched_aoi = (
            not manual_cleared
            and bool(aoi_id or source_name)
            and (manual or status_raw.strip() not in _UNMATCHED_STATUSES)
        )
        if confidence_class in {"HIGH", "MEDIUM", "LOW"}:
            confidence_level = confidence_class.lower()
        elif score is not None and matched_aoi:
            fscore = float(score)
            if fscore >= 0.80:
                confidence_level = "high"
            elif fscore >= 0.60:
                confidence_level = "medium"
            else:
                confidence_level = "low"
        else:
            confidence_level = "missing"
        if manual_cleared:
            confidence_label = self.tr("Cleared")
        elif manual:
            confidence_label = self.tr("Manual")
        else:
            confidence_label = self.tr(_CONFIDENCE_LABELS.get(confidence_level, "—"))

        hint = _val(fixation, "review_hint")
        if hint is not None:
            gap = _val(hint, "gap")
            low = not manual and gap is not None and float(gap) <= self._review_range + 1e-9
        else:
            # Runs without saved cutoffs: nothing tells which unmatched fixations were close.
            low = not manual and (
                "AMBIG" in status_raw
                or (
                    matched_aoi
                    and (
                        "LOW" in status_raw
                        or confidence_class == "LOW"
                        or (score is not None and not confidence_class and float(score) < 0.65)
                    )
                )
            )
        review_reason = self._review_reason(hint, names) if low else ""
        onset, offset = _val(fixation, "onset_us"), _val(fixation, "offset_us")
        if onset is not None:
            start_s = float(onset) / 1_000_000.0
        else:
            start_s = float(_val(fixation, "start_s") or (float(_val(fixation, "start_time_us") or 0) / 1_000_000.0))
        if onset is not None and offset is not None:
            duration_ms = max(0, int(round((float(offset) - float(onset)) / 1000.0)))
        else:
            duration_ms = int(round(float(_val(fixation, "duration_ms") or 0)))
        end_s = start_s + max(0.0, duration_ms / 1000.0)
        start_frame = int(_val(fixation, "start_frame", _val(fixation, "start_frame_idx", 0)) or 0)
        end_frame = int(_val(fixation, "end_frame", _val(fixation, "end_frame_idx", start_frame)) or 0)
        if start_frame <= 0 and end_frame <= 0 and onset is not None and start_s > 0:
            start_frame = int(round(start_s * max(1.0, self._fps)))
        if end_frame < start_frame:
            if duration_ms > 0:
                end_frame = start_frame + max(0, int(round((duration_ms / 1000.0) * max(1.0, self._fps))))
            else:
                end_frame = start_frame
        frame_range_text = f"F{start_frame}–{end_frame}" if end_frame >= start_frame else f"F{start_frame}"
        aoi_color = "#64748B"
        if matched_aoi:
            aoi_color = cool_tone(
                (colors_by_id or {}).get(aoi_id)
                or (colors_by_name or {}).get(aoi_name.strip().lower())
                or "#64748B"
            )
        short_id = _short_fixation_id(fid)
        return {
            "id": fid,
            "displayId": short_id,
            "name": f"{short_id} · {aoi_name}",
            "line": self.tr("{start_s:.2f} s · {duration_ms} ms").format(start_s=start_s, duration_ms=duration_ms) + (self.tr(" · review") if low else ""),
            "status": "attention" if low else "done",
            "aoiName": aoi_name,
            "aoiColor": aoi_color,
            "durationMs": duration_ms,
            "score": float(score) if score is not None else 0.0,
            "scoreText": f"{float(score):.2f}" if score is not None else "—",
            "startFrame": start_frame,
            "endFrame": end_frame,
            "startSeconds": start_s,
            "endSeconds": end_s,
            "frameRangeText": frame_range_text,
            "aoiId": aoi_id,
            "matched": matched_aoi,
            "automaticStatus": status_raw.strip(),
            "effectiveDecision": decision,
            "manual": manual,
            "manualCleared": manual_cleared,
            "confidenceLevel": confidence_level,
            "confidenceLabel": confidence_label,
            "needsReview": low,
            "reviewReason": review_reason,
        }

    def _review_reason(self, hint: Any, names: Mapping[str, str]) -> str:
        """Short text that says why the fixation is worth a check."""
        kind = str(_val(hint, "kind") or "")
        if kind == "AMBIGUOUS":
            return self.tr("AOI scores too close")
        gap = f"{float(_val(hint, 'gap') or 0.0):.3f}"
        score = f"{float(_val(hint, 'score') or 0.0):.2f}"
        if kind == "ABOVE_CUTOFF":
            return self.tr("{gap} above cutoff").format(gap=gap)
        text = {
            "BELOW_CUTOFF": self.tr("{gap} below cutoff").format(gap=gap),
            "OTHER_RULE": self.tr("Score {score}, another rule not met").format(score=score),
            "OTHER_OBJECT": self.tr("Another object scored higher"),
        }.get(kind, "")
        aoi_id = str(_val(hint, "aoi_id") or "")
        return f"{names.get(aoi_id, aoi_id)} · {text}" if text and aoi_id else text

    def _rebuild_fixation_rows(self) -> None:
        names = {row["id"]: row["name"] for row in self._aoi_rows}
        colors_by_id = {row["id"]: row["color"] for row in self._aoi_rows}
        colors_by_name = {str(row["name"]).strip().lower(): row["color"] for row in self._aoi_rows}
        rows = [
            self._fixation_row(index, fixation, names, colors_by_id, colors_by_name)
            for index, fixation in enumerate(self._raw_fixations)
        ]
        rows.sort(key=lambda row: (row["startSeconds"], row["startFrame"]))
        self._fixations = rows
        self._fixation_rows_by_id = {row["id"]: row for row in rows}
        available = any(_val(fixation, "review_hint") is not None for fixation in self._raw_fixations)
        if available != self._review_range_available:
            self._review_range_available = available
            self.reviewRangeChanged.emit()
        selected = next(
            (i for i, row in enumerate(rows) if row["id"] == self._selected_fixation_id),
            -1,
        )
        if selected < 0 and rows:
            selected = 0
        self._selected_fixation_index = selected
        self._selected_fixation_id = rows[selected]["id"] if selected >= 0 else ""

    def set_aois(self, aois: Iterable[Any]) -> None:
        super().set_aois(aois)
        valid_ids = {row["id"] for row in self._aoi_rows}
        if self._selected_aoi_id and self._selected_aoi_id not in valid_ids:
            self._selected_aoi_id = ""
            self._selected_review_aoi_id = ""
            self.aoisChanged.emit()
        self.currentAoiChanged.emit()
        if self._raw_fixations:
            self._rebuild_fixation_rows()
            self._rebuild_review_timeline()
            self._refresh_mapping_annotations()
            self.fixationsChanged.emit()

    def _refresh_recording_statuses(self) -> None:
        """Delegate recording row updates to Review-specific status annotation."""
        self._refresh_recording_review_states()

    def _refresh_recording_review_states(self) -> None:
        """Annotate recordings with Review availability from original recording metadata."""
        if not self._recordings:
            return
        if self._mapping_availability is None and not self._mapping_runs_by_recording:
            return
        loading = self._mapping_availability == MappingAvailabilityState.LOADING
        updated: list[dict[str, Any]] = []
        for row in self._recordings:
            entry = dict(row)
            rec_id = str(entry.get("id") or "")
            base_line, base_status = self._base_recording_meta.get(
                rec_id,
                (str(entry.get("line") or ""), str(entry.get("status") or "none")),
            )
            available = self.review_recording_available(rec_id)
            checked_already = rec_id in self._mapping_runs_by_recording
            synced = self._has_synced_source(rec_id)
            has_events = self._has_eye_events(rec_id)
            summary_map = str(
                self._stage_summary_by_recording.get(rec_id, {}).get("mapping_status") or ""
            ).strip().lower()
            is_published = rec_id in self._published_recording_ids or summary_map == "published"
            if available:
                entry["disabled"] = False
                sync_suffix = self.tr(" · External video synced") if synced else ""
                if is_published:
                    entry["status"] = "done"
                    entry["line"] = base_line or self.tr("Reviewed · published")
                    entry["detail"] = self.tr("AOI mapping reviewed & published{sync_suffix}").format(sync_suffix=sync_suffix)
                else:
                    entry["status"] = base_status if base_status not in {"", "none"} else "ready"
                    entry["line"] = base_line or self.tr("Mapped · to review")
                    entry["detail"] = self.tr("AOI mapped · Ready for human review{sync_suffix}").format(sync_suffix=sync_suffix)
            elif loading and not checked_already:
                entry["disabled"] = True
                entry["status"] = "none"
                entry["line"] = base_line or self.tr("Checking…")
                entry["detail"] = self.tr("Checking persisted AOI mappings…")
            else:
                entry["disabled"] = True
                entry["status"] = "none"
                entry["line"] = self.tr("No mapping yet")
                parts = [self.tr("No AOI mapping yet")]
                if synced:
                    parts.append(self.tr("External video synced"))
                if has_events:
                    parts.append(self.tr("Eye events ready"))
                entry["detail"] = " · ".join(parts)
            updated.append(entry)
        self._recordings = updated
        if self._page6_current_recording_id and not self.review_recording_available(self._page6_current_recording_id):
            first_avail = next((r["id"] for r in self._recordings if not r.get("disabled")), "")
            if first_avail:
                self._page6_current_recording_id = first_avail
                self._sync_selected_index()

    def set_mapping_availability_state(self, state: Any, *_args: Any) -> None:
        super().set_mapping_availability_state(state, *_args)
        self._refresh_recording_review_states()
        self.recordingsChanged.emit()

    @Slot(int)
    def activateRecording(self, index: int) -> None:
        if 0 <= index < len(self._recordings):
            if self._recordings[index].get("disabled"):
                return
            super().activateRecording(index)

    def _sync_current_fixation(self, frame_index: int) -> None:
        """Follow the playhead so edits apply to the fixation on screen."""
        if not self._raw_fixations or not self._review_is_paused:
            return
        fixation = self._review_fixation_for_frame(frame_index)
        fixation_id = str(_val(fixation, "fixation_id") or "") if fixation is not None else ""
        if not fixation_id or fixation_id == self._selected_fixation_id:
            return
        index = next((i for i, row in enumerate(self._fixations) if row["id"] == fixation_id), -1)
        if index >= 0:
            self._selected_fixation_index = index
            self._selected_fixation_id = fixation_id
            self._rebuild_review_timeline()
            self.fixationsChanged.emit()
            self.review_current_fixation_changed.emit(fixation)

    def set_review_thumbnail_frames(self, frames: Iterable[Any]) -> None:
        self._review_thumbnail_frames = list(frames or ())

    def review_recording_available(self, recording_id: str | None = None) -> bool:
        """Return whether ``recording_id`` has a completed mapping to review."""
        normalized = str(recording_id or self._page6_current_recording_id or "").strip()
        return bool(
            normalized
            and self.mapping_runs_for_recording(normalized)
            and self._mapping_availability
            in {MappingAvailabilityState.LOADING, MappingAvailabilityState.READY}
        )

    @property
    def _review_fixations(self) -> tuple[Any, ...]:
        """Fixation DTOs read by the Review prefetch and overlay flows."""
        return self._raw_fixations

    def _clear_review_mapping_data(self) -> None:
        self._mapping_frame_data = None
        self._mapping_mask_image = None
        self._mapping_annotations = ()
        self._apply_video_overlays()
        self.reviewOverlayChanged.emit()

    def _review_fixation_for_frame(self, frame_index: int | None) -> Any:
        if frame_index is None:
            return None
        if self._review_fixation_index is None:
            self._review_fixation_index = build_fixation_frame_index(
                self._raw_fixations, self._fixation_span
            )
        context_id = str(getattr(self._review_fixation_context, "fixation_id", "") or "").strip()
        return select_fixation_for_frame(
            self._review_fixation_index,
            int(frame_index),
            selected_ids=self.selected_fixation_ids(),
            context_fixation_id=context_id,
            fixation_id_of=fixation_identity,
        )

    @staticmethod
    def _fixation_span(fixation: Any) -> tuple[int, int] | None:
        start = _val(fixation, "start_frame", _val(fixation, "start_frame_idx"))
        end = _val(fixation, "end_frame", _val(fixation, "end_frame_idx"))
        if start is None or end is None:
            return None
        return (int(start), int(end))

    def _commit_selected_fixation(self, operation: str, aoi_id: str = "") -> None:
        if self._selected_fixation_id:
            self.fixation_review_commit_requested.emit(operation, aoi_id, self._selected_fixation_id)

    def retry_pending_review_mapping_source(self) -> bool:
        source_id = self.review_mapping_source_id(self._pending_review_version_history)             if self._pending_review_version_history is not None else None
        return bool(source_id) and self.select_review_mapping_source(source_id)

    def review_execution_block_reason(self) -> str:
        return ""

    def selected_fixation_ids(self) -> tuple[str, ...]:
        return (self._selected_fixation_id,) if self._selected_fixation_id else ()

    @Slot(str)
    def selectAoi(self, aoi_id: str) -> None:
        target = str(aoi_id or "")
        self._selected_aoi_id = target
        self._selected_review_aoi_id = target
        self.aoisChanged.emit()
        self.currentAoiChanged.emit()
        self.aoi_selected.emit(target)

    def select_next_review_aoi(self) -> None:
        if not self._aoi_rows:
            return
        current = self.selected_aoi_id()
        ids = [row["id"] for row in self._aoi_rows]
        idx = (ids.index(current) + 1) % len(ids) if current in ids else 0
        self.selectAoi(ids[idx])

    def select_previous_review_aoi(self) -> None:
        if not self._aoi_rows:
            return
        current = self.selected_aoi_id()
        ids = [row["id"] for row in self._aoi_rows]
        idx = (ids.index(current) - 1) % len(ids) if current in ids else len(ids) - 1
        self.selectAoi(ids[idx])

    @Slot()
    def nextAoi(self) -> None:
        self.select_next_review_aoi()

    @Slot()
    def prevAoi(self) -> None:
        self.select_previous_review_aoi()

    def select_next_review_fixation(self) -> None:
        if self._fixations and self._selected_fixation_index + 1 < len(self._fixations):
            self.activateFixation(self._selected_fixation_index + 1)

    def select_previous_review_fixation(self) -> None:
        if self._fixations and self._selected_fixation_index > 0:
            self.activateFixation(self._selected_fixation_index - 1)

    def confirm_current_fixation_review(self) -> None:
        self._commit_selected_fixation("ASSIGN_FIXATION_AOI", self.selected_aoi_id())

    def delete_current_fixation_review(self) -> None:
        self._commit_selected_fixation("UNASSIGN_FIXATION_AOI")

    def cancel_current_fixation_review(self) -> None:
        self.sam2_cancel_requested.emit()

    def _rebuild_review_timeline(self) -> None:
        if self._defer_until_shown("review_timeline", self._rebuild_review_timeline):
            return
        fixation_blocks: list[dict[str, Any]] = []
        aoi_blocks: list[dict[str, Any]] = []
        confidence_blocks: list[dict[str, Any]] = []

        if self._fixations:
            for row in self._fixations:
                start = float(row["startSeconds"])
                end = max(start + 0.01, float(row.get("endSeconds", start)))
                selected = row["id"] == self._selected_fixation_id
                fixation_blocks.append({"start": start, "end": end, "selected": selected})

                matched = bool(row["matched"])
                if matched:
                    label = str(row["aoiName"])
                    color = str(row.get("aoiColor") or AOI_DEFAULT)
                    if (
                        aoi_blocks
                        and aoi_blocks[-1]["label"] == label
                        and start <= aoi_blocks[-1]["end"] + 0.02
                    ):
                        aoi_blocks[-1]["end"] = max(aoi_blocks[-1]["end"], end)
                    else:
                        aoi_blocks.append(
                            {
                                "start": start,
                                "end": end,
                                "color": color,
                                "label": label,
                            }
                        )

                manual = bool(row.get("manual"))
                if matched or manual:
                    cleared = bool(row.get("manualCleared"))
                    level = str(row.get("confidenceLevel") or "missing")
                    conf_color = _CONFIDENCE_COLORS["cleared"] if cleared else _CONFIDENCE_COLORS.get(level, _CONFIDENCE_COLORS["missing"])
                    confidence_blocks.append(
                        {
                            "start": start,
                            "end": end,
                            "color": conf_color,
                            "label": _confidence_block_label(level, manual=manual, cleared=cleared),
                            "manual": manual,
                            "accent": MANUAL,
                            "selected": selected,
                        }
                    )
        else:
            raw_lanes = build_event_lanes(self._timeline_events)
            fixation_blocks = [
                {"start": float(b[0]), "end": float(b[1])}
                for b in (raw_lanes[0]["blocks"] if raw_lanes else ())
            ]

        self._timeline_lanes = [
            {"name": self.tr("Fixation"), "color": FIXATION, "blocks": fixation_blocks},
            {"name": "AOI", "color": AOI_DEFAULT, "blocks": aoi_blocks},
            {"name": self.tr("Confidence"), "color": _CONFIDENCE_COLORS["high"], "blocks": confidence_blocks},
        ]
        self.timelineChanged.emit()
        self.reviewTimelineChanged.emit()

    def _rebuild_timeline(self) -> None:
        self._rebuild_review_timeline()

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------
    @Property("QVariantMap", notify=currentAoiChanged)
    def currentAoi(self) -> dict[str, Any]:
        selected = self.selected_aoi_id()
        for row in self._aoi_rows:
            if row["id"] == selected:
                return dict(row)
        return {"id": "", "name": self.tr("Not selected"), "color": "#CBD5E1", "tag": ""}

    @Property("QVariantList", notify=fixationsChanged)
    def fixations(self) -> list[dict[str, Any]]:
        return self._fixations

    @Property(int, notify=fixationsChanged)
    def selectedFixationIndex(self) -> int:
        return self._selected_fixation_index

    @Property(bool, notify=fixationsChanged)
    def hasCurrentFixation(self) -> bool:
        return 0 <= self._selected_fixation_index < len(self._fixations)

    @Property(int, notify=fixationsChanged)
    def fixationCount(self) -> int:
        return len(self._fixations)

    @Property(int, notify=fixationsChanged)
    def lowConfidenceCount(self) -> int:
        return sum(1 for row in self._fixations if row.get("needsReview"))

    @Property(float, notify=reviewRangeChanged)
    def reviewRange(self) -> float:
        """Distance from the match cutoff that still counts as low confidence."""
        return self._review_range

    @Property(float, constant=True)
    def reviewRangeMin(self) -> float:
        return _REVIEW_RANGE_LIMITS[0]

    @Property(float, constant=True)
    def reviewRangeMax(self) -> float:
        return _REVIEW_RANGE_LIMITS[1]

    @Property(bool, notify=reviewRangeChanged)
    def reviewRangeAvailable(self) -> bool:
        """False when the run has no saved cutoffs, so the range has no effect."""
        return self._review_range_available

    @Slot(float)
    def setReviewRange(self, value: float) -> None:
        """Change which fixations need a check; the mapping result stays the same."""
        low, high = _REVIEW_RANGE_LIMITS
        value = float(value)
        if not low <= value <= high:  # Also rejects NaN.
            return
        value = round(value, 2)
        if value == self._review_range:
            return
        self._review_range = value
        self._rebuild_fixation_rows()
        self.reviewRangeChanged.emit()
        self.fixationsChanged.emit()

    @Property(bool, notify=stagedChanged)
    def fixationSaving(self) -> bool:
        return self._fixation_saving

    @Property("QVariantMap", notify=fixationsChanged)
    def currentFixation(self) -> dict[str, Any]:
        if 0 <= self._selected_fixation_index < len(self._fixations):
            return self._fixations[self._selected_fixation_index]
        return {
            "id": "—",
            "displayId": "—",
            "aoiName": "—",
            "aoiId": "",
            "aoiColor": "#64748B",
            "durationMs": 0,
            "score": 0.0,
            "scoreText": "—",
            "status": "none",
            "startFrame": 0,
            "endFrame": 0,
            "startSeconds": 0.0,
            "endSeconds": 0.0,
            "frameRangeText": "—",
            "effectiveDecision": "AUTO",
            "manual": False,
            "manualCleared": False,
            "confidenceLevel": "missing",
            "confidenceLabel": "—",
            "needsReview": False,
            "reviewReason": "",
            "matched": False,
        }

    @Property("QVariantList", notify=reviewTimelineChanged)
    def reviewTimelineLegend(self) -> list[dict[str, str]]:
        return [
            {"name": self.tr("High"), "color": _CONFIDENCE_COLORS["high"]},
            {"name": self.tr("Med"), "color": _CONFIDENCE_COLORS["medium"]},
            {"name": self.tr("Low"), "color": _CONFIDENCE_COLORS["low"]},
            {"name": self.tr("Manual"), "color": MANUAL},
        ]

    @Property("QVariantList", notify=stagedChanged)
    def stagedDrafts(self) -> list[dict[str, Any]]:
        return self._pending_drafts

    @Property(int, notify=stagedChanged)
    def stagedCount(self) -> int:
        summary_staged = int(getattr(self._settlement_summary, "staged_fixation_count", 0) or 0)
        return max(self._pending_draft_count, summary_staged)

    @Property(bool, notify=reviewOverlayChanged)
    def showMappingMasks(self) -> bool:
        return self._show_mapping_masks

    @Property(str, constant=True)
    def confirmColor(self) -> str:
        """Fill of the Confirm AOI button: the high-confidence green of the lane."""
        return _CONFIDENCE_COLORS["high"]

    @Property(str, notify=versionsChanged)
    def mappingVersionText(self) -> str:
        versions = [str(_val(v, "version_id") or "") for v in self._review_version_history]
        current = self._review_display_version_id
        if current in versions:
            return f"v{versions.index(current) + 1}"
        return "—"

    @Property("QVariantList", notify=versionsChanged)
    def versionHistory(self) -> list[dict[str, str]]:
        return [
            {
                "id": str(_val(v, "version_id") or ""),
                "label": str(
                    _val(v, "label")
                    or f"v{index + 1} · {local_time_text(_val(v, 'created_at_utc'))}".rstrip(" ·")
                ),
                "status": str(_val(v, "status") or ""),
                "created": local_time_text(_val(v, "created_at_utc")),
                "current": str(_val(v, "version_id") or "") == self._review_display_version_id,
            }
            for index, v in enumerate(self._review_version_history)
        ]

    @Property("QVariantList", notify=versionsChanged)
    def versionOptions(self) -> list[dict[str, str]]:
        return [
            {
                "text": v["label"],
                "value": v["id"],
                "detail": self.tr("Created {time}").format(time=v["created"]) if v["created"] else "",
            }
            for v in self.versionHistory
        ]

    @Property(int, notify=versionsChanged)
    def selectedVersionIndex(self) -> int:
        versions = [str(_val(v, "version_id") or "") for v in self._review_version_history]
        if self._review_display_version_id in versions:
            return versions.index(self._review_display_version_id)
        return 0 if versions else -1

    @Property(bool, notify=reviewGateChanged)
    def showsCompletedVersion(self) -> bool:
        return (
            (self._review_status_ready or not self._review_revision_status)
            and self._review_display_version_id == self._review_head_version_id
            and self.reviewState == "complete"
        )

    @Property(str, notify=reviewGateChanged)
    def versionStatusText(self) -> str:
        if self.showsCompletedVersion:
            return self.tr("Completed")
        if self._review_revision_status:
            return self._review_revision_status
        idx = self.selectedVersionIndex
        if 0 <= idx < len(self._review_version_history):
            status = str(_val(self._review_version_history[idx], "status") or "").strip()
            if status:
                return status.capitalize()
            vid = str(_val(self._review_version_history[idx], "version_id") or "")
            if vid and vid == self._review_head_version_id:
                return self.tr("Latest")
            return self.tr("History")
        return ""

    @Property(bool, notify=versionsChanged)
    def canDeleteSelectedVersion(self) -> bool:
        return len(self._review_version_history) > 1 and bool(self._review_display_version_id)

    def _head_is_published(self) -> bool:
        summary = self._settlement_summary
        head = str(_val(summary, "head_version_id") or "") if summary is not None else ""
        # The head must match too: a summary can belong to the recording shown before.
        return bool(
            head
            and head == self._review_head_version_id
            and head == str(_val(summary, "published_version_id") or "")
            and _val(summary, "published_at_utc")
        )

    @Property(str, notify=reviewGateChanged)
    def reviewState(self) -> str:
        """"open" | "saving" | "complete" | "changed" (edited after it was completed)."""
        if self._review_publishing:
            return "saving"
        hold = self._published_hold
        if hold is not None and hold[0] == str(self._page6_current_recording_id or ""):
            return "complete"
        if not self._head_is_published():
            return "open"
        return "changed" if self._review_summary_stale or self.stagedCount > 0 else "complete"

    @Property(str, notify=reviewGateChanged)
    def publishErrorText(self) -> str:
        return self._review_publish_errors.get(str(self._page6_current_recording_id or ""), "")

    @Property(str, notify=reviewGateChanged)
    def publishHintText(self) -> str:
        state = self.reviewState
        if state == "saving":
            return self.tr("Saving the review result of this recording")
        if state in {"complete", "changed"}:
            summary = self._settlement_summary
            versions = [str(_val(v, "version_id") or "") for v in self._review_version_history]
            head = self._review_head_version_id
            version = f"v{versions.index(head) + 1} · " if head in versions else ""
            saved_at = version + local_time_text(_val(summary, "published_at_utc"))
            if state == "changed":
                return self.tr("New edits are not in the completed result yet. Last completed: {saved_at}").format(saved_at=saved_at)
            manual = int(_val(summary, "confirmed_fixations", 0) or 0)
            automatic = max(0, int(_val(summary, "total_fixations", 0) or 0) - manual)
            return self.tr("Saved: {saved_at}\n{manual} manual · {automatic} automatic results kept").format(
                saved_at=saved_at, manual=manual, automatic=automatic
            )
        if self.stagedCount > 0:
            return self.tr("{pending_draft_count} staged · unedited fixations keep auto mapping").format(pending_draft_count=self.stagedCount)
        return self.tr("Unedited fixations keep automatic AOI mapping")

    # Workflow gates. A blocked button stays clickable (muted, lock icon) and its
    # click shows a guard hint naming what to do first. Busy and loading states are
    # plain disabled: there is nothing for the user to fix.
    def _review_busy(self) -> bool:
        return self._fixation_saving or self._review_version_context_loading

    def _fixation_block_reason(self, *, needs_aoi: bool = False) -> str:
        """Guard key for a fixation action the user can unblock, else ""."""
        if self._review_busy():
            return ""
        if not self.hasCurrentFixation:
            # Fixations come from a mapping version: with none loaded there is nothing to review yet.
            return "" if self._review_version_history else "no_mapping_version"
        if not needs_aoi:
            return ""
        if not self._aoi_rows:
            return "no_aois_defined"
        return "" if self.selected_aoi_id() else "no_target_aoi"

    def _publish_block_reason(self) -> str:
        """Guard key for "Confirm review complete" without a loaded mapping version, else ""."""
        if not self._review_publish_available or self._review_publishing or self._review_version_context_loading:
            return ""
        return "" if self._review_version_history else "no_mapping_version"

    @Property(bool, notify=reviewGateChanged)
    def canConfirmCurrentFixation(self) -> bool:
        if self._review_busy():
            return False
        if self.hasCurrentFixation and self.selected_aoi_id():
            return True
        return bool(self._fixation_block_reason(needs_aoi=True))

    @Property(bool, notify=reviewGateChanged)
    def confirmCurrentFixationBlocked(self) -> bool:
        return bool(self._fixation_block_reason(needs_aoi=True))

    @Property(bool, notify=reviewGateChanged)
    def canReviewAction(self) -> bool:
        """Delete AOI and Restore auto."""
        if self._review_busy():
            return False
        return self.hasCurrentFixation or bool(self._fixation_block_reason())

    @Property(bool, notify=reviewGateChanged)
    def reviewActionBlocked(self) -> bool:
        return bool(self._fixation_block_reason())

    @Property(bool, notify=versionsChanged)
    def canPublishReview(self) -> bool:
        return (
            self._review_publish_available
            and not self._review_publishing
            and not self._review_version_context_loading
        )

    @Property(bool, notify=reviewGateChanged)
    def publishReviewBlocked(self) -> bool:
        return bool(self._publish_block_reason())

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == "no_mapping_version":
            return (
                self.tr("Run AOI mapping first"),
                self.tr(
                    "There is no mapping version to review or publish yet. Run mapping on the "
                    "AOI Define page, then come back here."
                ),
            )
        if key == "no_aois_defined":
            return (
                self.tr("Define an AOI first"),
                self.tr(
                    "The AOI library is empty, so a fixation cannot be assigned to an AOI. Define "
                    "one on the AOI Define page first."
                ),
            )
        if key == "no_target_aoi":
            return (
                self.tr("Choose the target AOI"),
                self.tr(
                    "Choose the AOI this fixation belongs to. Click its card in the AOI library and "
                    "press Confirm, or press its number to assign it at once."
                ),
            )
        return super()._guard_text(key)

    def _guard_action(self, key: str) -> tuple[str, str]:
        if key in ("no_mapping_version", "no_aois_defined"):
            return self.tr("Go to AOI Define"), "aoi-define"
        return super()._guard_action(key)

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def activateFixation(self, index: int) -> None:
        if 0 <= index < len(self._fixations):
            self._selected_fixation_index = index
            row = self._fixations[index]
            self._selected_fixation_id = row["id"]
            self._review_frame_index = int(row.get("startFrame", 0))
            self._current_frame = self._review_frame_index
            self._current_time_s = float(row.get("startSeconds", 0.0))
            self._rebuild_review_timeline()
            self.fixationsChanged.emit()
            self.frameChanged.emit()
            raw_fix = next(
                (f for f in self._raw_fixations if str(_val(f, "fixation_id") or "") == self._selected_fixation_id),
                None,
            )
            if raw_fix is not None:
                self.review_current_fixation_changed.emit(raw_fix)
            if self._playback_state == PlaybackState.PLAYING:
                self.pause_requested.emit()
            self.seek_frame_requested.emit(self._review_frame_index)

    def handle_page_key_press(
        self,
        key: Any,
        modifiers: Any = Qt.KeyboardModifier.NoModifier,
    ) -> bool:
        """Handle AOI Review keyboard shortcuts routed from ``QmlPageHost``."""
        try:
            blocked_mods = (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.MetaModifier
            )
            if bool(modifiers & blocked_mods):
                return False
        except TypeError:
            pass
        key_val = int(key)
        if key_val == int(Qt.Key.Key_Left):
            self.select_previous_review_fixation()
            return True
        if key_val == int(Qt.Key.Key_Right):
            self.select_next_review_fixation()
            return True
        if key_val == int(Qt.Key.Key_Up):
            self.select_previous_review_aoi()
            return True
        if key_val == int(Qt.Key.Key_Down):
            self.select_next_review_aoi()
            return True
        if key_val in (int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter)):
            self.confirmCurrentFixation()
            return True
        if key_val in (int(Qt.Key.Key_Delete), int(Qt.Key.Key_Backspace), int(Qt.Key.Key_D)):
            self.unassignCurrent()
            return True
        if key_val == int(Qt.Key.Key_Escape):
            self.cancelCurrentFixation()
            return True
        if key_val == int(Qt.Key.Key_Space):
            self.togglePlayPause()
            return True
        if int(Qt.Key.Key_1) <= key_val <= int(Qt.Key.Key_9):
            self.assign_aoi_by_index(key_val - int(Qt.Key.Key_1) + 1)
            return True
        return False

    @Slot(float)
    def seekSeconds(self, seconds: float) -> None:
        super().seekSeconds(seconds)
        if not self._fixations:
            return
        target_s = max(0.0, float(seconds))
        target_frame = int(round(target_s * max(1.0, self._fps)))
        if self._total_frames > 0:
            target_frame = min(target_frame, self._total_frames - 1)
        idx = next(
            (
                i
                for i, row in enumerate(self._fixations)
                if row["startSeconds"] <= target_s <= max(row["startSeconds"], row.get("endSeconds", row["startSeconds"]))
            ),
            -1,
        )
        if idx < 0:
            idx = next(
                (
                    i
                    for i, row in enumerate(self._fixations)
                    if row["startFrame"] <= target_frame <= max(row["startFrame"], row.get("endFrame", row["startFrame"]))
                ),
                -1,
            )
        if idx >= 0 and idx != self._selected_fixation_index:
            self._selected_fixation_index = idx
            self._selected_fixation_id = self._fixations[idx]["id"]
            self._rebuild_review_timeline()
            self.fixationsChanged.emit()

    @Slot()
    def nextLowConfidenceFixation(self) -> None:
        self._step_low_confidence(1)

    @Slot()
    def previousLowConfidenceFixation(self) -> None:
        self._step_low_confidence(-1)

    def _step_low_confidence(self, direction: int) -> None:
        """Select the nearest low-confidence fixation forwards or backwards (wraps)."""
        n = len(self._fixations)
        if n == 0:
            return
        start = self._selected_fixation_index
        if start < 0 and direction < 0:
            start = 0
        for offset in range(1, n + 1):
            idx = (start + direction * offset) % n
            if self._fixations[idx].get("needsReview"):
                self.activateFixation(idx)
                return

    @Slot(int)
    def assign_aoi_by_index(self, one_based_index: int) -> None:
        """Assign AOI 1..9 to the current fixation (QML number-key shortcut)."""
        idx = int(one_based_index) - 1
        if 0 <= idx < len(self._aoi_rows) and self._selected_fixation_id:
            aoi_id = self._aoi_rows[idx]["id"]
            self._selected_aoi_id = aoi_id
            self._selected_review_aoi_id = aoi_id
            self.aoisChanged.emit()
            self.currentAoiChanged.emit()
            self._commit_selected_fixation("ASSIGN_FIXATION_AOI", aoi_id)

    @Slot()
    def confirmCurrentFixation(self) -> None:
        if reason := self._fixation_block_reason(needs_aoi=True):
            self._show_guard(reason)
            return
        if self._selected_fixation_id and self.selected_aoi_id() and not self._fixation_saving:
            self.confirm_current_fixation_review()

    @Slot()
    def explainVersionLocked(self) -> None:
        """A tap on the version picker while it is empty explains why."""
        if not self._review_version_history and not self._review_busy():
            self._show_guard("no_mapping_version")

    @Slot()
    def cancelCurrentFixation(self) -> None:
        self.cancel_current_fixation_review()

    @Slot(str)
    def selectVersion(self, version_id: str) -> None:
        target = str(version_id or "").strip()
        if target:
            self.review_version_selected.emit(target)

    @Slot()
    def deleteSelectedVersion(self) -> None:
        if self.canDeleteSelectedVersion and self._page6_current_recording_id:
            self.review_version_delete_requested.emit(
                self._page6_current_recording_id,
                self._review_display_version_id,
            )

    @Slot()
    def prevFixation(self) -> None:
        self.select_previous_review_fixation()

    @Slot()
    def nextFixation(self) -> None:
        self.select_next_review_fixation()

    @Slot()
    def toggleMappingMasks(self) -> None:
        self._show_mapping_masks = not self._show_mapping_masks
        self._apply_video_overlays()
        self.reviewOverlayChanged.emit()

    @Slot()
    def unassignCurrent(self) -> None:
        if reason := self._fixation_block_reason():
            self._show_guard(reason)
            return
        self._commit_selected_fixation("UNASSIGN_FIXATION_AOI")

    @Slot()
    def markNotFixation(self) -> None:
        if reason := self._fixation_block_reason():
            self._show_guard(reason)
            return
        self._commit_selected_fixation("MARK_NON_FIXATION")

    @Slot()
    def restoreAuto(self) -> None:
        if reason := self._fixation_block_reason():
            self._show_guard(reason)
            return
        self._commit_selected_fixation("RESTORE_AUTO_DECISION")

    @Slot()
    def repickSam2(self) -> None:
        """Start SAM2 re-selection for the AOI of the current fixation."""
        row = self.currentFixation
        aoi_id = str(row.get("aoiId") or self.selected_aoi_id() or "")
        if aoi_id:
            self.sam2_reselect_requested.emit(aoi_id)
        else:
            self.set_error(self.tr("Select an AOI before re-picking with SAM2."))

    @Slot()
    def applyCorrections(self) -> None:
        if self._pending_draft_count > 0:
            self.execute_pending_requested.emit()

    @Slot()
    def confirmReviewComplete(self) -> None:
        if reason := self._publish_block_reason():
            self._show_guard(reason)
            return
        if self.canPublishReview and self.reviewState != "complete":
            self.review_session_publish_requested.emit(True)

    @Slot()
    def openDefine(self) -> None:
        self.define_requested.emit()
