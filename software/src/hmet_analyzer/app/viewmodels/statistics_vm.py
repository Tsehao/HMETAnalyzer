"""Shared view-model for QML Statistics and Export pages (Q5.8 / Q5.9)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
import re
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from hmet_analyzer.app.analysis_source_display import analysis_source_display_name
from hmet_analyzer.app.qml.table_model import SimpleTableModel
from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.app.viewmodels._guide_context import guide_context

_ID_COLUMN_NAMES = frozenset({
    "SUBJECT",
    "PARTICIPANT",
    "RECORDING",
    "EPOCH_ID",
    "CODE",
    "CONDITION",
    "AOI",
    "ID",
    "ROW_ID",
})
_GROUP_COLUMN_PRIORITY = ("CODE", "CONDITION", "AOI", "SUBJECT", "RECORDING")
_NUMERIC_PREFIX_RE = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(?:[a-zA-Z%/]+(?:/[a-zA-Z]+)*)?\s*$")


# Guard keys (workflow hints, see PageViewModel): the page frames the item each key names.
GUARD_SOURCES_NONE = "sources_none"
GUARD_SOURCES_ERROR = "sources_error"
GUARD_SOURCES_NOT_READY = "sources_not_ready"
GUARD_SOURCES_NOT_INCLUDED = "sources_not_included"
GUARD_METRICS_NONE = "metrics_none"
GUARD_EXPORT_NO_DATASET = "export_no_dataset"

# Page step (StatisticsPage.activeStep) that holds the item each key frames.
_GUARD_STEPS = {
    GUARD_SOURCES_NONE: 0,
    GUARD_SOURCES_ERROR: 0,
    GUARD_SOURCES_NOT_READY: 0,
    GUARD_SOURCES_NOT_INCLUDED: 0,
    GUARD_METRICS_NONE: 1,
    GUARD_EXPORT_NO_DATASET: 3,
}


def _parse_numeric(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) else None
    text = str(raw or "").strip().replace(",", "")
    if not text:
        return None
    m = _NUMERIC_PREFIX_RE.match(text)
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _format_stat_value(value: float) -> str:
    if not math.isfinite(value):
        return "—"
    if abs(value - round(value)) < 1e-6:
        return f"{int(round(value)):,}"
    if abs(value) >= 1000:
        return f"{value:,.1f}"
    if abs(value) >= 10:
        return f"{value:.1f}"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _factor_level_label(factor_name: str, level_name: str, max_chars: int = 18) -> str:
    """``因子_水平`` (same rule as the Epoch pages); long labels drop the middle."""
    parts = [p for p in (str(factor_name or "").strip(), str(level_name or "").strip()) if p]
    text = "_".join(parts)
    if len(text) <= max_chars:
        return text
    head = (max_chars - 1) // 2
    return f"{text[:head]}…{text[-(max_chars - 1 - head):]}"


class _StepStackShim(QObject):
    """Lightweight shim matching ``page9_step_stack.currentIndex()`` + ``currentChanged``."""

    currentChanged = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._index = 0

    def currentIndex(self) -> int:  # noqa: N802
        return self._index

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        idx = max(0, min(3, int(index)))
        if idx != self._index:
            self._index = idx
            self.currentChanged.emit(idx)


# Tour shown for each step. Both sidebar entries (Statistics & export settings,
# Export preview) open this page, so both shell keys follow the step.
_STEP_TOURS = ("statistics", "statistics.conditions", "statistics.dataset", "export")
_STEP_TOUR_PAGES = ("statistics", "export")


def _publish_step_tour(step: int) -> None:
    tour = _STEP_TOURS[max(0, min(len(_STEP_TOURS) - 1, int(step)))]
    for page in _STEP_TOUR_PAGES:
        guide_context().set_context(page, tour)


class StatisticsViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``StatisticsWorkspace`` + ``ResultsWorkspace``."""

    hold_notifies_when_hidden = True

    _PAGE9_STEPS = ("sources", "conditions", "dataset", "export")

    # --- Original StatisticsWorkspace + ResultsWorkspace signals ---
    participant_selected = Signal(str)
    recipe_save_requested = Signal(object)
    recipe_validate_requested = Signal(object)
    dataset_create_requested = Signal(object)
    dataset_preview_requested = Signal(object)
    dataset_export_requested = Signal(object)
    individual_compute_requested = Signal(object)
    group_compute_requested = Signal(object)
    export_requested = Signal(object)
    analysis_source_changed = Signal(str, str)
    recording_sources_retry_requested = Signal()
    epoch_navigation_requested = Signal()
    draft_started = Signal()
    go_to_conditions_requested = Signal()

    # --- QML notify signals ---
    stepChanged = Signal()
    sourcesChanged = Signal()
    catalogChanged = Signal()
    datasetChanged = Signal()
    exportChanged = Signal()
    # Distribution chart only: export settings changes must not rebuild the chart
    # (a shared signal made the panel flash on every Target / format click).
    distributionChanged = Signal()
    # Re-evaluates the lock properties (selectReadyBlocked, previewBlocked, ...).
    blocksChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.default_export_root_provider: Any = None
        self.page9_step_stack = _StepStackShim(self)
        self.page9_step_stack.currentChanged.connect(lambda _i: self.stepChanged.emit())
        self.page9_step_stack.currentChanged.connect(_publish_step_tour)
        _publish_step_tour(self.page9_step_stack.currentIndex())
        # Every state the lock properties read changes together with one of these.
        self.sourcesChanged.connect(self.blocksChanged)
        self.catalogChanged.connect(self.blocksChanged)
        self.datasetChanged.connect(self.blocksChanged)

        self._project_id = ""
        self._project_name = ""
        self._controller: Any = None
        self._has_draft = False
        self._validation_message = ""
        self._participants: list[Any] = []
        self._sources: list[Any] = []
        self._pending_recordings: list[Any] = []
        self._source_rows: list[dict[str, Any]] = []
        self._included_source_ids: set[str] = set()
        self._seen_source_ids: set[str] = set()
        self._sources_loading = False
        self._sources_error = ""
        self._condition_summary: list[dict[str, Any]] = []
        self._metric_catalog: list[dict[str, Any]] = []
        self._selected_metric_ids: set[str] = set()
        self._preset_catalog: list[dict[str, str]] = []
        self._selected_recipe_id = ""
        self._recipe: Any = None
        self._dataset: Any = None
        self._dataset_summaries: list[Any] = []
        self._dataset_preview_rows: list[list[str]] = []
        self._dataset_preview_columns: list[str] = ["SUBJECT", "RECORDING", "CONDITION", "VALUE"]
        self._preview_table_model = SimpleTableModel(self._dataset_preview_columns, self._dataset_preview_rows, self)
        self._distribution_bars: list[float] = []
        self._distribution_metric_options: list[str] = []
        self._distribution_metric_index: int = 0
        self._distribution_items: list[dict[str, Any]] = []
        self._distribution_stats: dict[str, Any] = {
            "hasData": False,
            "metricName": "",
            "modeLabel": "",
            "n": 0,
            "mean": "—",
            "sd": "—",
            "median": "—",
            "rangeText": "—",
        }
        self._descriptive_rows: list[dict[str, Any]] = []

        self._export_target_index = 0  # 0=Statistics software, 1=Report figures
        self._export_layout_index = 0  # 0=Long format, 1=Wide format
        self._export_format_index = 0  # 0=CSV, 1=Excel, 2=JSONL
        self._export_location = ""
        self._include_provenance = True

    # ------------------------------------------------------------------
    # Public methods matching StatisticsWorkspace + ResultsWorkspace
    # ------------------------------------------------------------------
    def eventFilter(self, *_args: Any) -> bool:  # noqa: N802
        return False

    def _apply_page9_step(self, index: int) -> None:
        self.page9_step_stack.setCurrentIndex(index)

    def switch_sub_page(self, index: int) -> None:
        self._apply_page9_step(index)

    def get_secondary_tabs_config(self) -> list[dict[str, Any]]:
        return [
            {"label": self.tr("Data sources")},
            {"label": self.tr("Conditions & metrics")},
            {"label": self.tr("Dataset")},
            {"label": self.tr("Export")},
        ]

    def set_project_id(
        self,
        project_id: str | None,
        project_name: str | None = None,
    ) -> None:
        new_id = str(project_id or "")
        if new_id != self._project_id:
            self._sources = []
            self._pending_recordings = []
            self._source_rows = []
            self._included_source_ids = set()
            self._seen_source_ids = set()
            self._sources_loading = False
            self._sources_error = ""
            self._condition_summary = []
        self._project_id = new_id
        self._project_name = str(project_name or "")
        if self.default_export_root_provider and not self._export_location:
            self._export_location = str(self.default_export_root_provider() or "")
        self.sourcesChanged.emit()
        self.exportChanged.emit()

    def begin_recording_sources_loading(self) -> None:
        self._sources_loading = True
        self._sources_error = ""
        self.set_busy(True)
        self.sourcesChanged.emit()

    def set_recordings_pending(self, recordings: Iterable[Any] | None = None, *_args: Any) -> None:
        self._pending_recordings = list(recordings or ())
        self._sources_loading = True
        self._sources_error = ""
        if not self._sources and self._pending_recordings:
            self._source_rows = [
                {
                    "id": str(_val(r, "recording_id") or _val(r, "id") or f"pending_{i}"),
                    "name": str(
                        _val(r, "display_label")
                        or _val(r, "display_name")
                        or _val(r, "name")
                        or _val(r, "recording_id")
                        or self.tr("Recording {value}").format(value=i + 1)
                    ),
                    "participant": str(_val(r, "participant_id") or "—"),
                    "sourceLabel": self.tr("Checking"),
                    "eventsOk": False,
                    "eventsState": "pending",
                    "eventsLabel": self.tr("Checking…"),
                    "sourceOk": False,
                    "sourceState": "pending",
                    "sourceStageLabel": self.tr("Checking…"),
                    "aoiOk": False,
                    "aoiState": "pending",
                    "aoiLabel": self.tr("Checking…"),
                    "epochOk": False,
                    "epochState": "pending",
                    "epochLabel": self.tr("Checking…"),
                    "allStagesChecked": False,
                    "ready": False,
                    "included": False,
                    "blockingStage": "pending",
                    "blockingReason": self.tr("Checking events, sync, AOI and Epoch status of this recording…"),
                }
                for i, r in enumerate(self._pending_recordings)
            ]
        self.set_busy(True)
        self.sourcesChanged.emit()

    def set_recording_sources_error(self, message: str | None = None) -> None:
        self._sources_loading = False
        self._sources_error = str(message or "")
        self.set_busy(False)
        if message:
            self.set_error(message)
        self.sourcesChanged.emit()

    def recording_sources_task_failed(self, message: str | None = None) -> None:
        self.set_recording_sources_error(message)

    def bind_statistics_controller(self, controller: Any) -> None:
        self._controller = controller
        controller.participants_loaded.connect(self.set_participants)
        controller.recording_sources_loaded.connect(self.set_sources)
        controller.metric_catalog_loaded.connect(self.set_metric_catalog)
        controller.preset_catalog_loaded.connect(self.set_preset_catalog)
        controller.recipe_loaded.connect(self.set_recipe)
        controller.validation_updated.connect(self.set_validation)
        controller.dataset_materialized.connect(self.set_dataset)
        controller.dataset_summary_loaded.connect(self.set_dataset_summary)
        controller.dataset_readiness_loaded.connect(self.set_dataset_readiness)
        controller.dataset_summaries_loaded.connect(self.set_dataset_summaries)
        controller.dataset_export_receipts_loaded.connect(self.set_dataset_export_receipts)
        controller.dataset_preview_loaded.connect(self.set_dataset_preview)

    def statistics_project_id(self) -> str:
        return self._project_id

    def statistics_project_name(self) -> str:
        return self._project_name

    def statistics_sources(self) -> tuple[Any, ...]:
        selected: list[Any] = []
        for s in self._sources:
            rec_id = str(_val(s, "recording_id") or _val(s, "id") or "").strip()
            if not rec_id or rec_id in self._included_source_ids:
                selected.append(s)
        return tuple(selected)

    def _build_source_row(self, src: Any, idx: int) -> dict[str, Any] | None:
        rec_id = str(_val(src, "recording_id") or _val(src, "id") or "").strip()
        if not rec_id:
            return None
        name = str(_val(src, "display_label") or _val(src, "name") or rec_id)
        participant = str(_val(src, "participant_id") or "—")

        raw_status = str(_val(src, "status", "") or "").upper()
        default_snap = _val(src, "default_snapshot", None)
        ready = (raw_status == "READY") or (raw_status == "" and default_snap is not None)

        event_candidates = tuple(_val(src, "event_candidates", ()) or ())
        event_artifacts = (
            bool(_val(default_snap, "event_artifacts_available", True))
            if default_snap is not None
            else False
        )
        events_ok = bool(_val(src, "events_ok", False)) or bool(event_candidates) or event_artifacts

        readiness_code = str(_val(src, "readiness_code", "") or "")
        readiness_reason = str(_val(src, "readiness_reason", "") or "")
        source_kind = str(_val(src, "active_analysis_source_kind", "original_scene") or "original_scene")
        source_ok = readiness_code not in {
            "SOURCE_UNAVAILABLE", "SOURCE_INCOMPATIBLE", "SOURCE_NO_EVENTS"
        } and (
            events_ok or default_snap is not None or ready
        )
        source_label = self.tr("Synced external") if source_kind == "synced_external" else self.tr("Vendor video")

        aoi_mapping = _val(src, "aoi_mapping", None)
        if "aoi_ok" in src if isinstance(src, Mapping) else hasattr(src, "aoi_ok"):
            aoi_ok = bool(_val(src, "aoi_ok", False))
        elif aoi_mapping is not None:
            aoi_status = str(_val(aoi_mapping, "status", "") or "").upper()
            aoi_approved = bool(_val(aoi_mapping, "approved_for_statistics", False))
            aoi_ok = bool(_val(src, "aoi_ready", True)) and (aoi_status == "VERIFIED" or aoi_approved)
        else:
            aoi_ok = False
        reviewed_id = "" if aoi_ok else str(_val(src, "aoi_reviewed_source_id", "") or "")

        epoch_v2 = _val(src, "epoch_v2", None)
        epoch_status = str(_val(epoch_v2, "status", "") or "").upper() if epoch_v2 is not None else ""
        epoch_finalized = bool(_val(epoch_v2, "finalized", False)) if epoch_v2 is not None else False
        epoch_sections = tuple(_val(epoch_v2, "sections", ()) or ()) if epoch_v2 is not None else ()
        if isinstance(src, Mapping) and "epoch_ok" in src:
            epoch_ok = bool(src["epoch_ok"])
        else:
            epoch_ok = epoch_finalized and (len(epoch_sections) > 0 or bool(_val(epoch_v2, "revision_id", "")))

        if not ready:
            if not events_ok:
                blocking_stage = "events"
            elif not source_ok:
                blocking_stage = "source"
            elif not epoch_ok:
                blocking_stage = "epoch"
            else:
                blocking_stage = "other"
            reason = readiness_reason
            if not reason:
                if blocking_stage == "events":
                    reason = self.tr("No usable event detection result. Run detection on the Events page first")
                elif blocking_stage == "source":
                    reason = self.tr("The video analysis source is unavailable or incompatible with the snapshot")
                elif epoch_status == "DRAFT":
                    reason = self.tr("Epochs are still a draft. Confirm and publish them on Epoch › Review")
                elif blocking_stage == "epoch":
                    reason = self.tr("Epoch labelling and review are not published yet")
                else:
                    reason = self.tr("The current data source does not meet the statistics requirements")
        elif reviewed_id:
            blocking_stage = "aoi"
            reviewed_source = next(
                (
                    item
                    for item in tuple(_val(src, "analysis_sources", ()) or ())
                    if str(_val(item, "source_id") or "") == reviewed_id
                ),
                None,
            )
            reason = self.tr("Base metrics ready; the reviewed AOI mapping belongs to another source: {source}. AOI metrics need a review on the current source").format(
                source=analysis_source_display_name(reviewed_source, source_id=reviewed_id)
            )
        elif not aoi_ok:
            blocking_stage = "aoi"
            reason = self.tr("Base metrics ready; AOI mapping is not reviewed and published (affects AOI metrics only)")
        else:
            blocking_stage = ""
            reason = self.tr("All prerequisite stages are confirmed; ready for statistics")

        if rec_id not in self._seen_source_ids:
            self._seen_source_ids.add(rec_id)
            if ready:
                self._included_source_ids.add(rec_id)

        all_checked = bool(ready and events_ok and source_ok and aoi_ok and epoch_ok)
        return {
            "id": rec_id,
            "index": idx,
            "name": name,
            "participant": participant,
            "sourceLabel": source_label,
            "eventsOk": events_ok,
            "eventsState": "ok" if events_ok else "missing",
            "eventsLabel": self.tr("Detected") if events_ok else self.tr("No events"),
            "sourceOk": source_ok,
            "sourceState": "ok" if source_ok else "missing",
            "sourceStageLabel": source_label if source_ok else self.tr("Source issue"),
            "aoiOk": aoi_ok,
            "aoiState": "ok" if aoi_ok else "warn",
            "aoiLabel": (
                self.tr("Reviewed")
                if aoi_ok
                else self.tr("Other source")
                if reviewed_id
                else self.tr("To review")
                if aoi_mapping is not None
                else self.tr("Not mapped")
            ),
            "epochOk": epoch_ok,
            "epochState": "ok" if epoch_ok else ("warn" if epoch_status == "DRAFT" else "missing"),
            "epochLabel": (
                (self.tr("Published ({epoch_sections})").format(epoch_sections=len(epoch_sections)) if epoch_sections else self.tr("Published"))
                if epoch_ok
                else (self.tr("Draft") if epoch_status == "DRAFT" else self.tr("No epochs"))
            ),
            "allStagesChecked": all_checked,
            "ready": ready,
            "included": bool(ready and rec_id in self._included_source_ids),
            "blockingStage": blocking_stage,
            "blockingReason": reason,
        }

    def _rebuild_source_rows(self) -> None:
        rows: list[dict[str, Any]] = []
        valid_ready: set[str] = set()
        for idx, src in enumerate(self._sources):
            row = self._build_source_row(src, idx)
            if row is None:
                continue
            if row["ready"]:
                valid_ready.add(row["id"])
            rows.append(row)
        self._included_source_ids &= valid_ready
        for row in rows:
            row["included"] = bool(row["ready"] and row["id"] in self._included_source_ids)
        self._source_rows = rows
        self._rebuild_condition_summary()

    def _rebuild_condition_summary(self) -> None:
        items: list[dict[str, Any]] = []
        seen_factors: set[str] = set()
        for src in self.statistics_sources():
            catalog = _val(src, "epoch_v2", None)
            if catalog is None:
                continue
            factors = sorted(
                tuple(_val(catalog, "factors", ()) or ()),
                key=lambda item: (int(_val(item, "order", 0) or 0), str(_val(item, "factor_id", "") or "")),
            )
            for factor in factors:
                fid = str(_val(factor, "factor_id", "") or "")
                if not fid or fid in seen_factors or not bool(_val(factor, "active", True)):
                    continue
                seen_factors.add(fid)
                f_name = str(_val(factor, "display_name", fid) or fid)
                levels = sorted(
                    [lv for lv in (_val(factor, "levels", ()) or ()) if bool(_val(lv, "active", True))],
                    key=lambda item: (int(_val(item, "order", 0) or 0), str(_val(item, "level_id", "") or "")),
                )
                level_items = []
                for lv in levels:
                    l_name = str(_val(lv, "display_name", _val(lv, "level_id", "")) or _val(lv, "level_id", ""))
                    level_items.append({"code": _factor_level_label(f_name, l_name), "label": l_name})
                codes = [item["code"] for item in level_items]
                items.append(
                    {
                        "factorName": f_name,
                        "levelsText": "  |  ".join(codes) if codes else "—",
                        "levelCount": len(level_items),
                        "levels": level_items,
                    }
                )
        self._condition_summary = items

    def set_sources(self, sources: Iterable[Any]) -> None:
        self._sources_loading = False
        self._sources_error = ""
        self.set_busy(False)
        self._sources = list(sources or ())
        self._rebuild_source_rows()
        self.sourcesChanged.emit()

    def selected_metric_ids(self) -> tuple[str, ...]:
        return tuple(m["id"] for m in self._metric_catalog if m["id"] in self._selected_metric_ids)

    def metric_aggregations(self, metric_ids: Iterable[str]) -> dict[str, str]:
        wanted = set(metric_ids)
        return {m["id"]: m["aggregation"] for m in self._metric_catalog if m["id"] in wanted}

    def active_dataset_id(self) -> str:
        return str(
            _val(self._dataset, "dataset_id", "")
            or (_val(self._dataset_summaries[0], "dataset_id", "") if self._dataset_summaries else "")
            or ""
        )

    def set_participants(self, participants: Iterable[Any]) -> None:
        self._participants = list(participants or ())
        self.sourcesChanged.emit()

    def set_metric_catalog(self, metrics: Iterable[Any]) -> None:
        rows: list[dict[str, Any]] = []
        for m in metrics or ():
            mid = str(_val(m, "metric_id") or _val(m, "id") or "")
            rows.append(
                {
                    "id": mid,
                    "name": str(_val(m, "display_name") or _val(m, "name") or mid),
                    "unit": str(_val(m, "unit") or ""),
                    "group": str(_val(m, "category") or _val(m, "group") or self.tr("Metric")),
                    "aggregation": str(_val(m, "default_aggregation") or "mean"),
                    "available": bool(_val(m, "availability", True)),
                    "unavailableReason": str(_val(m, "unavailable_reason") or ""),
                }
            )
        self._metric_catalog = rows
        available = [r["id"] for r in rows if r["available"]]
        self._selected_metric_ids &= set(available)
        if not self._selected_metric_ids:
            self._selected_metric_ids = set(available[:4])
        self.catalogChanged.emit()

    def set_preset_catalog(self, presets: Iterable[Any]) -> None:
        self._preset_catalog = [
            {
                "value": str(_val(p, "recipe_id") or _val(p, "preset_id") or _val(p, "id") or ""),
                "text": str(_val(p, "display_name") or _val(p, "name") or ""),
            }
            for p in presets or ()
        ]
        if self._preset_catalog and not self._selected_recipe_id:
            self._selected_recipe_id = self._preset_catalog[0]["value"]
        self.catalogChanged.emit()

    def set_recipe(self, recipe: Any) -> None:
        self._recipe = _val(recipe, "recipe", recipe)
        self.catalogChanged.emit()

    def set_recipe_state(self, *_args: Any) -> None:
        self.catalogChanged.emit()

    def set_validation(self, validation: Any) -> None:
        msg = str(_val(validation, "message", "") or "")
        if not msg and validation is not None:
            msg = (
                self.tr("{validation} · {validation2} errors · {validation3} warnings").format(validation=_val(validation, 'status', ''), validation2=_val(validation, 'error_count', 0), validation3=_val(validation, 'warning_count', 0))
            )
        self.set_validation_message(msg)

    def set_validation_message(self, message: str | None) -> None:
        self._validation_message = str(message or "")
        self.datasetChanged.emit()

    def set_dataset(self, dataset: Any) -> None:
        self._dataset = _val(dataset, "dataset", dataset)
        self._has_draft = False
        self.datasetChanged.emit()

    def set_dataset_summary(self, summary: Any) -> None:
        summary = _val(summary, "summary", summary)
        if summary is not None:
            self._dataset_summaries = [summary]
        self.datasetChanged.emit()

    def set_dataset_summaries(self, summaries: Iterable[Any]) -> None:
        self._dataset_summaries = list(summaries or ())
        self.datasetChanged.emit()

    def set_dataset_export_receipts(self, receipts: Iterable[Any]) -> None:
        if receipts:
            self.set_notice(self.tr("Dataset exported"))
        self.exportChanged.emit()

    def set_dataset_preview(self, preview: Any) -> None:
        preview = _val(preview, "preview", preview)
        cols = _val(preview, "columns", None)
        rows = _val(preview, "rows", None)
        if not cols and rows and isinstance(rows[0], Mapping):
            cols = list(rows[0].keys())
        if cols:
            self._dataset_preview_columns = [str(c) for c in cols]
        if rows is not None:
            self._dataset_preview_rows = [
                [str(row.get(c, "")) for c in self._dataset_preview_columns]
                if isinstance(row, Mapping)
                else [str(cell) for cell in row]
                for row in rows
            ]
        self._preview_table_model = SimpleTableModel(
            self._dataset_preview_columns, self._dataset_preview_rows, self
        )
        self._rebuild_distribution()
        self.distributionChanged.emit()
        self.datasetChanged.emit()
        self.exportChanged.emit()

    def _rebuild_distribution(self) -> None:
        empty_stats = {
            "hasData": False,
            "metricName": "",
            "modeLabel": "",
            "n": 0,
            "mean": "—",
            "sd": "—",
            "median": "—",
            "rangeText": "—",
        }
        cols = list(self._dataset_preview_columns or ())
        rows = list(self._dataset_preview_rows or ())
        if not cols or not rows:
            self._distribution_metric_options = []
            self._distribution_metric_index = 0
            self._distribution_items = []
            self._distribution_bars = []
            self._distribution_stats = empty_stats
            return

        numeric_cols: list[tuple[int, str]] = []
        for col_idx, col_name in enumerate(cols):
            if col_name.strip().upper() in _ID_COLUMN_NAMES:
                continue
            non_empty = 0
            parsed_count = 0
            for row in rows:
                if col_idx >= len(row):
                    continue
                raw = str(row[col_idx]).strip()
                if not raw:
                    continue
                non_empty += 1
                if _parse_numeric(raw) is not None:
                    parsed_count += 1
            if parsed_count > 0 and non_empty > 0 and parsed_count * 2 >= non_empty:
                numeric_cols.append((col_idx, col_name))

        if not numeric_cols:
            self._distribution_metric_options = []
            self._distribution_metric_index = 0
            self._distribution_items = []
            self._distribution_bars = []
            self._distribution_stats = empty_stats
            return

        self._distribution_metric_options = [name for _idx, name in numeric_cols]
        self._distribution_metric_index = max(0, min(len(numeric_cols) - 1, self._distribution_metric_index))
        target_idx, target_name = numeric_cols[self._distribution_metric_index]

        parsed_rows: list[tuple[list[str], float]] = []
        for row in rows:
            if target_idx >= len(row):
                continue
            val = _parse_numeric(row[target_idx])
            if val is not None:
                parsed_rows.append((row, val))

        if not parsed_rows:
            self._distribution_items = []
            self._distribution_bars = []
            self._distribution_stats = empty_stats
            return

        values = [v for _r, v in parsed_rows]
        n = len(values)
        mean = sum(values) / n
        sd = math.sqrt(sum((x - mean) ** 2 for x in values) / (n - 1)) if n > 1 else 0.0
        sorted_vals = sorted(values)
        median = (
            sorted_vals[n // 2]
            if n % 2 == 1
            else (sorted_vals[n // 2 - 1] + sorted_vals[n // 2]) / 2.0
        )
        min_v, max_v = sorted_vals[0], sorted_vals[-1]

        # Prefer grouping by a meaningful categorical column when 2..10 distinct groups exist
        col_lookup = {name.strip().upper(): idx for idx, name in enumerate(cols)}
        chosen_group: tuple[int, str] | None = None
        for key in _GROUP_COLUMN_PRIORITY:
            g_idx = col_lookup.get(key)
            if g_idx is None or g_idx == target_idx:
                continue
            seen_labels: list[str] = []
            for row, _val in parsed_rows:
                lbl = str(row[g_idx]).strip() if g_idx < len(row) else ""
                if lbl and lbl not in seen_labels:
                    seen_labels.append(lbl)
            if 2 <= len(seen_labels) <= 10:
                chosen_group = (g_idx, cols[g_idx])
                break

        items: list[dict[str, Any]] = []
        if chosen_group is not None:
            g_idx, g_name = chosen_group
            buckets: dict[str, list[float]] = {}
            for row, val in parsed_rows:
                lbl = (str(row[g_idx]).strip() if g_idx < len(row) else "") or "—"
                buckets.setdefault(lbl, []).append(val)
            means = [(lbl, sum(vs) / len(vs), len(vs)) for lbl, vs in buckets.items()]
            max_bar = max((abs(m) for _l, m, _c in means), default=1.0) or 1.0
            for lbl, g_mean, g_count in means:
                ratio = max(0.08, min(1.0, abs(g_mean) / max_bar)) if g_mean != 0 else 0.04
                items.append(
                    {
                        "label": lbl,
                        "value": float(g_mean),
                        "formattedValue": _format_stat_value(g_mean),
                        "count": int(g_count),
                        "ratio": float(ratio),
                    }
                )
            mode_label = self.tr("Mean by {g_name}").format(g_name=g_name)
        else:
            mode_label = self.tr("Value histogram")
            if max_v <= min_v:
                items.append(
                    {
                        "label": _format_stat_value(min_v),
                        "value": float(n),
                        "formattedValue": str(n),
                        "count": int(n),
                        "ratio": 1.0,
                    }
                )
            else:
                bin_count = min(6, max(3, n))
                step = (max_v - min_v) / bin_count
                counts = [0] * bin_count
                for val in values:
                    b = int((val - min_v) / step)
                    if b >= bin_count:
                        b = bin_count - 1
                    counts[b] += 1
                max_c = max(counts) or 1
                for b_idx, cnt in enumerate(counts):
                    lo = min_v + b_idx * step
                    hi = min_v + (b_idx + 1) * step
                    items.append(
                        {
                            "label": f"{_format_stat_value(lo)}–{_format_stat_value(hi)}",
                            "value": float(cnt),
                            "formattedValue": str(cnt),
                            "count": int(cnt),
                            "ratio": max(0.06, float(cnt) / max_c) if cnt > 0 else 0.02,
                        }
                    )

        self._distribution_items = items
        self._distribution_bars = [float(it["value"]) for it in items]
        self._distribution_stats = {
            "hasData": True,
            "metricName": target_name,
            "modeLabel": mode_label,
            "n": n,
            "mean": _format_stat_value(mean),
            "sd": _format_stat_value(sd),
            "median": _format_stat_value(median),
            "rangeText": f"{_format_stat_value(min_v)} – {_format_stat_value(max_v)}",
        }

    def set_result_bundle(self, *_args: Any) -> None:
        self.datasetChanged.emit()

    def set_group_membership(self, *_args: Any) -> None:
        self.sourcesChanged.emit()

    def set_dataset_readiness(self, *_args: Any) -> None:
        self.datasetChanged.emit()

    def page9_analysis_spec(self) -> dict[str, Any]:
        return {
            "project_id": self._project_id,
            "recipe_id": self._selected_recipe_id,
            "metric_ids": sorted(self._selected_metric_ids),
        }

    def page9_dataset_spec(self) -> dict[str, Any]:
        return {
            "project_id": self._project_id,
            "recipe_id": self._selected_recipe_id,
            "metric_ids": sorted(self._selected_metric_ids),
            "format": ("csv", "xlsx", "jsonl")[self._export_format_index],
            "layout": ("long", "wide")[self._export_layout_index],
            "export_dir": self._export_location,
            "include_provenance": self._include_provenance,
        }

    def has_draft(self) -> bool:
        return self._has_draft

    # ------------------------------------------------------------------
    # Workflow guard hints: a locked action stays clickable and its click frames
    # the item the user has to fix first (see PageViewModel._show_guard).
    # ------------------------------------------------------------------
    def _show_step_guard(self, key: str) -> None:
        """Show a guard on the step that holds its item, moving there first."""
        step = _GUARD_STEPS.get(key)
        if step is not None:
            self._apply_page9_step(step)
        self._show_guard(key)

    def _select_ready_block_reason(self) -> str:
        """Why "Select all ready" has nothing to tick ("" while the check is still running)."""
        if self._sources_loading:
            return ""
        if self._sources_error:
            return GUARD_SOURCES_ERROR
        if not self._source_rows:
            return GUARD_SOURCES_NONE
        if not any(row.get("ready") for row in self._source_rows):
            return GUARD_SOURCES_NOT_READY
        return ""

    def _dataset_block_reason(self) -> str:
        """Why a dataset build cannot start: no READY source, no included source, no metric."""
        if self._sources_loading:
            return ""
        if reason := self._select_ready_block_reason():
            return reason
        if not any(_val(s, "default_snapshot", None) is not None for s in self.statistics_sources()):
            return GUARD_SOURCES_NOT_INCLUDED
        if not self.selected_metric_ids():
            return GUARD_METRICS_NONE
        return ""

    def _preview_block_reason(self) -> str:
        # A materialized dataset is previewed as it is; only a build needs the checks above.
        if self.active_dataset_id() and not self._has_draft:
            return ""
        return self._dataset_block_reason()

    def _export_block_reason(self) -> str:
        return "" if self.active_dataset_id() else GUARD_EXPORT_NO_DATASET

    def _blocking_jump(self) -> tuple[str, str]:
        """Go-to target for "not ready" recordings: the page where most of them are stuck."""
        counts: dict[str, int] = {}
        for row in self._source_rows:
            if not row.get("ready"):
                stage = str(row.get("blockingStage") or "")
                counts[stage] = counts.get(stage, 0) + 1
        if not counts:
            return "", ""
        stage = max(counts, key=counts.__getitem__)
        if stage == "epoch":
            return self.tr("Go to Epoch"), "epoch-labels"
        if stage == "events":
            return self.tr("Go to Events"), "events"
        if stage == "source":
            return self.tr("Go to Sync"), "sync"
        return "", ""

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == GUARD_SOURCES_NONE:
            return (
                self.tr("Import recordings first"),
                self.tr(
                    "This project has no recordings yet. Import the raw recordings, "
                    "then check their stages here."
                ),
            )
        if key == GUARD_SOURCES_ERROR:
            return (
                self.tr("Recording check failed"),
                self.tr(
                    "The recording stages could not be read, so this list may be out of date. "
                    "Click Retry in the message above, then choose the recordings."
                ),
            )
        if key == GUARD_SOURCES_NOT_READY:
            return (
                self.tr("Finish the recording stages first"),
                self.tr(
                    "Only recordings that are READY (all pipeline stages done) and checked can be "
                    "included. The Eligibility & Blocking Stage column shows what each recording still needs."
                ),
            )
        if key == GUARD_SOURCES_NOT_INCLUDED:
            return (
                self.tr("Include a recording first"),
                self.tr(
                    "Tick at least one READY recording in the Include column, or click Select all ready. "
                    "The dataset needs an included recording."
                ),
            )
        if key == GUARD_METRICS_NONE:
            return (
                self.tr("Select at least one metric"),
                self.tr(
                    "The dataset is built from the metrics ticked in the Metric library. Tick at least "
                    "one metric, or click Select all, then try again."
                ),
            )
        if key == GUARD_EXPORT_NO_DATASET:
            return (
                self.tr("Generate the dataset first"),
                self.tr(
                    "Export writes the materialized dataset. Go back to the Dataset step, "
                    "click Materialize dataset, then export."
                ),
            )
        return super()._guard_text(key)

    def _guard_action(self, key: str) -> tuple[str, str]:
        if key == GUARD_SOURCES_NONE:
            return self.tr("Go to Import"), "import"
        if key == GUARD_SOURCES_NOT_READY:
            return self._blocking_jump()
        if key == GUARD_EXPORT_NO_DATASET:
            return self.tr("Back to Dataset"), "#dataset"
        return super()._guard_action(key)

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------
    @Property(int, notify=stepChanged)
    def activeStep(self) -> int:
        return self.page9_step_stack.currentIndex()

    @Property("QVariantList", notify=sourcesChanged)
    def recordingSources(self) -> list[dict[str, Any]]:
        return self._source_rows

    @Property(int, notify=sourcesChanged)
    def totalSourceCount(self) -> int:
        return len(self._source_rows)

    @Property(int, notify=sourcesChanged)
    def readySourceCount(self) -> int:
        return sum(1 for r in self._source_rows if r.get("ready"))

    @Property(int, notify=sourcesChanged)
    def blockedSourceCount(self) -> int:
        return sum(1 for r in self._source_rows if not r.get("ready"))

    @Property(int, notify=sourcesChanged)
    def includedSourceCount(self) -> int:
        return sum(1 for r in self._source_rows if r.get("included"))

    @Property(bool, notify=sourcesChanged)
    def sourcesLoading(self) -> bool:
        return self._sources_loading

    @Property(str, notify=sourcesChanged)
    def sourcesError(self) -> str:
        return self._sources_error

    @Property("QVariantList", notify=sourcesChanged)
    def conditionSummary(self) -> list[dict[str, Any]]:
        return self._condition_summary

    @Property("QVariantList", notify=sourcesChanged)
    def includedRecordingChips(self) -> list[dict[str, str]]:
        return [
            {
                "id": str(r.get("id", "")),
                "name": str(r.get("name", "")),
                "participant": str(r.get("participant", "—")),
            }
            for r in self._source_rows
            if r.get("included")
        ]

    @Property("QVariantList", notify=catalogChanged)
    def recipeOptions(self) -> list[dict[str, str]]:
        return self._preset_catalog

    @Property("QVariantList", notify=catalogChanged)
    def metricCategories(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        order: list[str] = []
        for m in self._metric_catalog:
            group = str(m.get("group") or self.tr("Metric"))
            if group not in counts:
                counts[group] = 0
                order.append(group)
            counts[group] += 1
        categories: list[dict[str, Any]] = [{"name": "All", "count": len(self._metric_catalog)}]
        for group in order:
            categories.append({"name": group, "count": counts[group]})
        return categories

    @Property("QVariantList", notify=catalogChanged)
    def metricCatalog(self) -> list[dict[str, Any]]:
        return [
            {
                "id": m["id"],
                "name": m["name"],
                "unit": m["unit"],
                "group": m["group"],
                "available": m["available"],
                "unavailableReason": m.get("unavailableReason", ""),
                "checked": m["id"] in self._selected_metric_ids,
            }
            for m in self._metric_catalog
        ]

    @Property(int, notify=catalogChanged)
    def selectedMetricCount(self) -> int:
        return len(self._selected_metric_ids)

    @Property("QVariantList", notify=datasetChanged)
    def previewColumns(self) -> list[str]:
        return self._dataset_preview_columns

    @Property("QVariantList", notify=datasetChanged)
    def previewRows(self) -> list[list[str]]:
        return self._dataset_preview_rows

    @Property(QObject, notify=datasetChanged)
    def previewTableModel(self) -> SimpleTableModel:
        return self._preview_table_model

    @Property(str, notify=datasetChanged)
    def validationMessage(self) -> str:
        return self._validation_message

    @Property("QVariantList", notify=distributionChanged)
    def distributionBars(self) -> list[float]:
        return self._distribution_bars

    @Property("QVariantList", notify=distributionChanged)
    def distributionMetricOptions(self) -> list[str]:
        return self._distribution_metric_options

    @Property(int, notify=distributionChanged)
    def distributionMetricIndex(self) -> int:
        return self._distribution_metric_index

    @Property("QVariantList", notify=distributionChanged)
    def distributionItems(self) -> list[dict[str, Any]]:
        return self._distribution_items

    @Property("QVariantMap", notify=distributionChanged)
    def distributionStats(self) -> dict[str, Any]:
        return self._distribution_stats

    @Property(int, notify=exportChanged)
    def exportTargetIndex(self) -> int:
        return self._export_target_index

    @Property(int, notify=exportChanged)
    def exportLayoutIndex(self) -> int:
        return self._export_layout_index

    @Property(int, notify=exportChanged)
    def exportFormatIndex(self) -> int:
        return self._export_format_index

    @Property(str, notify=exportChanged)
    def exportLocation(self) -> str:
        return self._export_location

    @Property(bool, notify=exportChanged)
    def includeProvenance(self) -> bool:
        return self._include_provenance

    # Lock state of the action buttons (Button.blocked): the click explains the fix.
    @Property(bool, notify=blocksChanged)
    def selectReadyBlocked(self) -> bool:
        return bool(self._select_ready_block_reason())

    @Property(bool, notify=blocksChanged)
    def previewBlocked(self) -> bool:
        return bool(self._preview_block_reason())

    @Property(bool, notify=blocksChanged)
    def materializeBlocked(self) -> bool:
        return bool(self._dataset_block_reason())

    @Property(bool, notify=blocksChanged)
    def exportBlocked(self) -> bool:
        return bool(self._export_block_reason())

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def setStep(self, idx: int) -> None:
        self._apply_page9_step(idx)

    @Slot(str)
    def toggleSourceIncluded(self, recording_id: str) -> None:
        rid = str(recording_id or "").strip()
        target = next((r for r in self._source_rows if r["id"] == rid), None)
        if target is None:
            return
        if not target.get("ready"):
            # The row's checkbox is disabled; the click says why (not while the check runs).
            if not self._sources_loading:
                self._show_step_guard(GUARD_SOURCES_NOT_READY)
            return
        if rid in self._included_source_ids:
            self._included_source_ids.discard(rid)
        else:
            self._included_source_ids.add(rid)
        self._rebuild_source_rows()
        self.sourcesChanged.emit()

    @Slot()
    def selectAllReadySources(self) -> None:
        if reason := self._select_ready_block_reason():
            self._show_step_guard(reason)
            return
        self._included_source_ids = {r["id"] for r in self._source_rows if r.get("ready")}
        self._rebuild_source_rows()
        self.sourcesChanged.emit()

    @Slot()
    def clearSelectedSources(self) -> None:
        self._included_source_ids.clear()
        self._rebuild_source_rows()
        self.sourcesChanged.emit()

    @Slot()
    def retrySources(self) -> None:
        self.recording_sources_retry_requested.emit()

    @Slot()
    def goToEpoch(self) -> None:
        self.epoch_navigation_requested.emit()

    @Slot(str)
    def selectRecipePreset(self, recipe_id: str) -> None:
        self._selected_recipe_id = str(recipe_id or "")
        self.catalogChanged.emit()

    @Slot(str)
    def toggleMetric(self, metric_id: str) -> None:
        if metric_id in self._selected_metric_ids:
            self._selected_metric_ids.discard(metric_id)
        else:
            self._selected_metric_ids.add(metric_id)
        self._has_draft = True
        self.catalogChanged.emit()

    @Slot()
    def selectAllAvailableMetrics(self) -> None:
        self._selected_metric_ids = {
            m["id"] for m in self._metric_catalog if m.get("available", True)
        }
        self._has_draft = True
        self.catalogChanged.emit()

    @Slot()
    def clearSelectedMetrics(self) -> None:
        self._selected_metric_ids.clear()
        self._has_draft = True
        self.catalogChanged.emit()

    @Slot(result=bool)
    def generatePreview(self) -> bool:
        if reason := self._preview_block_reason():
            self._show_step_guard(reason)
            return False
        self.dataset_preview_requested.emit(self.page9_dataset_spec())
        return True

    @Slot()
    def createDataset(self) -> None:
        if reason := self._dataset_block_reason():
            self._show_step_guard(reason)
            return
        self.dataset_create_requested.emit(self.page9_dataset_spec())

    @Slot()
    def exportDataset(self) -> None:
        if reason := self._export_block_reason():
            self._show_step_guard(reason)
            return
        self.dataset_export_requested.emit(self.page9_dataset_spec())

    @Slot(int)
    def setExportTargetIndex(self, idx: int) -> None:
        if self._export_target_index == int(idx):
            return
        self._export_target_index = int(idx)
        self.exportChanged.emit()

    @Slot(int)
    def setExportLayoutIndex(self, idx: int) -> None:
        if self._export_layout_index == int(idx):
            return
        self._export_layout_index = int(idx)
        self.exportChanged.emit()

    @Slot(int)
    def setExportFormatIndex(self, idx: int) -> None:
        if self._export_format_index == int(idx):
            return
        self._export_format_index = int(idx)
        self.exportChanged.emit()

    @Slot(str)
    def setExportLocation(self, path: str) -> None:
        if self._export_location == str(path or ""):
            return
        self._export_location = str(path or "")
        self.exportChanged.emit()

    @Slot(bool)
    def setIncludeProvenance(self, enabled: bool) -> None:
        self._include_provenance = bool(enabled)
        self.exportChanged.emit()

    @Slot(int)
    def setDistributionMetricIndex(self, idx: int) -> None:
        if not self._distribution_metric_options:
            self._distribution_metric_index = 0
        else:
            self._distribution_metric_index = max(0, min(len(self._distribution_metric_options) - 1, int(idx)))
        self._rebuild_distribution()
        self.distributionChanged.emit()
        self.exportChanged.emit()
