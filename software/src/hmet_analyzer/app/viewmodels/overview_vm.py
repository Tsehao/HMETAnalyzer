"""View-model for the QML Project Overview page (Q5.10, merged with Summary D7)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from hmet_analyzer.app.qml.table_model import SimpleTableModel
from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.app.viewmodels._device_names import device_name
from hmet_analyzer.app.viewmodels._data_manager import data_manager_requests
from hmet_analyzer.app.viewmodels._local_time import local_time_text
from hmet_analyzer.app.viewmodels._guide_context import guide_context
from hmet_analyzer.app.viewmodels.recording_list_model import (
    recording_display_name,
    sort_recordings,
)
from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


_QUALITY_FIELDS = ("gaze_valid_percent", "gaze_valid_pct", "quality_pct")
_QUALITY_GOOD_PERCENT = 90.0
_QUALITY_FAIR_PERCENT = 75.0
# Shell page key of this page and the key of its Data management panel tour (viewmodels/guide).
_OVERVIEW_PAGE_KEY = "overview"
_DATA_MANAGER_TOUR_KEY = "overview.data_manager"
_DEVICE_NAMES = {
    "sol_glasses": "Sol Glasses",
    "ais_class4": "AIS Glasses (AIS Class 4)",
}
_MAPPING_LABELS = {"mapped": QT_TRANSLATE_NOOP("OverviewViewModel", "Mapped"), "published": QT_TRANSLATE_NOOP("OverviewViewModel", "Published")}
_EPOCH_LABELS = {"draft": QT_TRANSLATE_NOOP("OverviewViewModel", "Draft"), "needs_review": QT_TRANSLATE_NOOP("OverviewViewModel", "Review"), "finalized": QT_TRANSLATE_NOOP("OverviewViewModel", "Finalized")}
_ACTIVITY_LABELS = {"import": QT_TRANSLATE_NOOP("OverviewViewModel", "Imported"), "events": QT_TRANSLATE_NOOP("OverviewViewModel", "Events detected"), "aoi": QT_TRANSLATE_NOOP("OverviewViewModel", "AOI mapping published")}
_EPOCH_ACTIVITY = {"draft": QT_TRANSLATE_NOOP("OverviewViewModel", "Epochs saved"), "needs_review": QT_TRANSLATE_NOOP("OverviewViewModel", "Epochs need review"), "finalized": QT_TRANSLATE_NOOP("OverviewViewModel", "Epochs finalized")}


# Pipeline table headers: source strings, translated when the table reads them.
_PIPELINE_HEADERS = [
    QT_TRANSLATE_NOOP("OverviewViewModel", "RECORDING"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "DURATION"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "EVENTS"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "AOI"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "EPOCH"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "GPS DATA"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "IMU DATA"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "EXTERNAL EVENTS"),
    QT_TRANSLATE_NOOP("OverviewViewModel", "EXTERNAL VIDEO"),
]
# The stream columns come after the five pipeline columns; QML draws them itself.
STREAM_COLUMN_OFFSET = 5
# Stage words a lightweight row may carry as plain text; others are shown as stored.
_STAGE_WORDS = {
    "completed": QT_TRANSLATE_NOOP("OverviewViewModel", "Completed"),
    "done": QT_TRANSLATE_NOOP("OverviewViewModel", "Done"),
    "ready": QT_TRANSLATE_NOOP("OverviewViewModel", "Ready"),
    "pending": QT_TRANSLATE_NOOP("OverviewViewModel", "Pending"),
    "attention": QT_TRANSLATE_NOOP("OverviewViewModel", "Needs attention"),
    "published": QT_TRANSLATE_NOOP("OverviewViewModel", "Published"),
    "mapped": QT_TRANSLATE_NOOP("OverviewViewModel", "Mapped"),
    "draft": QT_TRANSLATE_NOOP("OverviewViewModel", "Draft"),
    "finalized": QT_TRANSLATE_NOOP("OverviewViewModel", "Finalized"),
    "failed": QT_TRANSLATE_NOOP("OverviewViewModel", "Failed"),
}


def _stage_word(text: str) -> str:
    """Translate a plain stage word; 'none' and unknown words keep a neutral form."""
    key = str(text or "").strip().casefold()
    if key in ("", "none"):
        return "—"
    return QCoreApplication.translate("OverviewViewModel", _STAGE_WORDS[key]) if key in _STAGE_WORDS else str(text)


_ARTIFACT_KIND_LABELS = {
    "sync_alignment": QT_TRANSLATE_NOOP("OverviewViewModel", "Time alignment"),
    "sync_leftover": QT_TRANSLATE_NOOP("OverviewViewModel", "Sync leftovers"),
    "event_run": QT_TRANSLATE_NOOP("OverviewViewModel", "Event detection run"),
    "vendor_event": QT_TRANSLATE_NOOP("OverviewViewModel", "Vendor native events"),
    "aoi_tracking_run": QT_TRANSLATE_NOOP("OverviewViewModel", "AOI tracking run"),
    "aoi_composite_run": QT_TRANSLATE_NOOP("OverviewViewModel", "AOI V3 mapping"),
    "mapping_version": QT_TRANSLATE_NOOP("OverviewViewModel", "AOI mapping version"),
    "epoch_revision": QT_TRANSLATE_NOOP("OverviewViewModel", "Epoch revision"),
    "epoch_v2_revision": QT_TRANSLATE_NOOP("OverviewViewModel", "Epoch segmentation"),
    "statistics_dataset": QT_TRANSLATE_NOOP("OverviewViewModel", "Statistics dataset"),
    "aoi_library_reference": QT_TRANSLATE_NOOP("OverviewViewModel", "AOI library reference"),
    "protected_reference": QT_TRANSLATE_NOOP("OverviewViewModel", "Protected reference"),
}
_SOURCE_KIND_LABELS = {
    "original_scene": QT_TRANSLATE_NOOP("OverviewViewModel", "Original scene video"),
    "synced_external": QT_TRANSLATE_NOOP("OverviewViewModel", "Synced external video"),
}
_SOURCE_STATUS_LABELS = {
    "ready": QT_TRANSLATE_NOOP("OverviewViewModel", "Ready"),
    "completed": QT_TRANSLATE_NOOP("OverviewViewModel", "Completed"),
    "incomplete": QT_TRANSLATE_NOOP("OverviewViewModel", "Incomplete"),
    "unavailable": QT_TRANSLATE_NOOP("OverviewViewModel", "Unavailable"),
    "missing": QT_TRANSLATE_NOOP("OverviewViewModel", "Missing"),
    "corrupted": QT_TRANSLATE_NOOP("OverviewViewModel", "Corrupted"),
    "unreadable": QT_TRANSLATE_NOOP("OverviewViewModel", "Unreadable"),
    "failed": QT_TRANSLATE_NOOP("OverviewViewModel", "Failed"),
}


def _size_text(size_bytes: Any) -> str:
    """Byte count as B / KB / MB / GB (unit names are not translated)."""
    value = float(max(int(size_bytes or 0), 0))
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _reason_text(*reasons: Any) -> str:
    """Join the non-empty reasons; Core sends them already worded for the user."""
    return "; ".join(text for text in (str(reason or "").strip() for reason in reasons) if text)


def _format_duration(seconds: float) -> str:
    total = int(round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


class _OverviewText(QObject):
    """Plural text for module-level helpers (lupdate needs self.tr with a count)."""

    def runs(self, count: int) -> str:
        return self.tr("%n run(s)", "", count)


_TEXT = _OverviewText()


def _tr(text: str) -> str:
    """Translate a QT_TRANSLATE_NOOP-marked label of this module."""
    return QCoreApplication.translate("OverviewViewModel", text)


def _kind_label(kind: str) -> str:
    """Translated label of an artifact kind; an unknown kind shows its raw name."""
    return _tr(_ARTIFACT_KIND_LABELS[kind]) if kind in _ARTIFACT_KIND_LABELS else kind


def _activity_row(item: Any) -> dict[str, str]:
    kind = str(_val(item, "kind") or "")
    state = str(_val(item, "status") or "").casefold()
    label = _tr(_EPOCH_ACTIVITY.get(state, "Epochs saved") if kind == "epoch" else _ACTIVITY_LABELS.get(kind, kind))
    name = str(_val(item, "participant_id") or _val(item, "recording_id") or "")
    return {
        "title": f"{label} · {name}" if name else label,
        "detail": local_time_text(_val(item, "at_utc")),
        "status": "attention" if kind == "epoch" and state != "finalized" else "done",
    }


def _pipeline_cells(item: Any, known: dict[str, Any] | None) -> dict[str, Any]:
    """Build one row's status cells from the Summary read model when present."""
    if _val(item, "event_run_count") is not None:
        native = bool(_val(item, "native_events_available", False))
        runs = int(_val(item, "event_run_count") or 0)
        run_text = _TEXT.runs(runs)
        events = (
            QCoreApplication.translate("OverviewViewModel", "Native + {run_text}").format(run_text=run_text) if native and runs else QCoreApplication.translate("OverviewViewModel", "Native") if native else run_text if runs else "—"
        )
        mapping = str(_val(item, "mapping_status") or "none")
        epoch = str(_val(item, "epoch_status") or "none")
        duration = _val(item, "duration_s")
        return {
            "duration": _format_duration(float(duration)) if duration is not None else "—",
            "events": events,
            "aoi": _tr(_MAPPING_LABELS.get(mapping, "—")),
            "epoch": _tr(_EPOCH_LABELS.get(epoch, "—")),
            "events_ready": native or runs > 0,
            "aoi_ready": mapping in _MAPPING_LABELS,
            "epoch_ready": epoch == "finalized",
        }
    if known is not None:
        # The lightweight catalog has no pipeline fields.
        return known
    events = str(_val(item, "event_status") or "—")
    aoi = str(_val(item, "mapping_status") or "—")
    epoch = str(_val(item, "epoch_status") or "—")
    return {
        "duration": str(_val(item, "duration_text") or _val(item, "duration_s") or "—"),
        "events": events,
        "aoi": aoi,
        "epoch": epoch,
        "events_ready": any(word in events.lower() for word in ("done", "ready", "completed")),
        "aoi_ready": any(word in aoi.lower() for word in ("done", "completed")),
        "epoch_ready": any(word in epoch.lower() for word in ("done", "final")),
    } | {
        # Display text last, so the readiness checks above still see the stored words.
        "events": _stage_word(events),
        "aoi": _stage_word(aoi),
        "epoch": _stage_word(epoch),
    }


