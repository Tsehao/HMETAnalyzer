"""ViewModel for the three-step marker-driven Epoch segmentation dialog.

Every operation goes through the bound EpochLabelingController and every state
update arrives through the dialog's controller-signal slots.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtCore import QT_TRANSLATE_NOOP

_MODES = (
    {"text": QT_TRANSLATE_NOOP("EpochMarkerViewModel", "Append non-overlapping intervals"), "value": "APPEND_NON_OVERLAPPING"},
    {"text": QT_TRANSLATE_NOOP("EpochMarkerViewModel", "Replace a generated batch"), "value": "REPLACE_GENERATED_BATCH"},
)


class EpochMarkerViewModel(QObject):
    changed = Signal()
    importRequested = Signal()
    closeRequested = Signal()
    moveRequested = Signal()

    def __init__(
        self,
        *,
        controller: Any,
        design: Any,
        current_frame_provider: Callable[[], int],
        total_frames_provider: Callable[[], int],
        draft_active_provider: Callable[[], bool],
        current_recording_provider: Callable[[], str | None],
        seek_frame: Callable[[int], None],
        target_recording_ids: Sequence[str] = (),
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._design = design
        self._current_frame = current_frame_provider
        self._total_frames = total_frames_provider
        self._draft_active = draft_active_provider
        self._current_recording = current_recording_provider
        self._seek_frame = seek_frame
        self._opened_recording = str(current_recording_provider() or "")
        self._targets = tuple(
            dict.fromkeys(str(rid).strip() for rid in (target_recording_ids or ()) if str(rid).strip())
        )
        # One checked recording that is not the previewed one still runs as a target.
        self._batch_targets = (
            self._targets if self._targets and self._targets != (self._opened_recording,) else ()
        )
        self._step = 0
        self._status = self.tr("Loading markers…")
        self._tone = "info"
        self._markers: Any = None
        self._marker_rows: list[dict[str, Any]] = []
        self._selected_marker = ""
        self._candidates: list[dict[str, str]] = []
        self._rule_set: Any = None
        self._rules: list[dict[str, str]] = []
        self._rules_dirty = False
        self._ignore_text = ""
        self._factor_index = 0
        self._level_index = 0
        self._mode_index = 0
        self._preview: Any = None
        self._preview_rows: list[dict[str, Any]] = []
        self._diagnostics: list[dict[str, str]] = []
        self._counts = self.tr("No preview generated yet")
        self._confirming = False
        self._saving = False

    # ------------------------------------------------------------------
    # QML properties
    # ------------------------------------------------------------------
    @Property(int, notify=changed)
    def stepIndex(self) -> int:
        return self._step

    @Property(str, notify=changed)
    def titleText(self) -> str:
        return self.tr("Generate intervals from markers")

    @Property(str, notify=changed)
    def contextText(self) -> str:
        if self._batch_targets:
            return self.tr("Batch mode: Epoch intervals will be generated for {batch_targets} recordings").format(batch_targets=len(self._batch_targets))
        if self._design_id():
            return self.tr("Generate Epoch intervals for this recording using the current experiment design")
        return self.tr("No factors and levels yet. Add them in the Factor and Level lists of the Frame Epoch page first")

    @Property(str, notify=changed)
    def statusText(self) -> str:
        return self._status

    @Property(str, notify=changed)
    def statusTone(self) -> str:
        return self._tone

    @Property("QVariantList", notify=changed)
    def candidates(self) -> list[dict[str, str]]:
        return list(self._candidates)

    @Property("QVariantList", notify=changed)
    def markerRows(self) -> list[dict[str, Any]]:
        return list(self._marker_rows)

    @Property(str, notify=changed)
    def selectedMarkerId(self) -> str:
        return self._selected_marker

    @Property(int, notify=changed)
    def maxFrame(self) -> int:
        return max(0, int(self._total_frames() or 0) - 1)

    @Property("QVariantList", notify=changed)
    def ruleRows(self) -> list[dict[str, str]]:
        return list(self._rules)

    @Property(bool, notify=changed)
    def rulesDirty(self) -> bool:
        return self._rules_dirty

    @Property(str, notify=changed)
    def ignoreText(self) -> str:
        return self._ignore_text

    @Property("QVariantList", notify=changed)
    def factorOptions(self) -> list[dict[str, str]]:
        return [
            {"text": str(getattr(f, "display_name", "")), "value": str(getattr(f, "factor_id", ""))}
            for f in self._active_factors()
        ]

    @Property("QVariantList", notify=changed)
    def levelOptions(self) -> list[dict[str, str]]:
        factors = self._active_factors()
        if not 0 <= self._factor_index < len(factors):
            return []
        return [
            {"text": str(getattr(l, "display_name", "")), "value": str(getattr(l, "level_id", ""))}
            for l in getattr(factors[self._factor_index], "levels", ()) or ()
            if getattr(l, "active", True)
        ]

    @Property(int, notify=changed)
    def factorIndex(self) -> int:
        return self._factor_index

    @Property(int, notify=changed)
    def levelIndex(self) -> int:
        return self._level_index

    @Property("QVariantList", constant=True)
    def modeOptions(self) -> list[dict[str, str]]:
        return [{**mode, "text": self.tr(mode["text"])} for mode in _MODES]

    @Property(int, notify=changed)
    def modeIndex(self) -> int:
        return self._mode_index

    @Property("QVariantList", notify=changed)
    def previewRows(self) -> list[dict[str, Any]]:
        return list(self._preview_rows)

    @Property("QVariantList", notify=changed)
    def diagnostics(self) -> list[dict[str, str]]:
        return list(self._diagnostics)

    @Property(str, notify=changed)
    def countsText(self) -> str:
        return self._counts

    @Property(bool, notify=changed)
    def canSaveRules(self) -> bool:
        return bool(self._design_id() and self._rules and self._rules_dirty and not self._scope_changed())

    @Property(bool, notify=changed)
    def canPreview(self) -> bool:
        has_rules = bool(self._rule_set is not None and getattr(self._rule_set, "rules", ()))
        return bool(self._design_id() and has_rules and self._markers is not None
                    and not self._rules_dirty and not self._saving and not self._scope_changed())

    @Property(bool, notify=changed)
    def canCommit(self) -> bool:
        return bool(self._preview is not None and getattr(self._preview, "submittable", False)
                    and not self._draft_active() and not self._saving and not self._scope_changed())

    @Property(bool, notify=changed)
    def confirmingCommit(self) -> bool:
        return self._confirming

    @Property(str, notify=changed)
    def confirmText(self) -> str:
        if self._batch_targets:
            return self.tr("Epoch intervals will be generated for the {batch_targets} checked recordings, each as a new draft version.").format(batch_targets=len(self._batch_targets))
        return self.tr("{preview_rows} intervals will be generated from the preview as a new Epoch draft version.").format(preview_rows=len(self._preview_rows))

    # ------------------------------------------------------------------
    # Controller slots
    # ------------------------------------------------------------------
    def set_markers(self, revision: Any) -> None:
        self._markers = revision
        self._selected_marker = ""
        self._marker_rows = [
            {
                "id": str(getattr(m, "marker_id", "")),
                "code": str(getattr(m, "marker_code", "")),
                "frame": -1 if getattr(m, "frame_idx", None) is None else int(m.frame_idx),
                "frameText": "—" if getattr(m, "frame_idx", None) is None else str(int(m.frame_idx)),
                "origin": str(getattr(m, "origin", "")),
                "pairKey": str(getattr(m, "pair_key", "") or "—"),
                "note": str(getattr(m, "note", "") or ""),
            }
            for m in tuple(getattr(revision, "markers", ()) or ())
            if not getattr(m, "tombstone", False)
        ]
        self._invalidate_preview()
        availability = str(getattr(revision, "availability", "ABSENT"))
        count = int(getattr(revision, "row_count", 0) or 0)
        rules = self.tr("Rules configured") if self._rules else self.tr("No rules configured")
        messages = {
            "ABSENT": (self.tr("No markers loaded yet. Load a file or add them manually"), "info"),
            "EMPTY": (self.tr("No markers. Load a file or add them manually"), "info"),
            "INVALID": (self.tr("The marker file is unusable. Check it and load it again"), "danger"),
            "PARTIAL": (self.tr("Markers partly usable: {count} valid rows, some rows have errors · {rules}").format(count=count, rules=rules), "warning"),
        }
        message, tone = messages.get(
            availability,
            (self.tr("{count} markers · {rules}").format(count=count, rules=rules), "success"),
        )
        self._set_status(message, tone)

    def set_candidates(self, candidates: Any) -> None:
        self._candidates = [
            {
                "name": str(getattr(c, "file_name", "?")),
                "detail": self._format_size(int(getattr(c, "size_bytes", 0) or 0)),
                "path": str(getattr(c, "relative_path", "")),
            }
            for c in tuple(candidates or ())
        ]
        self.changed.emit()

    def set_rules(self, rule_set: Any) -> None:
        self._rule_set = rule_set
        self._rules_dirty = False
        self._rules = [
            self._rule_row(
                str(getattr(r, "start_code", "")),
                str(getattr(r, "end_code", "")),
                str(getattr(r, "factor_id", "")),
                str(getattr(r, "level_id", "")),
                rule_id=str(getattr(r, "rule_id", "")),
                pair_group=str(getattr(r, "pair_group", "default") or "default"),
            )
            for r in tuple(getattr(rule_set, "rules", ()) or ())
        ]
        self._ignore_text = ",".join(tuple(getattr(rule_set, "ignore_codes", ()) or ()))
        self._invalidate_preview()
        self.changed.emit()

    def set_preview(self, preview: Any) -> None:
        self._preview = preview
        self._confirming = False
        rows = []
        for item in tuple(getattr(preview, "candidates", ()) or ()):
            start_us = getattr(item, "start_residual_us", None)
            end_us = getattr(item, "end_residual_us", None)
            residual = []
            if start_us is not None:
                residual.append(self.tr("start {value:+.1f}").format(value=start_us / 1000.0))
            if end_us is not None:
                residual.append(self.tr("end {value:+.1f}").format(value=end_us / 1000.0))
            factor_id = str(getattr(item, "factor_id", ""))
            level_id = str(getattr(item, "level_id", ""))
            rows.append({
                "startFrame": int(getattr(item, "start_frame_idx", 0)),
                "endFrame": int(getattr(item, "end_frame_idx", 0)),
                "condition": self._condition_text(factor_id, level_id),
                "startMarker": str(getattr(item, "start_marker_id", "")),
                "endMarker": str(getattr(item, "end_marker_id", "") or "—"),
                "residual": " · ".join(residual) or "—",
            })
        self._preview_rows = rows
        errors = tuple(getattr(preview, "errors", ()) or ())
        warnings = tuple(getattr(preview, "warnings", ()) or ())
        self._diagnostics = (
            [{"tone": "danger", "text": str(getattr(e, "message", e))} for e in errors]
            + [{"tone": "warning", "text": str(getattr(w, "message", w))} for w in warnings[:4]]
        )[:8]
        if self._draft_active():
            self._counts = self.tr("There is an unsaved manual interval draft. Save or cancel it first")
        else:
            self._counts = (
                self.tr("{rows} candidate intervals · {preview} existing · {preview2} overlapping").format(rows=len(rows), preview=int(getattr(preview, 'existing_section_count', 0)), preview2=int(getattr(preview, 'overlapping_existing_count', 0)))
            )
        self._set_status(self.tr("Preview updated"), "danger" if errors else "success")

    def set_error(self, error: Any) -> None:
        self._saving = False
        self._confirming = False
        self._set_status(str(getattr(error, "message", error)), "danger")

    def set_saved(self, receipt: Any) -> None:
        self._saving = False
        self._confirming = False
        self._invalidate_preview()
        if getattr(receipt, "created_revision", False):
            message = (
                self.tr("Generated {receipt} intervals (kept {receipt2}, replaced {receipt3})").format(receipt=int(getattr(receipt, 'added_section_count', 0)), receipt2=int(getattr(receipt, 'kept_section_count', 0)), receipt3=int(getattr(receipt, 'replaced_section_count', 0)))
            )
        else:
            message = self.tr("These inputs were generated before; no duplicate intervals were created")
        self._step = 2
        self._set_status(message, "success")

    def set_batch_progress(self, completed: int, stage: str) -> None:
        self._set_status(self.tr("Batch generation: {completed} done {stage}").format(completed=int(completed), stage=stage).strip(), "info")

    def set_batch_finished(self, summary: Any) -> None:
        self._saving = False
        self._confirming = False
        self._invalidate_preview()
        failed = int(getattr(summary, "failed_count", getattr(summary, "failed", 0)) or 0)
        message = self.tr("Batch generation finished, {failed} failed").format(failed=failed) if failed else self.tr("Batch generation finished")
        self._set_status(message, "warning" if failed else "success")

    # ------------------------------------------------------------------
    # QML actions
    # ------------------------------------------------------------------
    @Slot(int)
    def setStep(self, step: int) -> None:
        self._step = max(0, min(2, int(step)))
        self.changed.emit()

    @Slot()
    def close(self) -> None:
        self.closeRequested.emit()

    @Slot()
    def startMove(self) -> None:
        self.moveRequested.emit()

    @Slot()
    def requestImport(self) -> None:
        if self._guard_scope():
            self.importRequested.emit()

    def import_file(self, path: str) -> None:
        if self._guard_scope():
            self._controller.import_marker_file(path)

    @Slot()
    def discover(self) -> None:
        self._controller.discover_marker_candidates()

    @Slot(result=int)
    def currentFrame(self) -> int:
        return int(self._current_frame() or 0)

    @Slot(str)
    def selectMarker(self, marker_id: str) -> None:
        self._selected_marker = "" if marker_id == self._selected_marker else str(marker_id)
        row = self._selected_row()
        if row is not None and row["frame"] >= 0:
            self._seek_frame(int(row["frame"]))
        self.changed.emit()

    @Slot(str, str)
    def addMarker(self, code: str, frame_text: str) -> None:
        code = code.strip()
        frame = self._parse_frame(frame_text)
        if not code:
            self._set_status(self.tr("Enter a marker code"), "warning")
        elif frame is not None and self._guard_scope():
            self._controller.add_manual_marker(code, frame)

    @Slot(str, str)
    def updateSelectedMarker(self, code: str, frame_text: str) -> None:
        row = self._selected_row()
        if row is None or not self._guard_scope():
            return
        frame = self._parse_frame(frame_text) if frame_text.strip() else None
        if frame_text.strip() and frame is None:
            return
        new_code = code.strip() or None
        self._controller.update_manual_marker(
            row["id"],
            marker_code=None if new_code == row["code"] else new_code,
            frame_idx=None if frame == row["frame"] else frame,
        )

    @Slot()
    def deleteSelectedMarker(self) -> None:
        row = self._selected_row()
        if row is not None and self._guard_scope():
            self._controller.delete_manual_marker(row["id"])

    @Slot(int)
    def selectFactor(self, index: int) -> None:
        self._factor_index = int(index)
        self._level_index = 0
        self.changed.emit()

    @Slot(int)
    def selectLevel(self, index: int) -> None:
        self._level_index = int(index)
        self.changed.emit()

    @Slot(str, str)
    def addRule(self, start: str, end: str) -> None:
        start, end = start.strip(), end.strip()
        factors = self.factorOptions
        levels = self.levelOptions
        if not (start and end and 0 <= self._factor_index < len(factors)
                and 0 <= self._level_index < len(levels)):
            self._set_status(self.tr("A rule needs a START code, an END code and a factor–level"), "warning")
            return
        self._rules = [*self._rules, self._rule_row(
            start, end, factors[self._factor_index]["value"], levels[self._level_index]["value"],
        )]
        self._mark_rules_dirty()

    @Slot(int)
    def removeRule(self, index: int) -> None:
        if 0 <= index < len(self._rules):
            self._rules = [r for i, r in enumerate(self._rules) if i != index]
            self._mark_rules_dirty()

    @Slot(str)
    def setIgnoreText(self, text: str) -> None:
        if text != self._ignore_text:
            self._ignore_text = text
            self._mark_rules_dirty()

    @Slot()
    def saveRules(self) -> None:
        design_id = self._design_id()
        if not design_id:
            self._set_status(self.tr("Add factors and levels in the Factor and Level lists first"), "warning")
            return
        if not self._rules:
            self._set_status(self.tr("Add at least one START/END rule"), "warning")
            return
        if not self._guard_scope():
            return
        used: set[str] = set()
        rules = []
        for number, row in enumerate(self._rules, 1):
            rule_id = row["ruleId"] if row["ruleId"] and row["ruleId"] not in used else f"rule_{number}"
            while rule_id in used:
                number += 1
                rule_id = f"rule_{number}"
            used.add(rule_id)
            rules.append({
                "rule_id": rule_id,
                "start_code": row["start"],
                "end_code": row["end"],
                "pair_group": row["pairGroup"],
                "factor_id": row["factorId"],
                "level_id": row["levelId"],
            })
        ignore = tuple(code.strip() for code in self._ignore_text.split(",") if code.strip())
        self._controller.save_marker_rules(design_id, tuple(rules), ignore)

    @Slot(int)
    def selectMode(self, index: int) -> None:
        if 0 <= index < len(_MODES) and index != self._mode_index:
            self._mode_index = index
            self._invalidate_preview()
            self.changed.emit()

    @Slot()
    def runPreview(self) -> None:
        if not self.canPreview:
            self._set_status(self.tr("Prepare markers and save the rules first"), "warning")
            return
        self._controller.preview_segmentation(
            self._design_id(),
            marker_revision_id=self._marker_revision() or None,
            rule_revision_id=self._rule_revision() or None,
            segmentation_mode=self._mode(),
        )

    @Slot(int)
    def seekPreviewRow(self, index: int) -> None:
        if 0 <= index < len(self._preview_rows):
            self._seek_frame(int(self._preview_rows[index]["startFrame"]))

    @Slot()
    def requestCommit(self) -> None:
        if self.canCommit:
            self._confirming = True
            self.changed.emit()

    @Slot()
    def cancelCommit(self) -> None:
        self._confirming = False
        self.changed.emit()

    @Slot()
    def confirmCommit(self) -> None:
        if not self.canCommit:
            self._confirming = False
            self.changed.emit()
            return
        self._saving = True
        self._confirming = False
        self._set_status(self.tr("Saving generated intervals…"), "info")
        if self._batch_targets:
            self._controller.commit_batch_segmentation(
                target_recording_ids=self._batch_targets,
                design_revision_id=self._design_id(),
                rule_revision_id=self._rule_revision() or None,
                segmentation_mode=self._mode(),
            )
            return
        self._controller.commit_segmentation(
            self._design_id(),
            str(getattr(self._preview, "signature_sha256", "")),
            preview_id=str(getattr(self._preview, "preview_id", "")),
            marker_revision_id=self._marker_revision() or None,
            rule_revision_id=self._rule_revision() or None,
            segmentation_mode=self._mode(),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def design_revision_id(self) -> str:
        return self._design_id()

    def _design_id(self) -> str:
        return str(getattr(self._design, "design_revision_id", "") or "")

    def _marker_revision(self) -> str:
        return str(getattr(self._markers, "marker_revision_id", "") or "")

    def _rule_revision(self) -> str:
        return str(getattr(self._rule_set, "rule_revision_id", "") or "")

    def _mode(self) -> str:
        return _MODES[self._mode_index]["value"]

    def _active_factors(self) -> list[Any]:
        return [f for f in getattr(self._design, "factors", ()) or () if getattr(f, "active", True)]

    def _names(self, factor_id: str, level_id: str) -> tuple[str, str]:
        for factor in getattr(self._design, "factors", ()) or ():
            if str(getattr(factor, "factor_id", "")) != factor_id:
                continue
            for level in getattr(factor, "levels", ()) or ():
                if str(getattr(level, "level_id", "")) == level_id:
                    return str(factor.display_name), str(level.display_name)
            return str(factor.display_name), level_id
        return factor_id, level_id

    def _condition_text(self, factor_id: str, level_id: str) -> str:
        factor, level = self._names(factor_id, level_id)
        return f"{factor} = {level}"

    def _rule_row(
        self, start: str, end: str, factor_id: str, level_id: str,
        *, rule_id: str = "", pair_group: str = "default",
    ) -> dict[str, str]:
        factor, level = self._names(factor_id, level_id)
        return {
            "start": start, "end": end, "factorId": factor_id, "levelId": level_id,
            "factorName": factor, "levelName": level, "ruleId": rule_id, "pairGroup": pair_group,
        }

    def _selected_row(self) -> dict[str, Any] | None:
        return next((r for r in self._marker_rows if r["id"] == self._selected_marker), None)

    def _parse_frame(self, text: str) -> int | None:
        try:
            frame = int(str(text).strip())
        except ValueError:
            self._set_status(self.tr("The frame number must be a whole number"), "warning")
            return None
        if not 0 <= frame <= self.maxFrame:
            self._set_status(self.tr("The frame number must be between 0 and {maxFrame}").format(maxFrame=self.maxFrame), "warning")
            return None
        return frame

    def _scope_changed(self) -> bool:
        return str(self._current_recording() or "") != self._opened_recording

    def _guard_scope(self) -> bool:
        if self._scope_changed():
            self._set_status(self.tr("The recording has changed. Close and reopen this dialog"), "warning")
            return False
        return True

    def _mark_rules_dirty(self) -> None:
        self._rules_dirty = True
        self._invalidate_preview()
        self.changed.emit()

    def _invalidate_preview(self) -> None:
        self._preview = None
        self._preview_rows = []
        self._diagnostics = []
        self._counts = self.tr("No preview generated yet")
        self._confirming = False

    def _set_status(self, text: str, tone: str) -> None:
        self._status = text
        self._tone = tone
        self.changed.emit()

    @staticmethod
    def _format_size(size: int) -> str:
        if size >= 1024 * 1024:
            return f"{size / (1024 * 1024):.1f} MB"
        if size >= 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size} B"
