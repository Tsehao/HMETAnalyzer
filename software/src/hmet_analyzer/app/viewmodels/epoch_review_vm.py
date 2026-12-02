"""View-model for the QML Epoch Review page (Phase 2)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from hmet_analyzer.app.viewmodels.gps_epoch_vm import (
    GpsEpochViewModel,
    _LIGHT,
    _design_code_map,
    _format_cond_name,
    _point_in_zone_dict,
)
from hmet_analyzer.app.viewmodels.timeline_model import build_event_lanes
from hmet_analyzer.app.theme.palette import AOI_DEFAULT, GEOFENCE, MANUAL, cool_tone
from hmet_analyzer.application.dto.epoch import (
    EpochFactorAssignmentView,
    SaveEpochSectionCommand,
)
from hmet_analyzer.application.dto.sync_preview import PlaybackState

_VALID_FILTERS = ("all", "unreviewed", "gps", "manual", "flagged")


class EpochReviewViewModel(GpsEpochViewModel):
    """Per-interval verification & publish view-model sharing the GPS Epoch controller."""

    # --- Extra Coordinator action signals ---
    section_review_status_requested = Signal(str, str)  # (section_id, "confirmed"|"unreviewed")
    restore_gps_section_requested = Signal(str)  # (section_id,)
    publish_review_requested = Signal()

    # --- Local QML notify signals ---
    reviewQueueChanged = Signal()
    reviewSelectionChanged = Signal()
    reviewOptionsChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._review_filter = "all"
        self._all_intervals: list[dict[str, Any]] = []
        self._filtered_intervals: list[dict[str, Any]] = []
        self._filter_counts: dict[str, int] = {k: 0 for k in _VALID_FILTERS}
        self._selected_interval_id = ""
        self._pending_next_after_confirm = False

        self._draft_review_start = 0
        self._draft_review_end = 0
        self._draft_review_factor_id = ""
        self._draft_review_level_id = ""
        self._draft_review_dirty = False
        self._active_boundary = ""

        self._show_gps_map = True
        self._loop_interval = False

    # ------------------------------------------------------------------
    # State sync from Bridge
    # ------------------------------------------------------------------
    def reset_project_context(self, *args: Any) -> None:
        super().reset_project_context(*args)
        self._all_intervals = []
        self._filtered_intervals = []
        self._filter_counts = {k: 0 for k in _VALID_FILTERS}
        self._selected_interval_id = ""
        self._draft_review_dirty = False
        self.reviewQueueChanged.emit()
        self.reviewSelectionChanged.emit()

    def set_experiment_design(self, design: Any) -> None:
        super().set_experiment_design(design)
        self._rebuild_review_queue(preserve_selection=True, seek=False)

    def set_section_revision(self, revision: Any) -> None:
        super().set_section_revision(revision)
        self._rebuild_review_queue(preserve_selection=True, seek=False)
        if self._pending_next_after_confirm:
            self._pending_next_after_confirm = False
            self._advance_to_next_unreviewed()

    def set_presentation(self, presentation: Any) -> None:
        super().set_presentation(presentation)
        if (
            self._loop_interval
            and self._playback_state == PlaybackState.PLAYING
            and self._draft_review_end > self._draft_review_start
            and self._current_frame >= self._draft_review_end
        ):
            self.seek_and_play_requested.emit(self._draft_review_start)

    def _rebuild_review_queue(self, *, preserve_selection: bool = True, seek: bool = False) -> None:
        if self._section_revision is None:
            self._all_intervals = []
            self._filtered_intervals = []
            self._filter_counts = {k: 0 for k in _VALID_FILTERS}
            self._selected_interval_id = ""
            self._sync_draft_from_selection()
            self.reviewQueueChanged.emit()
            self.reviewSelectionChanged.emit()
            return

        cond_by_id = {
            str(getattr(c, "condition_id", "") or ""): c
            for c in getattr(self._section_revision, "conditions", ()) or ()
        }
        code_map = _design_code_map(self._design)
        f_names, l_names = self._level_lookup()
        fps = self._fps if self._fps > 0 else 30.0
        rev_status = str(getattr(self._section_revision, "status", "") or "").upper()
        is_finalized = rev_status == "FINALIZED"

        raw_sections = sorted(
            getattr(self._section_revision, "sections", ()) or (),
            key=lambda item: (int(getattr(item, "start_frame_idx", 0)), int(getattr(item, "end_frame_idx", 0))),
        )
        zone_colors = {z["zone_id"]: cool_tone(z.get("color_hex"), GEOFENCE) for z in self._geofences}

        items: list[dict[str, Any]] = []
        for idx, sec in enumerate(raw_sections):
            sec_id = str(getattr(sec, "section_id", "") or "")
            sf = int(getattr(sec, "start_frame_idx", 0))
            ef = int(getattr(sec, "end_frame_idx", 0))
            s_us = getattr(sec, "start_time_us", None)
            e_us = getattr(sec, "end_time_exclusive_us", None)
            if s_us is not None and e_us is not None and e_us >= s_us:
                dur_s = (int(e_us) - int(s_us)) / 1_000_000.0
            else:
                dur_s = max(0, ef - sf + 1) / fps

            cid = str(getattr(sec, "condition_id", "") or "")
            cond = cond_by_id.get(cid)
            assigns = tuple(getattr(cond, "assignments", ()) or ()) if cond is not None else tuple(getattr(sec, "assignments", ()) or ())
            fid = str(getattr(assigns[0], "factor_id", "") or "") if assigns else ""
            lid = str(getattr(assigns[0], "level_id", "") or "") if assigns else ""
            if not fid and lid:
                for kf, kl in code_map:
                    if kl == lid:
                        fid = kf
                        break
            code = code_map.get((fid, lid), "") if (fid and lid) else ""
            fn = f_names.get(fid, "")
            ln = l_names.get((fid, lid), "")
            cond_name = str(getattr(cond, "display_name", "") or "") if cond is not None else ""
            if not cond_name:
                cond_name = _format_cond_name(fn, ln) if (fn or ln) else sec_id

            raw_origin = str(getattr(sec, "origin", "manual") or "manual")
            is_gps = raw_origin in {"gps_geofence", "manual_edit_of_generated"}
            origin_badge = "GPS" if raw_origin == "gps_geofence" else (self.tr("GPS*") if is_gps else self.tr("Manual"))
            zone_id = str(getattr(sec, "source_zone_id", "") or "")
            zone_name = str(getattr(sec, "source_zone_name", "") or "")
            trimmed = bool(getattr(sec, "overlap_trimmed", False))
            can_restore = bool(getattr(sec, "can_restore_gps", False))
            r_status = str(getattr(sec, "review_status", "unreviewed") or "unreviewed").lower()
            if is_finalized:
                r_status = "confirmed"

            if r_status == "confirmed":
                state_lbl, state_tone = self.tr("Confirmed"), "success"
            elif trimmed:
                state_lbl, state_tone = self.tr("Trimmed"), "warning"
            elif r_status == "edited" or raw_origin == "manual_edit_of_generated":
                state_lbl, state_tone = self.tr("Edited"), "info"
            else:
                state_lbl, state_tone = self.tr("Pending"), "neutral"

            color_hex = (
                zone_colors.get(zone_id)
                or (cool_tone(getattr(cond, "color_hex", ""), default="") if cond is not None else "")
                or (GEOFENCE if is_gps else MANUAL)
            )
            items.append(
                {
                    "id": sec_id,
                    "index": idx,
                    "indexLabel": f"#{idx + 1}",
                    "conditionCode": code or cond_name,
                    "conditionName": cond_name,
                    "factorId": fid,
                    "levelId": lid,
                    "factorName": fn,
                    "levelName": ln,
                    "startFrame": sf,
                    "endFrame": ef,
                    "durationText": f"{dur_s:.1f}s",
                    "rangeText": f"F{sf}–{ef} · {dur_s:.1f}s",
                    "originRaw": raw_origin,
                    "origin": origin_badge,
                    "originTone": "info" if is_gps else "neutral",
                    "isGps": is_gps,
                    "reviewStatus": r_status,
                    "stateLabel": state_lbl,
                    "stateTone": state_tone,
                    "sourceZoneId": zone_id,
                    "sourceZoneName": zone_name or (str(getattr(sec, "note", "") or "") or (self.tr("Manual interval") if not is_gps else self.tr("GPS Geofence"))),
                    "overlapTrimmed": trimmed,
                    "canRestoreGps": can_restore,
                    "flagged": trimmed or dur_s < 0.4,
                    "colorHex": color_hex,
                }
            )

        self._all_intervals = items
        self._filter_counts = {
            "all": len(items),
            "unreviewed": sum(1 for x in items if x["reviewStatus"] != "confirmed"),
            "gps": sum(1 for x in items if x["isGps"]),
            "manual": sum(1 for x in items if not x["isGps"]),
            "flagged": sum(1 for x in items if x["flagged"]),
        }
        self._apply_filter()

        valid_ids = {x["id"] for x in self._all_intervals}
        if not preserve_selection or self._selected_interval_id not in valid_ids:
            self._selected_interval_id = (
                self._filtered_intervals[0]["id"]
                if self._filtered_intervals
                else (self._all_intervals[0]["id"] if self._all_intervals else "")
            )
        self._sync_draft_from_selection()
        self._rebuild_timeline_lanes()
        self.reviewQueueChanged.emit()
        self.reviewSelectionChanged.emit()
        if seek and self._selected_interval_id:
            self._seek_to_selected_start()

    def _rebuild_timeline_lanes(self) -> None:
        """Review timeline keeps ocular/AOI/Epoch lanes and drops the empty Geofence preview lane."""
        lanes = build_event_lanes(self._timeline_events)
        mapped: list[list[float]] = []
        fixation_blocks: list[list[float]] = []
        for fixation in self._timeline_fixations:
            onset = getattr(fixation, "onset_us", None) if not isinstance(fixation, Mapping) else fixation.get("onset_us")
            offset = getattr(fixation, "offset_us", None) if not isinstance(fixation, Mapping) else fixation.get("offset_us")
            if onset is None or offset is None:
                continue
            block = [float(onset) / 1_000_000.0, float(offset) / 1_000_000.0]
            fixation_blocks.append(block)
            decision = str((getattr(fixation, "effective_decision", None) if not isinstance(fixation, Mapping) else fixation.get("effective_decision")) or "AUTO").upper()
            aoi_id = (getattr(fixation, "effective_aoi_id", None) if not isinstance(fixation, Mapping) else fixation.get("effective_aoi_id")) or (
                getattr(fixation, "automatic_aoi_id", None) if not isinstance(fixation, Mapping) else fixation.get("automatic_aoi_id")
            )
            if aoi_id and decision not in {"UNASSIGNED", "MANUAL_UNASSIGNED", "NON_FIXATION"}:
                mapped.append(block)
        if not lanes[0]["blocks"]:
            lanes[0]["blocks"] = fixation_blocks
        lanes.append({"name": "AOI", "color": AOI_DEFAULT, "blocks": mapped})

        if self._show_epochs:
            cond_colors = {
                str(getattr(c, "condition_id", "")): cool_tone(getattr(c, "color_hex", ""), default=_LIGHT["primary"])
                for c in (getattr(self._section_revision, "conditions", ()) or ())
            }
            item_by_id = {x["id"]: x for x in self._all_intervals}
            epochs: list[dict[str, Any]] = []
            for sec in getattr(self._section_revision, "sections", ()) or ():
                sec_id = str(getattr(sec, "section_id", "") or "")
                s_us = getattr(sec, "start_time_us", None)
                e_us = getattr(sec, "end_time_exclusive_us", None)
                if s_us is not None and e_us is not None:
                    start_s, end_s = s_us / 1_000_000.0, e_us / 1_000_000.0
                else:
                    sf = getattr(sec, "start_frame_idx", 0)
                    ef = getattr(sec, "end_frame_idx", 0)
                    start_s, end_s = sf / max(1.0, self._fps), (ef + 1) / max(1.0, self._fps)
                origin = str(getattr(sec, "origin", "manual") or "manual")
                cid = str(getattr(sec, "condition_id", "") or "")
                meta = item_by_id.get(sec_id, {})
                epochs.append(
                    {
                        "start": start_s,
                        "end": end_s,
                        "color": meta.get("colorHex") or (MANUAL if origin == "manual" else cond_colors.get(cid, _LIGHT["primary"])),
                        "label": meta.get("conditionCode") or meta.get("conditionName") or "",
                        "manual": origin == "manual",
                        "selected": bool(sec_id and sec_id == self._selected_interval_id),
                    }
                )
            lanes.append({"name": self.tr("Epoch"), "color": _LIGHT["primary"], "blocks": epochs})
        self._timeline_lanes = lanes
        self.timelineChanged.emit()

    def _apply_filter(self) -> None:
        fk = self._review_filter
        if fk == "unreviewed":
            self._filtered_intervals = [x for x in self._all_intervals if x["reviewStatus"] != "confirmed"]
        elif fk == "gps":
            self._filtered_intervals = [x for x in self._all_intervals if x["isGps"]]
        elif fk == "manual":
            self._filtered_intervals = [x for x in self._all_intervals if not x["isGps"]]
        elif fk == "flagged":
            self._filtered_intervals = [x for x in self._all_intervals if x["flagged"]]
        else:
            self._filtered_intervals = list(self._all_intervals)

    def _sync_draft_from_selection(self) -> None:
        item = self.selectedInterval
        if not item:
            self._draft_review_start = 0
            self._draft_review_end = 0
            self._draft_review_factor_id = ""
            self._draft_review_level_id = ""
            self._draft_review_dirty = False
            self._active_boundary = ""
            return
        self._draft_review_start = int(item["startFrame"])
        self._draft_review_end = int(item["endFrame"])
        self._draft_review_factor_id = str(item.get("factorId") or "")
        self._draft_review_level_id = str(item.get("levelId") or "")
        self._draft_review_dirty = False
        if item.get("sourceZoneId"):
            self._selected_zone_id = str(item["sourceZoneId"])
            self.geofencesChanged.emit()

    def _seek_to_selected_start(self) -> None:
        item = self.selectedInterval
        if not item:
            return
        self._active_boundary = "start"
        self.reviewSelectionChanged.emit()
        self.seekToFrame(int(item["startFrame"]))

    def _advance_to_next_unreviewed(self) -> None:
        if not self._all_intervals:
            return
        cur_idx = next(
            (i for i, x in enumerate(self._all_intervals) if x["id"] == self._selected_interval_id),
            -1,
        )
        ordered = self._all_intervals[cur_idx + 1 :] + self._all_intervals[: max(0, cur_idx + 1)]
        nxt = next((x for x in ordered if x["reviewStatus"] != "confirmed"), None)
        if nxt is not None:
            self.selectInterval(nxt["id"])

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------
    @Property(str, notify=reviewQueueChanged)
    def reviewFilter(self) -> str:
        return self._review_filter

    @Property("QVariantMap", notify=reviewQueueChanged)
    def filterCounts(self) -> dict[str, int]:
        return dict(self._filter_counts)

    @Property("QVariantList", notify=reviewQueueChanged)
    def reviewIntervals(self) -> list[dict[str, Any]]:
        return self._filtered_intervals

    @Property(int, notify=reviewQueueChanged)
    def totalIntervalCount(self) -> int:
        return len(self._all_intervals)

    @Property(int, notify=reviewQueueChanged)
    def confirmedIntervalCount(self) -> int:
        return sum(1 for x in self._all_intervals if x["reviewStatus"] == "confirmed")

    @Property(int, notify=reviewQueueChanged)
    def flaggedIntervalCount(self) -> int:
        return self._filter_counts.get("flagged", 0)

    @Property(float, notify=reviewQueueChanged)
    def reviewProgress(self) -> float:
        total = len(self._all_intervals)
        return (self.confirmedIntervalCount / total) if total > 0 else 0.0

    @Property(bool, notify=reviewQueueChanged)
    def canPublishReview(self) -> bool:
        # No intervals is a fixable block (publishBlocked), so Publish stays clickable.
        return not self.isFinalized

    @Property(bool, notify=reviewQueueChanged)
    def publishBlocked(self) -> bool:
        return not self.isFinalized and len(self._all_intervals) == 0

    @Property(str, notify=reviewSelectionChanged)
    def selectedIntervalId(self) -> str:
        return self._selected_interval_id

    @Property(int, notify=reviewSelectionChanged)
    def selectedIntervalIndex(self) -> int:
        return next(
            (i for i, x in enumerate(self._filtered_intervals) if x["id"] == self._selected_interval_id),
            -1,
        )

    @Property("QVariantMap", notify=reviewSelectionChanged)
    def selectedInterval(self) -> dict[str, Any]:
        for x in self._all_intervals:
            if x["id"] == self._selected_interval_id:
                return dict(x)
        return {}

    @Property(bool, notify=reviewSelectionChanged)
    def hasSelectedInterval(self) -> bool:
        return bool(self.selectedInterval)

    @Property(int, notify=reviewSelectionChanged)
    def draftStartFrame(self) -> int:
        return self._draft_review_start

    @Property(int, notify=reviewSelectionChanged)
    def draftEndFrame(self) -> int:
        return self._draft_review_end

    @Property(str, notify=reviewSelectionChanged)
    def draftFactorId(self) -> str:
        return self._draft_review_factor_id

    @Property(str, notify=reviewSelectionChanged)
    def draftLevelId(self) -> str:
        return self._draft_review_level_id

    @Property("QVariantList", notify=reviewSelectionChanged)
    def draftLevelOptions(self) -> list[dict[str, str]]:
        fid = self._draft_review_factor_id
        if not fid or self._design is None:
            return []
        factor = next((f for f in self._active_factors() if f.factor_id == fid), None)
        if factor is None:
            return []
        return [
            {"value": lv.level_id, "text": lv.display_name}
            for lv in sorted(
                [item for item in getattr(factor, "levels", ()) if getattr(item, "active", True)],
                key=lambda item: (getattr(item, "order", 0), item.level_id),
            )
        ]

    @Property(str, notify=reviewSelectionChanged)
    def draftConditionCode(self) -> str:
        if not self._draft_review_factor_id or not self._draft_review_level_id:
            return ""
        return _design_code_map(self._design).get(
            (self._draft_review_factor_id, self._draft_review_level_id), ""
        )

    @Property(bool, notify=reviewSelectionChanged)
    def draftDirty(self) -> bool:
        return self._draft_review_dirty

    @Property(str, notify=reviewSelectionChanged)
    def activeBoundary(self) -> str:
        return self._active_boundary

    @Property(bool, notify=reviewOptionsChanged)
    def showGpsMap(self) -> bool:
        return self._show_gps_map

    @Property(bool, notify=reviewOptionsChanged)
    def loopInterval(self) -> bool:
        return self._loop_interval

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(str)
    def setReviewFilter(self, filter_key: str) -> None:
        norm = str(filter_key or "all").strip().lower()
        if norm not in _VALID_FILTERS or norm == self._review_filter:
            return
        self._review_filter = norm
        self._apply_filter()
        if self._filtered_intervals and not any(x["id"] == self._selected_interval_id for x in self._filtered_intervals):
            self._selected_interval_id = self._filtered_intervals[0]["id"]
            self._sync_draft_from_selection()
        self.reviewQueueChanged.emit()
        self.reviewSelectionChanged.emit()

    @Slot(str)
    def selectInterval(self, section_id: str) -> None:
        sid = str(section_id or "").strip()
        if not sid or not any(x["id"] == sid for x in self._all_intervals):
            return
        self._selected_interval_id = sid
        self._sync_draft_from_selection()
        self._rebuild_timeline_lanes()
        self._seek_to_selected_start()

    @Slot(int)
    def seekToTrackIndex(self, idx: int) -> None:
        if not (0 <= idx < len(self._raw_track_points)):
            return
        pt = self._raw_track_points[idx]
        self._track_index = idx
        self._update_telemetry_at(idx)
        self.gpsChanged.emit()
        if self._total_frames <= 0:
            self.set_notice(self.tr("Video frames of this recording are not loaded yet, so this GPS track point cannot be located."))
            return
        t_us = pt["t_session_us"]
        frame = min(
            self._total_frames - 1,
            max(0, int(round((max(0, t_us) / 1_000_000.0) * max(1.0, self._fps)))),
        )
        self.seekToFrame(frame)
        matched = next(
            (x for x in self._all_intervals if int(x["startFrame"]) <= frame <= int(x["endFrame"])),
            None,
        )
        if matched is not None:
            self._selected_interval_id = matched["id"]
            self._sync_draft_from_selection()
            self._rebuild_timeline_lanes()
            self.reviewSelectionChanged.emit()
            self.set_notice(self.tr("Jumped to interval {value} · {value2} (frame {frame})").format(value=matched['indexLabel'], value2=matched['conditionCode'], frame=frame))
            return
        hit_zone = next(
            (
                z for z in sorted(self._geofences, key=lambda item: int(item.get("priority") or 1))
                if z.get("enabled", True) and _point_in_zone_dict(pt["lat"], pt["lon"], z)
            ),
            None,
        )
        if hit_zone is not None:
            if hit_zone["zone_id"] != self._selected_zone_id:
                self._selected_zone_id = hit_zone["zone_id"]
                self.geofencesChanged.emit()
            self.set_notice(
                self.tr("Frame {frame} is inside geofence “{value}” but no Epoch interval exists yet. Click Compute Epochs on the GPS Epoch page first.").format(frame=frame, value=hit_zone['name'])
            )
        else:
            self.set_notice(self.tr("Frame {frame} does not belong to any Epoch interval yet.").format(frame=frame))

    @Slot(str)
    def selectIntervalByZone(self, zone_id: str) -> None:
        zid = str(zone_id or "").strip()
        if not zid:
            return
        matched = next((x for x in self._all_intervals if x.get("sourceZoneId") == zid), None)
        if matched is not None:
            self.selectInterval(matched["id"])
        else:
            self.set_notice(self.tr("This geofence has no Epoch interval yet. Click Compute Epochs on the GPS Epoch page first."))

    @Slot()
    def prevInterval(self) -> None:
        rows = self._filtered_intervals
        if not rows:
            return
        idx = self.selectedIntervalIndex
        target_idx = max(0, idx - 1) if idx > 0 else 0
        self.selectInterval(rows[target_idx]["id"])

    @Slot()
    def nextInterval(self) -> None:
        rows = self._filtered_intervals
        if not rows:
            return
        idx = self.selectedIntervalIndex
        target_idx = min(len(rows) - 1, idx + 1) if idx >= 0 else 0
        self.selectInterval(rows[target_idx]["id"])

    @Slot()
    def nextUnreviewedInterval(self) -> None:
        self._advance_to_next_unreviewed()

    @Slot(str)
    def jumpToBoundary(self, which: str) -> None:
        if not self.hasSelectedInterval:
            return
        norm = str(which or "start").strip().lower()
        if norm == "end":
            frame = self._draft_review_end
        elif norm == "mid":
            frame = (self._draft_review_start + self._draft_review_end) // 2
        else:
            norm = "start"
            frame = self._draft_review_start
        self._active_boundary = norm
        self.reviewSelectionChanged.emit()
        self.seekToFrame(frame)

    @Slot(int)
    def setDraftStartFrame(self, frame: int) -> None:
        if not self.hasSelectedInterval or self.isFinalized:
            return
        self._draft_review_start = max(0, int(frame))
        if self._draft_review_end < self._draft_review_start:
            self._draft_review_end = self._draft_review_start
        self._draft_review_dirty = True
        self.reviewSelectionChanged.emit()

    @Slot(int)
    def setDraftEndFrame(self, frame: int) -> None:
        if not self.hasSelectedInterval or self.isFinalized:
            return
        limit = max(0, self._total_frames - 1) if self._total_frames > 0 else 10**9
        self._draft_review_end = min(limit, max(self._draft_review_start, int(frame)))
        self._draft_review_dirty = True
        self.reviewSelectionChanged.emit()

    @Slot(int)
    def nudgeDraftStart(self, delta: int) -> None:
        self.setDraftStartFrame(self._draft_review_start + int(delta))
        self.jumpToBoundary("start")

    @Slot(int)
    def nudgeDraftEnd(self, delta: int) -> None:
        self.setDraftEndFrame(self._draft_review_end + int(delta))
        self.jumpToBoundary("end")

    @Slot()
    def captureStartFromCurrent(self) -> None:
        self.setDraftStartFrame(self._current_frame)

    @Slot()
    def captureEndFromCurrent(self) -> None:
        self.setDraftEndFrame(self._current_frame)

    def _select_added_design_item(self, target: str, factor_id: str, level_id: str) -> None:
        if target == "review" and factor_id:
            self.setDraftFactor(factor_id)
            if level_id:
                self.setDraftLevel(level_id)
            return
        super()._select_added_design_item(target, factor_id, level_id)

    @Slot(str)
    def setDraftFactor(self, factor_id: str) -> None:
        if not self.hasSelectedInterval or self.isFinalized:
            return
        fid = str(factor_id or "").strip()
        if not fid or fid == self._draft_review_factor_id:
            return
        self._draft_review_factor_id = fid
        opts = self.draftLevelOptions
        self._draft_review_level_id = opts[0]["value"] if opts else ""
        self._draft_review_dirty = True
        self.reviewSelectionChanged.emit()

    @Slot(str)
    def setDraftLevel(self, level_id: str) -> None:
        if not self.hasSelectedInterval or self.isFinalized:
            return
        lid = str(level_id or "").strip()
        if not lid or lid == self._draft_review_level_id:
            return
        self._draft_review_level_id = lid
        self._draft_review_dirty = True
        self.reviewSelectionChanged.emit()

    @Slot()
    def saveIntervalEdit(self) -> None:
        item = self.selectedInterval
        if item and self.isFinalized:
            self._show_guard("finalized")
            return
        if (
            not item
            or self._source is None
            or self._design is None
            or not self._draft_review_factor_id
            or not self._draft_review_level_id
        ):
            return
        project_id = self._project_id or getattr(self._source, "project_id", "") or ""
        if not project_id:
            return
        start_time_us, end_time_exclusive_us, time_quality = self._epoch_time_bounds(
            self._draft_review_start, self._draft_review_end
        )
        source_id = str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene")
        cmd = SaveEpochSectionCommand(
            project_id=project_id,
            recording_id=str(getattr(self._source, "recording_id", "") or ""),
            based_on_revision_id=getattr(self._section_revision, "epoch_revision_id", None),
            design_revision_id=self._design.design_revision_id,
            assignments=(EpochFactorAssignmentView(self._draft_review_factor_id, self._draft_review_level_id),),
            start_frame_idx=self._draft_review_start,
            end_frame_idx=self._draft_review_end,
            start_time_us=start_time_us,
            end_time_exclusive_us=end_time_exclusive_us,
            time_quality=time_quality,
            frame_rate=float(getattr(self._source, "fps", 0.0) or 0.0) or None,
            video_sha256=str(getattr(self._source, "video_sha256", "") or ""),
            total_frames=self._total_frames,
            edited_section_id=item["id"],
            note=None,
            analysis_source_id=source_id,
            analysis_source_kind="synced_external" if source_id != "original_scene" else "original_scene",
            event_projection_id=getattr(self._source, "event_projection_id", None),
        )
        self._draft_review_dirty = False
        self.save_section_requested.emit(cmd)
        self.reviewSelectionChanged.emit()

    @Slot()
    def confirmAndNext(self) -> None:
        item = self.selectedInterval
        if not item:
            return
        if self.isFinalized:
            self._show_guard("finalized")
            return
        if self._draft_review_dirty:
            self._pending_next_after_confirm = True
            self.saveIntervalEdit()
            return
        self._pending_next_after_confirm = True
        self.section_review_status_requested.emit(item["id"], "confirmed")

    @Slot()
    def deleteSelectedInterval(self) -> None:
        item = self.selectedInterval
        if item and self.isFinalized:
            self._show_guard("finalized")
            return
        if item:
            self.delete_section_requested.emit(item["id"])

    @Slot()
    def restoreSelectedGpsAuto(self) -> None:
        item = self.selectedInterval
        if item and item.get("canRestoreGps") and self.isFinalized:
            self._show_guard("finalized")
            return
        if item and item.get("canRestoreGps"):
            self.restore_gps_section_requested.emit(item["id"])

    @Slot()
    def publishReview(self) -> None:
        if self.publishBlocked:
            self._show_guard("no_intervals")
            return
        if self.canPublishReview:
            self.publish_review_requested.emit()

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == "no_intervals":
            return (
                self.tr("Compute or label epochs first"),
                self.tr(
                    "This recording has no epoch intervals to review yet. Compute them in GPS Epoch, "
                    "or label them in Labels, then publish here."
                ),
            )
        if key == "finalized":
            return (
                self.tr("Review is locked"),
                self.tr("This review is published, so its intervals are locked. Click Reopen Review to edit them."),
            )
        return super()._guard_text(key)

    def _guard_action(self, key: str) -> tuple[str, str]:
        if key == "no_intervals":
            return self.tr("Go to GPS Epoch"), "gps-epoch"
        return super()._guard_action(key)

    @Slot()
    def toggleGpsMap(self) -> None:
        self._show_gps_map = not self._show_gps_map
        self.reviewOptionsChanged.emit()

    @Slot()
    def toggleLoopInterval(self) -> None:
        self._loop_interval = not self._loop_interval
        self.reviewOptionsChanged.emit()

    @Slot()
    def openGpsEpoch(self) -> None:
        self.gps_entry_requested.emit()

    @Slot()
    def openEpochLabels(self) -> None:
        self.back_to_epoch_requested.emit()