# Optional data streams, in the order the overview shows them.
STREAM_ROLES = ("gps", "imu", "markers", "external_video")


def _stream_cells(item: Any, known: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """One cell per optional stream from the Summary read model, else the last known cells."""
    pairs = _val(item, "streams")
    if not pairs:
        return known
    statuses = dict(pairs)
    files = dict(_val(item, "stream_files") or ())
    stale = set(_val(item, "stale_streams") or ())
    return [
        {
            "role": role,
            "status": str(statuses.get(role) or "missing"),
            "fileName": str(files.get(role) or ""),
            "stale": role in stale,
            # Gaze and scene video are not streams; every stream can be unbound.
            "canUnbind": statuses.get(role) in ("native", "bound", "broken"),
        }
        for role in STREAM_ROLES
    ]


def _quality_percent(item: Any, fallback: float | None) -> float | None:
    """Return a real 0-100 validity value, or ``fallback`` when the row has none."""
    for field in _QUALITY_FIELDS:
        value = _val(item, field)
        if value is not None:
            try:
                return max(0.0, min(100.0, float(value)))
            except (TypeError, ValueError):
                return fallback
    return fallback


def _quality_tone(percent: float | None) -> str:
    if percent is None:
        return "neutral"
    if percent >= _QUALITY_GOOD_PERCENT:
        return "success"
    return "warning" if percent >= _QUALITY_FAIR_PERCENT else "danger"


class OverviewViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``AnalysisSummaryPage``'s contract."""

    # --- Original AnalysisSummaryPage signals (12) ---
    page_requested = Signal(int)
    recording_selected = Signal(str)
    edit_requested = Signal(str)
    import_directory_requested = Signal(str)
    import_candidate_requested = Signal(object)
    cancel_import_requested = Signal(str)
    delete_sources_requested = Signal(str, object, bool)
    delete_recording_requested = Signal(str, str)
    recording_delete_menu_requested = Signal(str)
    source_artifact_inventory_requested = Signal(str, str)
    delete_artifacts_requested = Signal(str, str, object, str)
    empty_project_trash_requested = Signal(str)

    # --- QML notify signals ---
    projectChanged = Signal()
    recordingsChanged = Signal()
    activityChanged = Signal()
    managerChanged = Signal()
    lineageGraphChanged = Signal()
    streamBindingChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._project_name = self.tr("Project")
        self._project_subtitle = self.tr("Project data overview")
        self._device_name = "—"
        self._source_path = "—"
        self._analysis_path = "—"
        self._description = ""
        self._recording_count = 0
        self._events_ready_count = 0
        self._aoi_mapped_count = 0
        self._epochs_labelled_count = 0
        self._quality_bars: list[float] = []
        self._quality_rows: list[dict[str, Any]] = []
        self._quality_average = -1.0
        self._quality_by_recording: dict[str, float | None] = {}
        self._pipeline_by_recording: dict[str, dict[str, Any]] = {}
        self._streams_by_recording: dict[str, list[dict[str, Any]]] = {}
        self._stream_rows: list[dict[str, Any]] = []
        self._project_id = ""
        self._stream_binding: QObject | None = None
        self._recent_activity: list[dict[str, str]] = []
        self._pipeline_model = SimpleTableModel(
            _PIPELINE_HEADERS, [], self, translation_context="OverviewViewModel"
        )
        # Data-management panel state (see the "Data-management panel" section).
        self._manager_open = False
        self._manager_recording_id = ""
        self._manager_recordings: list[dict[str, str]] = []
        self._manager_preview: Any = None
        self._manager_inventory: Any = None
        self._manager_inventories_by_source: dict[str, Any] = {}
        self._manager_pending_inventories: dict[str, Any] = {}
        self._manager_lineage_fetching_source = ""
        self._manager_lineage_nodes: list[dict[str, Any]] = []
        self._manager_lineage_edges: list[dict[str, str]] = []
        self._manager_show_drafts = False
        self._manager_source_id = ""
        self._manager_source_rows: list[dict[str, Any]] = []
        self._manager_artifact_rows: list[dict[str, Any]] = []
        self._manager_reclaimable_text = ""
        self._manager_blocked_text = ""
        self._manager_busy = False
        self._manager_loading = False
        self._manager_silent_refresh = False
        # A silent refresh ends only once its own preview has arrived: the controller
        # re-reads a source right after a delete, before the summary reload lands.
        self._manager_silent_preview_seen = False
        self._manager_error = ""
        # Result kinds shown ("" filter = all) and the source hint, from a stage page's request.
        self._manager_kind_filter: tuple[str, ...] = ()
        # Sources already looked at while searching for the requested kinds (a stage
        # page's "Manage versions…"); None = no search (user picks the source).
        self._manager_probed: set[str] | None = None
        self._manager_source_hint = ""
        # A request waits here until the Overview page is visible (see set_page_visible).
        self._pending_request: tuple[str, str, tuple[str, ...]] | None = None
        data_manager_requests().requested.connect(self._on_data_manager_requested)

    # ------------------------------------------------------------------
    # Public methods matching AnalysisSummaryPage (16)
    # ------------------------------------------------------------------
    def set_project(self, project: Any) -> None:
        if project is None:
            return
        project_id = str(_val(project, "project_id") or "")
        same_project = bool(project_id) and project_id == self._project_id
        self._project_id = project_id
        self._project_name = str(_val(project, "name") or self.tr("Project"))
        device = _val(project, "adapter_id") or _val(project, "device")
        source = _val(project, "source_parent")
        if device:
            self._device_name = device_name(str(device).casefold(), _DEVICE_NAMES, str(device))
        elif not same_project:
            self._device_name = "—"
        if source:
            self._source_path = str(source)
        elif not same_project:
            self._source_path = "—"
        self._analysis_path = str(
            _val(project, "analysis_root") or _val(project, "project_path") or "—"
        )
        self._description = str(_val(project, "description") or "")
        self._project_subtitle = self.tr("Project data overview · {device_name}").format(device_name=self._device_name)
        self.projectChanged.emit()

    def set_source_root(self, source_root: str | None) -> None:
        """Show the raw-data folder reported by the Summary read model."""
        self._source_path = str(source_root or "—")
        self.projectChanged.emit()

    def set_context(self, context: Any = None, *_args: Any) -> None:
        if context is not None:
            name = getattr(context, "name", None)
            if name:
                self._project_name = str(name)
                self.projectChanged.emit()

    def set_recordings(self, recordings: Iterable[Any], *_args: Any) -> None:
        self.set_summary_recordings(recordings)

    def set_summary_recordings(self, recordings: Iterable[Any]) -> None:
        recs = sort_recordings(recordings)
        self._recording_count = len(recs)
        rows: list[list[str]] = []
        bars: list[float] = []
        quality_rows: list[dict[str, Any]] = []
        known_quality = self._quality_by_recording
        quality: dict[str, float | None] = {}
        ev_ready = 0
        aoi_ready = 0
        ep_ready = 0
        pipeline: dict[str, dict[str, Any]] = {}
        stream_rows: list[dict[str, Any]] = []
        streams_by_recording: dict[str, list[dict[str, Any]]] = {}
        manager_recordings: list[dict[str, str]] = []
        devices: set[str] = set()
        for r in recs:
            name = recording_display_name(r)
            recording_id = str(_val(r, "recording_id") or name)
            cells = _pipeline_cells(r, self._pipeline_by_recording.get(recording_id))
            pipeline[recording_id] = cells
            stream_cells = _stream_cells(r, self._streams_by_recording.get(recording_id))
            if stream_cells is not None:
                streams_by_recording[recording_id] = stream_cells
            stream_rows.append({"recordingId": recording_id, "name": name, "streams": stream_cells or []})
            manager_recordings.append({"recordingId": recording_id, "label": name})
            ev_ready += int(cells["events_ready"])
            aoi_ready += int(cells["aoi_ready"])
            ep_ready += int(cells["epoch_ready"])
            rows.append(
                [name, cells["duration"], cells["events"], cells["aoi"], cells["epoch"]]
                + [cell["fileName"] or "—" for cell in (stream_cells or [])]
                + ["—"] * (len(STREAM_ROLES) - len(stream_cells or []))
            )
            adapter_id = str(_val(r, "adapter_id") or "").strip()
            if adapter_id:
                devices.add(adapter_id)
            # The lightweight catalog has no validity field; keep the value the
            # Summary read model last reported instead of inventing one.
            percent = _quality_percent(r, known_quality.get(recording_id))
            quality[recording_id] = percent
            quality_rows.append(
                {
                    "name": name,
                    "percent": -1.0 if percent is None else percent,
                    "text": "—" if percent is None else f"{percent:.1f}%",
                    "tone": _quality_tone(percent),
                }
            )
            if percent is not None:
                bars.append(percent)
        self._events_ready_count = ev_ready
        self._aoi_mapped_count = aoi_ready
        self._epochs_labelled_count = ep_ready
        self._quality_by_recording = quality
        self._pipeline_by_recording = pipeline
        self._streams_by_recording = streams_by_recording
        self._stream_rows = stream_rows
        if self._stream_binding is not None:
            self._stream_binding.set_context(
                self._project_id, [(row["recordingId"], row["name"]) for row in stream_rows]
            )
        if devices:
            names = sorted(device_name(item.casefold(), _DEVICE_NAMES, item) for item in devices)
            shown = names[0] if len(names) == 1 else " / ".join(names)
            if shown != self._device_name:
                self._device_name = shown
                self._project_subtitle = self.tr("Project data overview · {device_name}").format(device_name=shown)
                self.projectChanged.emit()
        self._quality_bars = bars
        self._quality_rows = quality_rows
        self._quality_average = sum(bars) / len(bars) if bars else -1.0
        # Keep one model object: replacing it while the page is hidden left
        # TableView with its old empty layout until the user navigated away.
        self._pipeline_model.setRows(rows)
        self._manager_recordings = manager_recordings
        self.recordingsChanged.emit()
        self._follow_summary_reload()

    def set_recent_activity(self, items: Iterable[Any]) -> None:
        self._recent_activity = [_activity_row(item) for item in items or ()]
        self.activityChanged.emit()

    def bind_import_task(self, *_args: Any) -> None:
        pass

    def set_import_progress(self, *_args: Any) -> None:
        pass

    def set_import_task_state(self, *_args: Any) -> None:
        pass

    def set_import_error(self, message: str | None = None) -> None:
        if message:
            self.set_error(message)

    def show_import_discovery(self, *_args: Any) -> None:
        pass

    # ------------------------------------------------------------------
    # Data-management panel. Reads and deletes leave through the signals
    # declared above; Core's answers come back through the hooks below. The
    # panel never touches disk and never imports Core.
    # ------------------------------------------------------------------
    def show_deletion_preview(self, recording_id: Any = None, preview: Any = None) -> None:
        # The Recordings page listens to the same preview signal; ignore any
        # preview that is not the recording this panel shows.
        if not self._manager_open or str(recording_id or "") != self._manager_recording_id:
            return
        self._manager_preview = preview
        if self._manager_silent_refresh:
            self._manager_silent_preview_seen = True
        # Reset per-source inventory cache so sequential refresh fetches fresh confirmation tokens.
        # During a silent post-delete refresh, keep visible inventories intact so badges/draft counts do not blink.
        if self._manager_silent_refresh:
            self._manager_pending_inventories = {}
        else:
            self._manager_inventories_by_source = {}
            self._manager_pending_inventories = {}
        self._manager_lineage_fetching_source = ""
        self._manager_source_rows = self._build_source_rows()
        if self._manager_source_id not in {row["sourceId"] for row in self._manager_source_rows}:
            self._manager_source_id = self._hinted_source_id() or (
                self._manager_source_rows[0]["sourceId"] if self._manager_source_rows else ""
            )
            if not self._manager_silent_refresh:
                self._manager_inventory = None
                self._manager_artifact_rows = []
                self._build_manager_texts()
        if not self._manager_silent_refresh:
            self._rebuild_lineage_graph()
        if not self._manager_source_id:
            self._manager_silent_refresh = False
            self._manager_loading = False
            self.managerChanged.emit()
            return
        # Sizes and history change after every run, so the selected source is read again.
        self._manager_loading = not self._manager_silent_refresh
        self.managerChanged.emit()
        self.source_artifact_inventory_requested.emit(
            self._manager_recording_id, self._manager_source_id
        )

    def show_source_artifact_inventory(
        self, recording_id: Any = None, source_id: Any = None, inventory: Any = None
    ) -> None:
        sid = str(source_id or "")
        if not self._manager_open or str(recording_id or "") != self._manager_recording_id:
            return
        is_current = sid == self._manager_source_id
        is_lineage_fetch = sid == self._manager_lineage_fetching_source
        if is_current and not self._manager_silent_refresh and self._probe_next_source(inventory):
            return
        if is_lineage_fetch:
            self._manager_lineage_fetching_source = ""
        if self._manager_silent_refresh and not self._manager_silent_preview_seen:
            # Arrived before this refresh's preview (the controller re-reads the source
            # right after a delete). The preview round reads it again; the tree stays as is.
            return
        if self._manager_silent_refresh:
            self._manager_pending_inventories[sid] = inventory
            if not self.managerHasPendingLineageSources:
                self._manager_inventories_by_source = dict(self._manager_pending_inventories)
                self._manager_pending_inventories = {}
                self._manager_inventory = self._manager_inventories_by_source.get(self._manager_source_id)
                self._manager_artifact_rows = self._build_artifact_rows(set())
                self._build_manager_texts()
                self._manager_silent_refresh = False
                self._rebuild_lineage_graph()
                self._manager_loading = False
        else:
            self._manager_inventories_by_source[sid] = inventory
            if is_current:
                self._manager_inventory = inventory
                self._manager_artifact_rows = self._build_artifact_rows(set())
                self._build_manager_texts()
            self._rebuild_lineage_graph()
            if is_current or is_lineage_fetch:
                self._manager_loading = False
        self._manager_error = ""
        self.managerChanged.emit()

    def mark_delete_pending(self, *_args: Any) -> None:
        pass

    def set_management_operation_started(self, *_args: Any) -> None:
        self.set_busy(True)
        self._manager_busy = True
        self._manager_error = ""
        self.managerChanged.emit()

    def set_management_operation_failed(self, *args: Any) -> None:
        # Connected to ``operation_failed(task_id, error)``: the error is the last argument.
        error = args[-1] if args else None
        message = str(getattr(error, "message", error) or "")
        was_silent = self._manager_silent_refresh
        self._manager_silent_refresh = False
        self.set_busy(False)
        self._manager_busy = False
        self._manager_loading = False
        if self._manager_open and self._manager_recording_id:
            self._manager_inventories_by_source = {}
            self._manager_pending_inventories = {}
            self._manager_lineage_fetching_source = ""
        if message:
            self.set_error(message)
            self._manager_error = message
        if was_silent and self._manager_open and self._manager_recording_id:
            self._request_preview()
            return
        self.managerChanged.emit()

    def set_management_operation_succeeded(self, *_args: Any) -> None:
        self.set_busy(False)
        self.set_notice(self.tr("Data updated"))
        self._manager_busy = False
        self._manager_error = ""
        # The controller reloads the summary after every command. The panel reads
        # its preview again once that reload lands (set_summary_recordings): a
        # preview requested here would be dropped by the controller's reload.
        self.managerChanged.emit()

    def set_summary_error(self, message: str | None = None) -> None:
        if message:
            self.set_error(message)
            if self._manager_open:
                self._manager_loading = False
                self._manager_error = str(getattr(message, "message", message) or "")
                self.managerChanged.emit()

    def set_page_visible(self, visible: bool) -> None:
        super().set_page_visible(visible)
        if not visible:
            # Both QML hosts share this view-model; leaving the page closes the panel.
            self.closeDataManager()
        elif self._pending_request is not None:
            self._apply_pending_request()

    @Slot(str, str, object)
    def _on_data_manager_requested(self, recording_id: str, source_hint: str, kinds: object) -> None:
        """A stage page asked for its results: apply now, or when the Overview page shows."""
        self._pending_request = (
            str(recording_id or ""),
            str(source_hint or ""),
            tuple(str(kind) for kind in (kinds or ())),
        )
        if self._page_visible:
            self._apply_pending_request()

    def _apply_pending_request(self) -> None:
        request, self._pending_request = self._pending_request, None
        if request is None:
            return
        recording_id, source_hint, kinds = request
        self._manager_kind_filter = kinds
        self._manager_source_hint = source_hint
        # With a kind filter and no source hint, open on the first source that has
        # such results (they may live in the external-camera source, not the first one).
        self._manager_probed = set() if kinds and not source_hint else None
        self._open_manager(recording_id)
        if not self._manager_open:
            # Nothing to show (no recordings yet): do not keep a filter for a closed panel.
            self._manager_kind_filter = ()
            self._manager_probed = None
            self._manager_source_hint = ""

    def retranslate(self) -> None:
        """Rebuild the panel's translated labels after a language switch."""
        self._pipeline_model.refresh_headers()
        checked = {row["artifactId"] for row in self._manager_artifact_rows if row["checked"]}
        self._manager_source_rows = self._build_source_rows()
        self._manager_artifact_rows = self._build_artifact_rows(checked)
        self._build_manager_texts()
        self._rebuild_lineage_graph()
        self.managerChanged.emit()

    def _free_text(self, size_bytes: int) -> str:
        if size_bytes <= 0:
            return ""
        return self.tr("{size} can be freed").format(size=_size_text(size_bytes))

    def _build_source_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for source in _val(self._manager_preview, "sources", ()) or ():
            source_id = str(_val(source, "source_id") or "")
            kind = str(_val(source, "kind") or "")
            status = str(_val(source, "status") or "")
            rows.append(
                {
                    "sourceId": source_id,
                    "name": str(_val(source, "display_name") or source_id),
                    "kindLabel": _tr(_SOURCE_KIND_LABELS[kind]) if kind in _SOURCE_KIND_LABELS else kind,
                    "status": (
                        _tr(_SOURCE_STATUS_LABELS[status]) if status in _SOURCE_STATUS_LABELS else status.replace("_", " ")
                    ),
                    "sizeText": _size_text(_val(source, "size_bytes", 0)),
                    "reclaimableText": self._free_text(int(_val(source, "reclaimable_size_bytes", 0) or 0)),
                    "deletable": bool(_val(source, "deletable", False)),
                    "blockedText": _reason_text(*(_val(source, "blocked_reasons", ()) or ())),
                }
            )
        return rows

    def _build_artifact_rows(self, checked: set[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for artifact in _val(self._manager_inventory, "artifacts", ()) or ():
            artifact_id = str(_val(artifact, "artifact_id") or "")
            kind = str(_val(artifact, "kind") or "")
            if self._manager_kind_filter and kind not in self._manager_kind_filter:
                continue
            deletable = bool(_val(artifact, "deletable", False))
            size_bytes = int(_val(artifact, "size_bytes", 0) or 0)
            reasons = (_val(artifact, "protected_reason"), *(_val(artifact, "dependencies", ()) or ()))
            rows.append(
                {
                    "artifactId": artifact_id,
                    "kindLabel": _tr(_ARTIFACT_KIND_LABELS[kind]) if kind in _ARTIFACT_KIND_LABELS else kind,
                    "name": str(_val(artifact, "display_name") or artifact_id),
                    "createdText": local_time_text(_val(artifact, "created_at_utc", "")),
                    "sizeText": _size_text(size_bytes),
                    "sizeBytes": size_bytes,
                    "fileCount": int(_val(artifact, "file_count", 0) or 0),
                    "deletable": deletable,
                    "protectedText": "" if deletable else _reason_text(*reasons),
                    "checked": deletable and artifact_id in checked,
                }
            )
        return rows

    def _build_manager_texts(self) -> None:
        inventory = self._manager_inventory
        self._manager_reclaimable_text = self._free_text(
            int(_val(inventory, "reclaimable_size_bytes", 0) or 0)
        )
        blocked = _reason_text(*(_val(inventory, "blocked_reasons", ()) or ()))
        source = self._source_row(self._manager_source_id)
        # The selected source row already shows the same reason; repeat it only when it adds something.
        same_as_source = source is not None and blocked == source["blockedText"]
        self._manager_blocked_text = "" if same_as_source else blocked

    def _probe_next_source(self, inventory: Any) -> bool:
        """While searching for the requested kinds: move on when this source has none.

        Returns True when another source's inventory was requested instead.
        """
        if self._manager_probed is None or not self._manager_kind_filter:
            return False
        self._manager_probed.add(self._manager_source_id)
        kinds = set(self._manager_kind_filter)
        if any(str(_val(a, "kind") or "") in kinds for a in (_val(inventory, "artifacts", ()) or ())):
            self._manager_probed = None  # found: stay here
            return False
        untried = [row["sourceId"] for row in self._manager_source_rows if row["sourceId"] not in self._manager_probed]
        if not untried:
            self._manager_probed = None  # none has them: show this (empty, filtered) source
            return False
        self._manager_source_id = untried[0]
        self._manager_inventory = None
        self._manager_artifact_rows = []
        self._build_manager_texts()
        self._manager_loading = True
        self.managerChanged.emit()
        self.source_artifact_inventory_requested.emit(self._manager_recording_id, untried[0])
        return True

    def _hinted_source_id(self) -> str:
        """First source of the preview whose kind contains the request's hint ("" when none)."""
        hint = self._manager_source_hint
        if not hint:
            return ""
        return next(
            (
                str(_val(source, "source_id") or "")
                for source in _val(self._manager_preview, "sources", ()) or ()
                if hint in str(_val(source, "kind") or "")
            ),
            "",
        )

    def _source_row(self, source_id: str) -> dict[str, Any] | None:
        return next((row for row in self._manager_source_rows if row["sourceId"] == source_id), None)

    def _artifact_row(self, artifact_id: str) -> dict[str, Any] | None:
        return next((row for row in self._manager_artifact_rows if row["artifactId"] == artifact_id), None)

    def _checked_rows(self) -> list[dict[str, Any]]:
        return [row for row in self._manager_artifact_rows if row["checked"]]

    def _artifacts_deletable(self) -> bool:
        """Core allows deleting this source's history and issued a confirmation token."""
        inventory = self._manager_inventory
        return bool(
            _val(inventory, "can_delete_artifacts", False) and _val(inventory, "confirmation_token", "")
        )

    def _known_recording_id(self, recording_id: str) -> str:
        ids = [item["recordingId"] for item in self._manager_recordings]
        if recording_id in ids:
            return recording_id
        return ids[0] if ids else ""

    def _request_preview(self) -> None:
        self._manager_loading = not self._manager_silent_refresh
        self.managerChanged.emit()
        self.recording_delete_menu_requested.emit(self._manager_recording_id)

    def _set_lineage_graph(
        self,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, str]],
    ) -> None:
        if nodes == self._manager_lineage_nodes and edges == self._manager_lineage_edges:
            return
        self._manager_lineage_nodes = nodes
        self._manager_lineage_edges = edges
        self.lineageGraphChanged.emit()

    def _begin_manage(self, recording_id: str) -> None:
        # The open panel has its own first-use tour; the Overview tour waits until it closes.
        guide_context().set_context(_OVERVIEW_PAGE_KEY, _DATA_MANAGER_TOUR_KEY)
        self._manager_silent_refresh = False
        self._manager_silent_preview_seen = False
        self._manager_recording_id = recording_id
        self._manager_preview = None
        self._manager_inventory = None
        self._manager_inventories_by_source = {}
        self._manager_pending_inventories = {}
        self._manager_lineage_fetching_source = ""
        self._set_lineage_graph([], [])
        self._manager_source_id = ""
        self._manager_source_rows = []
        self._manager_artifact_rows = []
        self._build_manager_texts()
        self._manager_error = ""
        self._request_preview()

    def _lineage_source_ids(self) -> list[str]:
        rows = self._manager_source_rows
        real = [r["sourceId"] for r in rows if not str(r["sourceId"]).startswith("sync:diagnostic:")]
        has_materialized_sync = any(
            not str(sid).startswith("sync:sync_") and sid != "original_scene"
            for sid in real
        )
        if has_materialized_sync:
            filtered: list[str] = []
            for sid in real:
                if str(sid).startswith("sync:sync_"):
                    inv = self._manager_inventories_by_source.get(sid)
                    arts = _val(inv, "artifacts", ()) or () if inv is not None else ()
                    if not any(str(_val(a, "kind") or "") != "source_core" for a in arts):
                        continue
                filtered.append(sid)
            return filtered
        return real

    @staticmethod
    def _parse_dep_tags(dependencies: Iterable[Any]) -> dict[str, str]:
        tags: dict[str, str] = {}
        for raw in dependencies or ():
            text = str(raw or "")
            if ":" in text:
                key, val = text.split(":", 1)
                tags[key.strip()] = val.strip()
        return tags

    def _rebuild_lineage_graph(self) -> None:
        rec_id = self._manager_recording_id
        if not self._manager_open or not rec_id:
            self._set_lineage_graph([], [])
            return

        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, str]] = []
        root_id = f"rec:{rec_id}"
        rec_label = self.managedRecordingLabel or rec_id
        nodes.append(
            {
                "id": root_id,
                "parentId": "",
                "layer": 0,
                "stageName": self.tr("Recording"),
                "typeLabel": self.tr("Recording"),
                "title": rec_label,
                "meta": self.tr("Original files protected"),
                "sizeBytes": 0,
                "sizeText": self.tr("Protected"),
                "deletable": False,
                "protected": True,
                "active": False,
                "draft": False,
                "sourceId": "",
                "artifactId": "",
                "nodeKind": "recording",
            }
        )

        sync_counter = 0
        for row in self._manager_source_rows:
            sid = str(row["sourceId"])
            if sid not in self._lineage_source_ids():
                continue
            inv = self._manager_inventories_by_source.get(sid)
            artifacts = list(_val(inv, "artifacts", ()) or ()) if inv is not None else []
            visible_artifacts = [
                a for a in artifacts
                if str(_val(a, "kind") or "") not in ("source_core", "protected_reference", "aoi_library_reference")
            ]

            src_node_id = f"src:{sid}"
            is_orig = sid == "original_scene"
            if is_orig and not visible_artifacts and len(self._lineage_source_ids()) > 1:
                # Hide empty default-view stub when synced branches carry the work unless it has artifacts
                pass
            if not is_orig:
                sync_counter += 1
            src_size = 0
            for s_obj in _val(self._manager_preview, "sources", ()) or ():
                if str(_val(s_obj, "source_id") or "") == sid:
                    src_size = int(_val(s_obj, "size_bytes", 0) or 0)
                    break

            nodes.append(
                {
                    "id": src_node_id,
                    "parentId": root_id,
                    "layer": 1,
                    "stageName": self.tr("Sync"),
                    "typeLabel": self.tr("Default view") if is_orig else self.tr("Synced camera"),
                    "title": self.tr("Original scene") if is_orig else (
                        self.tr("Synced camera #{n}").format(n=sync_counter) if sync_counter > 1 else row["name"]
                    ),
                    "meta": self.tr("Main eye-tracking video") if is_orig else (
                        f"{row['sizeText']} · {self.tr('Ready')}"
                        if not visible_artifacts else row["sizeText"]
                    ),
                    "sizeBytes": 0 if is_orig else src_size,
                    "sizeText": self.tr("Protected") if is_orig else row["sizeText"],
                    "deletable": False if is_orig else bool(row["deletable"]),
                    "protected": is_orig,
                    "active": (not is_orig and bool(visible_artifacts)),
                    "draft": False,
                    "sourceId": sid,
                    "artifactId": "",
                    "nodeKind": "source",
                }
            )
            edges.append({"fromId": root_id, "toId": src_node_id})

            # Group source artifacts by stage to connect causal edges cleanly
            event_nodes: list[dict[str, Any]] = []
            aoi_nodes: list[dict[str, Any]] = []
            mv_nodes: list[dict[str, Any]] = []
            epoch_nodes: list[dict[str, Any]] = []
            stat_nodes: list[dict[str, Any]] = []

            for art in visible_artifacts:
                aid = str(_val(art, "artifact_id") or "")
                kind = str(_val(art, "kind") or "")
                deletable = bool(_val(art, "deletable", False))
                sz = int(_val(art, "size_bytes", 0) or 0)
                sz_txt = _size_text(sz) if sz > 0 else self.tr("Bundled")
                tags = self._parse_dep_tags(_val(art, "dependencies", ()) or ())
                is_active = tags.get("active") == "true"
                is_draft = tags.get("status", "").upper() == "DRAFT"
                created = local_time_text(_val(art, "created_at_utc", ""))
                short_date = created[5:10] if len(created) >= 10 else ""
                nid = f"art:{sid}:{aid}"

                if kind in ("sync_alignment", "sync_leftover"):
                    # These belong to the recording, so they are branches of their own.
                    confirmed = tags.get("confirmed") == "true"
                    nodes.append(
                        {
                            "id": nid,
                            "parentId": root_id,
                            "layer": 1,
                            "stageName": self.tr("Sync"),
                            "typeLabel": _kind_label(kind),
                            "title": str(_val(art, "display_name") or aid),
                            "meta": " · ".join(
                                part
                                for part in (
                                    self.tr("Confirmed") if confirmed else "",
                                    sz_txt,
                                    short_date,
                                )
                                if part
                            ),
                            "sizeBytes": sz,
                            "sizeText": sz_txt if deletable else self.tr("Protected"),
                            "deletable": deletable,
                            "protected": not deletable,
                            "active": confirmed,
                            "draft": False,
                            "sourceId": sid,
                            "artifactId": aid,
                            "nodeKind": "artifact",
                        }
                    )
                    edges.append({"fromId": root_id, "toId": nid})
                elif kind in ("vendor_event", "event_run"):
                    ev_cnt = tags.get("events") or tags.get("fixations")
                    meta_parts = [self.tr("{n} events").format(n=ev_cnt)] if ev_cnt else []
                    if kind == "vendor_event":
                        meta_parts.append(self.tr("Protected"))
                    else:
                        meta_parts.append(sz_txt)
                    node = {
                        "id": nid,
                        "parentId": src_node_id,
                        "layer": 2,
                        "stageName": self.tr("Events"),
                        "typeLabel": self.tr("Vendor native") if kind == "vendor_event" else self.tr("Event run"),
                        "title": str(_val(art, "display_name") or aid),
                        "meta": " · ".join(meta_parts) or sz_txt,
                        "sizeBytes": sz,
                        "sizeText": self.tr("Protected") if not deletable else sz_txt,
                        "deletable": deletable,
                        "protected": kind == "vendor_event",
                        "active": is_active,
                        "draft": False,
                        "sourceId": sid,
                        "artifactId": aid,
                        "nodeKind": "artifact",
                        "_tags": tags,
                        "_shortId": aid.split(":", 1)[1] if ":" in aid else aid,
                    }
                    event_nodes.append(node)
                elif kind in ("aoi_tracking_run", "aoi_composite_run"):
                    meta = f"{sz_txt} · {short_date}" if short_date else sz_txt
                    node = {
                        "id": nid,
                        "parentId": src_node_id,
                        "layer": 3,
                        "stageName": self.tr("AOI"),
                        "typeLabel": self.tr("AOI V3") if kind == "aoi_composite_run" else self.tr("AOI"),
                        "title": str(_val(art, "display_name") or aid),
                        "meta": meta,
                        "sizeBytes": sz,
                        "sizeText": sz_txt,
                        "deletable": deletable,
                        "protected": False,
                        "active": is_active,
                        "draft": False,
                        "sourceId": sid,
                        "artifactId": aid,
                        "nodeKind": "artifact",
                        "_tags": tags,
                        "_shortId": aid.split(":", 1)[1] if ":" in aid else aid,
                    }
                    aoi_nodes.append(node)
                elif kind == "mapping_version":
                    meta = f"{sz_txt} · {short_date}" if short_date else sz_txt
                    node = {
                        "id": nid,
                        "parentId": src_node_id,
                        "layer": 3,
                        "stageName": self.tr("AOI"),
                        "typeLabel": self.tr("AOI review"),
                        "title": str(_val(art, "display_name") or aid),
                        "meta": meta,
                        "sizeBytes": sz,
                        "sizeText": sz_txt,
                        "deletable": deletable,
                        "protected": False,
                        "active": is_active,
                        "draft": False,
                        "sourceId": sid,
                        "artifactId": aid,
                        "nodeKind": "artifact",
                        "_tags": tags,
                        "_shortId": aid.split(":", 1)[1] if ":" in aid else aid,
                    }
                    mv_nodes.append(node)
                elif kind in ("epoch_revision", "epoch_v2_revision"):
                    if is_draft and not self._manager_show_drafts:
                        continue
                    origin_lbl = self.tr("GPS") if tags.get("origin") == "gps_geofence" else self.tr("Epochs")
                    sec_cnt = tags.get("sections")
                    meta_parts = [sz_txt]
                    if sec_cnt:
                        meta_parts.insert(0, self.tr("{n} seg(s)").format(n=sec_cnt))
                    elif short_date:
                        meta_parts.append(short_date)
                    node = {
                        "id": nid,
                        "parentId": src_node_id,
                        "layer": 4,
                        "stageName": self.tr("Epochs"),
                        "typeLabel": self.tr("Draft") if is_draft else origin_lbl,
                        "title": str(_val(art, "display_name") or aid),
                        "meta": " · ".join(meta_parts),
                        "sizeBytes": sz,
                        "sizeText": sz_txt,
                        "deletable": deletable,
                        "protected": False,
                        "active": is_active,
                        "draft": is_draft,
                        "sourceId": sid,
                        "artifactId": aid,
                        "nodeKind": "artifact",
                        "_tags": tags,
                        "_shortId": aid.split(":", 1)[1] if ":" in aid else aid,
                    }
                    epoch_nodes.append(node)
                elif kind == "statistics_dataset":
                    meta = f"{sz_txt} · {short_date}" if short_date else sz_txt
                    node = {
                        "id": nid,
                        "parentId": src_node_id,
                        "layer": 5,
                        "stageName": self.tr("Statistics"),
                        "typeLabel": self.tr("Dataset"),
                        "title": str(_val(art, "display_name") or aid),
                        "meta": meta,
                        "sizeBytes": sz,
                        "sizeText": sz_txt,
                        "deletable": deletable,
                        "protected": False,
                        "active": is_active,
                        "draft": False,
                        "sourceId": sid,
                        "artifactId": aid,
                        "nodeKind": "artifact",
                        "_tags": tags,
                        "_shortId": aid.split(":", 1)[1] if ":" in aid else aid,
                    }
                    stat_nodes.append(node)

            # Resolve causal edges
            default_ev_parent = event_nodes[0]["id"] if event_nodes else src_node_id
            ev_by_short = {n["_shortId"]: n["id"] for n in event_nodes}
            for n in event_nodes:
                edges.append({"fromId": n["parentId"], "toId": n["id"]})
                nodes.append(n)

            aoi_by_short = {n["_shortId"]: n["id"] for n in aoi_nodes}
            for n in aoi_nodes:
                ev_ref = n["_tags"].get("event_run", "")
                p_id = ev_by_short.get(ev_ref, default_ev_parent)
                n["parentId"] = p_id
                edges.append({"fromId": p_id, "toId": n["id"]})
                nodes.append(n)

            default_aoi_parent = aoi_nodes[0]["id"] if aoi_nodes else default_ev_parent
            mv_by_short = {n["_shortId"]: n["id"] for n in mv_nodes}
            for n in mv_nodes:
                mr_ref = n["_tags"].get("mapping_run", "")
                p_id = aoi_by_short.get(mr_ref, default_aoi_parent)
                n["parentId"] = p_id
                edges.append({"fromId": p_id, "toId": n["id"]})
                nodes.append(n)

            default_epoch_parent = (
                next((n["id"] for n in mv_nodes if n["active"]), mv_nodes[-1]["id"])
                if mv_nodes
                else default_aoi_parent
            )
            ep_by_short = {n["_shortId"]: n["id"] for n in epoch_nodes}
            for n in epoch_nodes:
                n["parentId"] = default_epoch_parent
                edges.append({"fromId": default_epoch_parent, "toId": n["id"]})
                nodes.append(n)

            default_stat_parent = (
                next((n["id"] for n in epoch_nodes if n["active"]), epoch_nodes[-1]["id"])
                if epoch_nodes
                else default_epoch_parent
            )
            for n in stat_nodes:
                t = n["_tags"]
                p_id = (
                    ep_by_short.get(t.get("epoch_v2", ""))
                    or ep_by_short.get(t.get("epoch", ""))
                    or mv_by_short.get(t.get("mapping_version", ""))
                    or aoi_by_short.get(t.get("mapping_run", ""))
                    or ev_by_short.get(t.get("event_run", ""))
                    or default_stat_parent
                )
                n["parentId"] = p_id
                edges.append({"fromId": p_id, "toId": n["id"]})
                nodes.append(n)

        self._mark_stream_results(nodes)
        # Strip internal helper keys before exposing to QML
        for n in nodes:
            n.pop("_tags", None)
            n.pop("_shortId", None)
        self._set_lineage_graph(nodes, edges)

    def _mark_stream_results(self, nodes: list[dict[str, Any]]) -> None:
        """Note on result cards which bound file they came from, or that it has changed since.

        GPS Epochs come from the GPS file; the synced camera branches (gaze transfer) use
        the IMU. Epochs made from external events carry no origin tag of their own, so
        they get no note.
        """
        cells = {cell["role"]: cell for cell in self._streams_by_recording.get(self._manager_recording_id) or []}
        gps, imu = cells.get("gps"), cells.get("imu")
        for node in nodes:
            synced_branch = node.get("nodeKind") == "source" and node.get("sourceId") != "original_scene"
            if node.get("nodeKind") != "artifact" and not synced_branch:
                continue
            tags = node.get("_tags") or {}
            stage = node.get("stageName")
            notes: list[str] = []
            if gps and stage == self.tr("Epochs") and tags.get("origin") == "gps_geofence":
                if gps["stale"]:
                    notes.append(self.tr("Out of date: GPS file changed"))
                elif gps["status"] == "bound" and gps["fileName"]:
                    notes.append(self.tr("From bound GPS file %1").replace("%1", gps["fileName"]))
            if imu and imu["stale"] and synced_branch:
                notes.append(self.tr("Out of date: IMU file changed"))
            if notes:
                node["meta"] = " · ".join([*notes, node["meta"]]) if node.get("meta") else " · ".join(notes)

    def _follow_summary_reload(self) -> None:
        """Any summary reload (after a run or a delete) re-reads an open panel."""
        if not self._manager_open:
            self.managerChanged.emit()
            return
        if self._manager_recording_id not in {item["recordingId"] for item in self._manager_recordings}:
            self.closeDataManager()
            return
        if self._manager_lineage_nodes and not self._manager_loading:
            # The tree is already on screen: read everything again in the background and
            # swap the result in once, instead of clearing the tree and refilling it.
            self._begin_silent_refresh()
        self._request_preview()

    def _begin_silent_refresh(self) -> None:
        self._manager_silent_refresh = True
        self._manager_silent_preview_seen = False
        self._manager_pending_inventories = {}

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------
    @Property(str, notify=projectChanged)
    def projectName(self) -> str:
        return self._project_name

    @Property(str, notify=projectChanged)
    def projectSubtitle(self) -> str:
        return self._project_subtitle

    @Property(str, notify=projectChanged)
    def deviceName(self) -> str:
        return self._device_name

    @Property(str, notify=projectChanged)
    def sourcePath(self) -> str:
        return self._source_path

    @Property(str, notify=projectChanged)
    def analysisPath(self) -> str:
        return self._analysis_path

    @Property(str, notify=projectChanged)
    def description(self) -> str:
        return self._description

    @Property(int, notify=recordingsChanged)
    def recordingCount(self) -> int:
        return self._recording_count

    @Property(int, notify=recordingsChanged)
    def eventsReadyCount(self) -> int:
        return self._events_ready_count

    @Property(int, notify=recordingsChanged)
    def aoiMappedCount(self) -> int:
        return self._aoi_mapped_count

    @Property(int, notify=recordingsChanged)
    def epochsLabelledCount(self) -> int:
        return self._epochs_labelled_count

    @Property("QVariantList", notify=recordingsChanged)
    def recordingStreams(self) -> list[dict[str, Any]]:
        """Per recording: GPS, IMU, markers and external video status cells."""
        return self._stream_rows

    def set_stream_binding(self, vm: QObject | None) -> None:
        """Bind, unbind and batch dialogs for the stream columns (U2)."""
        self._stream_binding = vm
        if vm is not None:
            vm.notice.connect(self._show_stream_notice)
            vm.set_context(self._project_id, [(row["recordingId"], row["name"]) for row in self._stream_rows])
        self.streamBindingChanged.emit()

    def _show_stream_notice(self, text: str) -> None:
        # Clear first so the same message twice still shows.
        self.set_notice("")
        self.set_notice(text)

    @Property(QObject, notify=streamBindingChanged)
    def streamBinding(self) -> QObject | None:
        return self._stream_binding

    @Property(int, constant=True)
    def streamColumnOffset(self) -> int:
        return STREAM_COLUMN_OFFSET

    @Property(QObject, notify=recordingsChanged)
    def pipelineTableModel(self) -> SimpleTableModel:
        return self._pipeline_model

    @Property("QVariantList", notify=recordingsChanged)
    def qualityBars(self) -> list[float]:
        return self._quality_bars

    @Property("QVariantList", notify=recordingsChanged)
    def qualityRows(self) -> list[dict[str, Any]]:
        return self._quality_rows

    @Property(float, constant=True)
    def qualityGoodPercent(self) -> float:
        """Valid-sample share at or above which a recording counts as good quality."""
        return _QUALITY_GOOD_PERCENT

    @Property(float, constant=True)
    def qualityFairPercent(self) -> float:
        """Valid-sample share below which a recording counts as poor quality."""
        return _QUALITY_FAIR_PERCENT

    @Property(str, notify=recordingsChanged)
    def qualityAverageText(self) -> str:
        return "—" if self._quality_average < 0 else f"{self._quality_average:.1f}%"

    @Property("QVariantList", notify=activityChanged)
    def recentActivity(self) -> list[dict[str, str]]:
        return self._recent_activity

    @Property(bool, notify=managerChanged)
    def dataManagerOpen(self) -> bool:
        return self._manager_open

    @Property(str, notify=managerChanged)
    def managedRecordingId(self) -> str:
        return self._manager_recording_id

    @Property(str, notify=managerChanged)
    def managedRecordingLabel(self) -> str:
        return next(
            (item["label"] for item in self._manager_recordings if item["recordingId"] == self._manager_recording_id),
            "",
        )

    @Property("QVariantList", notify=recordingsChanged)
    def managerRecordings(self) -> list[dict[str, str]]:
        return self._manager_recordings

    @Property("QVariantList", notify=managerChanged)
    def managerSources(self) -> list[dict[str, Any]]:
        return self._manager_source_rows

    @Property(str, notify=managerChanged)
    def managedSourceId(self) -> str:
        return self._manager_source_id

    @Property(str, notify=managerChanged)
    def managedSourceName(self) -> str:
        row = self._source_row(self._manager_source_id)
        return row["name"] if row is not None else ""

    @Property("QVariantList", notify=managerChanged)
    def managerArtifacts(self) -> list[dict[str, Any]]:
        return self._manager_artifact_rows

    @Property("QVariantList", notify=lineageGraphChanged)
    def managerLineageNodes(self) -> list[dict[str, Any]]:
        return self._manager_lineage_nodes

    @Property("QVariantList", notify=lineageGraphChanged)
    def managerLineageEdges(self) -> list[dict[str, str]]:
        return self._manager_lineage_edges

    @Property(bool, notify=managerChanged)
    def managerHasPendingLineageSources(self) -> bool:
        target_map = (
            self._manager_pending_inventories
            if self._manager_silent_refresh
            else self._manager_inventories_by_source
        )
        return any(
            sid not in target_map
            for sid in self._lineage_source_ids()
        )

    @Property(bool, notify=managerChanged)
    def managerCanExcludeRecording(self) -> bool:
        return bool(
            self._manager_open
            and self._manager_recording_id
            and _val(self._manager_preview, "can_delete_recording", False)
            and _val(self._manager_preview, "confirmation_token", "")
            and not self._manager_busy
            and not self._manager_loading
        )

    @Property(bool, notify=managerChanged)
    def managerShowDrafts(self) -> bool:
        return self._manager_show_drafts

    @Property(int, notify=managerChanged)
    def managerDraftCount(self) -> int:
        count = 0
        for sid in self._lineage_source_ids():
            inv = self._manager_inventories_by_source.get(sid)
            for art in (_val(inv, "artifacts", ()) or ()) if inv is not None else ():
                tags = self._parse_dep_tags(_val(art, "dependencies", ()) or ())
                if tags.get("status", "").upper() == "DRAFT":
                    count += 1
        return count

    @Property(str, notify=managerChanged)
    def managerReclaimableText(self) -> str:
        return self._manager_reclaimable_text

    @Property(str, notify=managerChanged)
    def managerBlockedText(self) -> str:
        return self._manager_blocked_text

    @Property(int, notify=managerChanged)
    def managerCheckedCount(self) -> int:
        return len(self._checked_rows())

    @Property(str, notify=managerChanged)
    def managerCheckedSizeText(self) -> str:
        return _size_text(sum(row["sizeBytes"] for row in self._checked_rows()))

    @Property(bool, notify=managerChanged)
    def managerCanDeleteChecked(self) -> bool:
        return bool(
            self._checked_rows()
            and self._artifacts_deletable()
            and not self._manager_busy
            and not self._manager_loading
        )

    @Property(bool, notify=managerChanged)
    def managerCanDeleteSource(self) -> bool:
        row = self._source_row(self._manager_source_id)
        return bool(row is not None and row["deletable"] and not self._manager_busy)

    @Property(bool, notify=managerChanged)
    def managerBusy(self) -> bool:
        return self._manager_busy

    @Property(bool, notify=managerChanged)
    def managerLoading(self) -> bool:
        return self._manager_loading

    @Property(str, notify=managerChanged)
    def managerError(self) -> str:
        return self._manager_error

    @Property("QVariantList", notify=managerChanged)
    def managerKindFilter(self) -> list[str]:
        """Result kinds the history lists; empty when every kind is shown."""
        return list(self._manager_kind_filter)

    @Property(str, notify=managerChanged)
    def managerFilterText(self) -> str:
        if not self._manager_kind_filter:
            return ""
        separator = QCoreApplication.translate("OverviewViewModel", ", ")
        kinds = separator.join(_kind_label(kind) for kind in self._manager_kind_filter)
        return self.tr("Showing: {kinds}").format(kinds=kinds)

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot()
    def continueAnalysis(self) -> None:
        self.page_requested.emit(1)

    @Slot(str)
    def openDataManager(self, recording_id: str = "") -> None:
        # The Overview button and the row click open a plain panel: no filter, default source.
        self._manager_kind_filter = ()
        self._manager_probed = None
        self._manager_source_hint = ""
        self._open_manager(str(recording_id or ""))

    def _open_manager(self, recording_id: str) -> None:
        target = self._known_recording_id(recording_id)
        if not target:
            return
        self._manager_open = True
        self._begin_manage(target)

    @Slot(str)
    def selectManagedRecording(self, recording_id: str) -> None:
        target = self._known_recording_id(str(recording_id or ""))
        if not target or (self._manager_open and target == self._manager_recording_id):
            return
        self._manager_open = True
        self._begin_manage(target)

    @Slot()
    def closeDataManager(self) -> None:
        self._manager_kind_filter = ()
        self._manager_probed = None
        self._manager_source_hint = ""
        if not self._manager_open:
            return
        self._manager_open = False
        self._manager_loading = False
        self._manager_silent_refresh = False
        self._manager_pending_inventories = {}
        self._manager_error = ""
        guide_context().set_context(_OVERVIEW_PAGE_KEY, "")
        self.managerChanged.emit()

    @Slot()
    def clearKindFilter(self) -> None:
        if not self._manager_kind_filter:
            return
        self._manager_kind_filter = ()
        self._manager_probed = None
        # Checks go with the filter: a row hidden by it must not stay selected for delete.
        self._manager_artifact_rows = self._build_artifact_rows(set())
        self.managerChanged.emit()

    @Slot(str)
    def selectManagedSource(self, source_id: str) -> None:
        target = str(source_id or "")
        if not self._manager_open or self._source_row(target) is None:
            return
        self._manager_probed = None  # the user chose a source: stop searching
        if target == self._manager_source_id and (self._manager_loading or self._manager_inventory is not None):
            return
        self._manager_source_id = target
        self._manager_inventory = None
        self._manager_artifact_rows = []
        self._build_manager_texts()
        self._manager_error = ""
        self._manager_loading = True
        self.managerChanged.emit()
        self.source_artifact_inventory_requested.emit(self._manager_recording_id, target)

    @Slot(str)
    def toggleArtifact(self, artifact_id: str) -> None:
        row = self._artifact_row(str(artifact_id or ""))
        if row is None or not row["deletable"] or self._manager_busy or self._manager_loading:
            return
        row["checked"] = not row["checked"]
        self.managerChanged.emit()

    @Slot()
    def checkAllDeletable(self) -> None:
        if self._manager_busy or self._manager_loading:
            return
        for row in self._manager_artifact_rows:
            row["checked"] = bool(row["deletable"])
        self.managerChanged.emit()

    @Slot()
    def clearChecks(self) -> None:
        for row in self._manager_artifact_rows:
            row["checked"] = False
        self.managerChanged.emit()

    @Slot()
    def deleteCheckedArtifacts(self) -> None:
        ids = [row["artifactId"] for row in self._checked_rows()]
        if not ids or self._manager_busy or self._manager_loading:
            return
        if not self._artifacts_deletable():
            self._manager_error = self.tr(
                "These results can't be deleted right now. Select the source again to refresh it."
            )
            self.managerChanged.emit()
            return
        self._manager_error = ""
        self.delete_artifacts_requested.emit(
            self._manager_recording_id,
            self._manager_source_id,
            ids,
            str(_val(self._manager_inventory, "confirmation_token", "") or ""),
        )

    @Slot()
    def deleteManagedSource(self) -> None:
        row = self._source_row(self._manager_source_id)
        if row is None or not row["deletable"] or self._manager_busy:
            return
        self.delete_sources_requested.emit(self._manager_recording_id, [row["sourceId"]], True)

    @Slot(bool)
    def setManagerShowDrafts(self, show: bool) -> None:
        flag = bool(show)
        if flag == self._manager_show_drafts:
            return
        self._manager_show_drafts = flag
        self._rebuild_lineage_graph()
        self.managerChanged.emit()

    @Slot()
    def loadNextLineageSource(self) -> None:
        if not self._manager_open or self._manager_loading or self._manager_busy:
            return
        if self._manager_lineage_fetching_source:
            return
        if self._manager_silent_refresh and not self._manager_silent_preview_seen:
            return
        target_map = (
            self._manager_pending_inventories
            if self._manager_silent_refresh
            else self._manager_inventories_by_source
        )
        for sid in self._lineage_source_ids():
            if sid not in target_map:
                self._manager_lineage_fetching_source = sid
                self._manager_loading = not self._manager_silent_refresh
                self.managerChanged.emit()
                self.source_artifact_inventory_requested.emit(self._manager_recording_id, sid)
                return

    @Slot(str)
    def deleteLineageNode(self, node_id: str) -> None:
        if self._manager_busy or self._manager_loading or not self._manager_open:
            return
        target = str(node_id or "")
        by_id = {n["id"]: n for n in self._manager_lineage_nodes}
        node = by_id.get(target)
        if node is None or not node["deletable"]:
            return

        # Collect node and all descendant items for topological delete & optimistic UI removal.
        children_by_parent: dict[str, list[dict[str, Any]]] = {}
        for item in self._manager_lineage_nodes:
            children_by_parent.setdefault(str(item.get("parentId") or ""), []).append(item)

        subtree: list[dict[str, Any]] = []
        queue = [node]
        seen = set()
        while queue:
            cur = queue.pop(0)
            if cur["id"] in seen:
                continue
            seen.add(cur["id"])
            subtree.append(cur)
            queue.extend(children_by_parent.get(cur["id"], []))

        removed_ids = {item["id"] for item in subtree}

        if node["nodeKind"] == "source":
            had_err = bool(self._manager_error)
            self._manager_error = ""
            self._begin_silent_refresh()
            self._set_lineage_graph(
                [item for item in self._manager_lineage_nodes if item["id"] not in removed_ids],
                [
                    edge
                    for edge in self._manager_lineage_edges
                    if edge["fromId"] not in removed_ids and edge["toId"] not in removed_ids
                ],
            )
            if had_err:
                self.managerChanged.emit()
            self.delete_sources_requested.emit(self._manager_recording_id, [node["sourceId"]], True)
            return

        if node["nodeKind"] != "artifact":
            return

        sid = str(node["sourceId"])
        artifact_ids = [
            item["artifactId"]
            for item in reversed(subtree)
            if item["nodeKind"] == "artifact" and item["sourceId"] == sid and item["deletable"] and item["artifactId"]
        ]
        if not artifact_ids:
            return
        inv = self._manager_inventories_by_source.get(sid) or self._manager_inventory
        token = str(_val(inv, "confirmation_token", "") or "")
        if not token:
            self._manager_error = self.tr(
                "These results can't be deleted right now. Refresh the recording to reload."
            )
            self.managerChanged.emit()
            return
        had_err = bool(self._manager_error)
        self._manager_error = ""
        self._begin_silent_refresh()
        self._set_lineage_graph(
            [item for item in self._manager_lineage_nodes if item["id"] not in removed_ids],
            [
                edge
                for edge in self._manager_lineage_edges
                if edge["fromId"] not in removed_ids and edge["toId"] not in removed_ids
            ],
        )
        if had_err:
            self.managerChanged.emit()
        self.delete_artifacts_requested.emit(self._manager_recording_id, sid, artifact_ids, token)

    @Slot()
    def excludeManagedRecording(self) -> None:
        if not self.managerCanExcludeRecording:
            return
        token = str(_val(self._manager_preview, "confirmation_token", "") or "")
        if not token:
            return
        self._manager_error = ""
        self.delete_recording_requested.emit(self._manager_recording_id, token)
