"""Model-backed per-recording source table for Statistics Recipe."""

from __future__ import annotations

from dataclasses import replace
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal

from hmet_analyzer.application.dto.statistics import RecordingStatisticsSourceView
from hmet_analyzer.app.analysis_source_display import analysis_source_display_name


class StatisticsSourceTableModel(QAbstractTableModel):
    selection_changed = Signal()
    HEADERS = ("Recording", "Analysis Source", "Event Run", "AOI Mapping", "Epoch", "Video", "Status", "Action")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._sources: list[RecordingStatisticsSourceView] = []
        self._selected: set[str] = set()
        self._pinned_snapshots = {}

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._sources)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.HEADERS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if not index.isValid() or index.row() >= len(self._sources):
            return None
        source = self._sources[index.row()]
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
            return Qt.CheckState.Checked if source.recording_id in self._selected else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            event = source.event_candidates[-1].source_id if source.event_candidates else "Missing"
            aoi = source.aoi_mapping
            aoi_text = f"{aoi.status} · {aoi.mapping_lineage_revision_id}" if aoi else "Missing"
            epoch_v2 = getattr(source, "epoch_v2", None)
            epoch = (
                f"{epoch_v2.status} · {epoch_v2.revision_id}"
                if epoch_v2 is not None and getattr(epoch_v2, "revision_id", "")
                else "No V2 section revision"
            )
            active_source_id = str(
                getattr(source, "active_analysis_source_id", "original_scene")
                or "original_scene"
            )
            selected_source = next(
                (
                    candidate
                    for candidate in tuple(getattr(source, "analysis_sources", ()) or ())
                    if str(getattr(candidate, "source_id", "") or "") == active_source_id
                ),
                None,
            )
            analysis_source = analysis_source_display_name(
                selected_source,
                source_id=active_source_id,
                source_kind=getattr(source, "active_analysis_source_kind", "original_scene"),
                original_label="原始视频+原厂事件",
            )
            values = (
                source.recording_id,
                analysis_source,
                event,
                aoi_text,
                epoch,
                source.video_sha256[:12] or "Missing",
                self._status_text(source),
                "Review source details",
            )
            return values[index.column()]
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 5:
            return source.video_sha256 or "Video fingerprint unavailable"
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 6:
            return self._status_tooltip(source)
        return None

    @staticmethod
    def _status_text(source) -> str:
        """Readable inclusion state; the machine token stays in the tooltip."""

        status = str(getattr(source, "status", "") or "").upper()
        reason = str(getattr(source, "readiness_reason", "") or "").strip()
        if status == "READY":
            if not bool(getattr(source, "aoi_ready", True)):
                return "可纳入 · AOI 未就绪"
            return "可纳入"
        if reason:
            return reason
        return status or "不可纳入"

    @staticmethod
    def _status_tooltip(source) -> str:
        lines = [
            f"状态：{str(getattr(source, 'status', '') or '') or '未知'}",
            f"就绪代码：{str(getattr(source, 'readiness_code', '') or '—')}",
        ]
        reason = str(getattr(source, "readiness_reason", "") or "").strip()
        if reason:
            lines.append(f"原因：{reason}")
        if not bool(getattr(source, "aoi_ready", True)):
            lines.append("AOI mapping 尚未审核通过（仅影响 AOI 分项）")
        return "\n".join(lines)

    def flags(self, index):  # noqa: N802
        flags = super().flags(index)
        if index.isValid() and not self._source_is_selectable(self._sources[index.row()]):
            return flags & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable
        if index.isValid() and index.column() == 0:
            flags |= Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):  # noqa: N802
        if not index.isValid() or index.column() != 0 or role != Qt.ItemDataRole.CheckStateRole:
            return False
        source = self._sources[index.row()]
        if not self._source_is_selectable(source):
            return False
        recording_id = source.recording_id
        if value == Qt.CheckState.Checked.value:
            self._selected.add(recording_id)
        else:
            self._selected.discard(recording_id)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()
        return True

    def set_sources(self, sources: tuple[RecordingStatisticsSourceView, ...]) -> None:
        had_catalog = bool(self._sources)
        previously_selected = set(self._selected)
        self.beginResetModel()
        self._sources = list(sources)
        selectable_ids = {
            source.recording_id
            for source in self._sources
            if self._source_is_selectable(source)
        }
        # The first catalog load defaults to all READY recordings. On later
        # refreshes, retain the operator's current membership where those rows
        # remain selectable; newly READY rows are not silently added and rows
        # that became blocked are dropped.
        self._selected = (
            previously_selected & selectable_ids
            if had_catalog
            else selectable_ids
        )
        self._pinned_snapshots = {}
        self.endResetModel()
        self.selection_changed.emit()

    @staticmethod
    def _source_is_selectable(source: RecordingStatisticsSourceView) -> bool:
        """Use the adapter's READY contract as the single inclusion gate."""

        return str(getattr(source, "status", "") or "").upper() == "READY"

    def sources(self) -> tuple[RecordingStatisticsSourceView, ...]:
        return tuple(self._sources)

    def set_active_analysis_source(self, recording_id: str, source_id: str) -> bool:
        """Update only the live catalog selection, never a pinned snapshot."""
        target_row = next(
            (
                row
                for row, source in enumerate(self._sources)
                if source.recording_id == str(recording_id)
            ),
            -1,
        )
        if target_row < 0:
            return False
        source = self._sources[target_row]
        candidate = next(
            (
                item
                for item in tuple(getattr(source, "analysis_sources", ()) or ())
                if str(getattr(item, "source_id", "")) == str(source_id)
                and bool(getattr(item, "available", True))
            ),
            None,
        )
        if candidate is None:
            return False
        self._sources[target_row] = replace(
            source,
            active_analysis_source_id=str(source_id),
            active_analysis_source_kind=str(
                getattr(candidate, "kind", "original_scene") or "original_scene"
            ),
        )
        index = self.index(target_row, 1)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole])
        return True

    def selected_sources(self) -> tuple[RecordingStatisticsSourceView, ...]:
        return tuple(
            replace(source, default_snapshot=self._pinned_snapshots.get(source.recording_id, source.default_snapshot))
            for source in self._sources
            if source.recording_id in self._selected
        )

    def pin_source(
        self,
        recording_id: str,
        event_run_id: str,
        analysis_source_id: str | None = None,
    ) -> bool:
        source = next((item for item in self._sources if item.recording_id == recording_id), None)
        if source is None or source.default_snapshot is None:
            return False
        event = next((item for item in source.event_candidates if item.source_id == event_run_id), None)
        selected_analysis_source = next(
            (
                item
                for item in tuple(getattr(source, "analysis_sources", ()) or ())
                if str(getattr(item, "source_id", "")) == str(analysis_source_id or "")
            ),
            None,
        )
        if analysis_source_id and (
            selected_analysis_source is None
            or not bool(getattr(selected_analysis_source, "available", True))
        ):
            # Page9 must never pin a disabled/STALE Sync bundle merely because
            # a caller supplied its opaque ID.  The combo disables that row
            # visually; this model-level guard keeps the provenance contract
            # true for keyboard/programmatic actions as well.
            return False
        selected_source_id = str(
            analysis_source_id
            or getattr(source, "active_analysis_source_id", "original_scene")
            or "original_scene"
        )
        catalog_source_id = str(
            getattr(source, "active_analysis_source_id", "original_scene")
            or "original_scene"
        )
        same_catalog_source = selected_source_id == catalog_source_id
        snapshot = source.default_snapshot.model_copy(update={
            "event_run_id": event.source_id if event else event_run_id,
            "event_run_state": event.status if event else source.default_snapshot.event_run_state,
            "event_algorithm_hash": event.algorithm_hash if event else source.default_snapshot.event_algorithm_hash,
            # New snapshots never pin the former V1 single-label revision.
            # Keep the generic provenance fields for old recipes so they can
            # be rejected explicitly by StatisticsService.
            "epoch_revision_id": None,
            "epoch_revision_state": None,
            "epoch_video_sha256": None,
            "epoch_frame_index_base": 0,
            "epoch_v2_revision_id": source.default_snapshot.epoch_v2_revision_id if same_catalog_source else None,
            "epoch_v2_revision_status": source.default_snapshot.epoch_v2_revision_status if same_catalog_source else None,
            "epoch_design_revision_id": source.default_snapshot.epoch_design_revision_id if same_catalog_source else None,
            "video_sha256": (
                getattr(selected_analysis_source, "video_sha256", "")
                or source.video_sha256
            ),
            "total_frames": (
                getattr(selected_analysis_source, "total_frames", 0)
                or source.total_frames
            ),
            "frame_index_base": getattr(selected_analysis_source, "frame_index_base", source.frame_index_base),
            "analysis_source_id": selected_source_id,
            "analysis_source_kind": getattr(
                selected_analysis_source,
                "kind",
                getattr(source, "active_analysis_source_kind", "original_scene"),
            ),
            "analysis_source_status": getattr(
                selected_analysis_source,
                "status",
                getattr(source.default_snapshot, "analysis_source_status", "ORIGINAL_READY"),
            ),
            "analysis_source_manifest_sha256": getattr(
                selected_analysis_source,
                "manifest_sha256",
                getattr(source.default_snapshot, "analysis_source_manifest_sha256", None),
            ),
            "sync_transfer_run_id": getattr(
                selected_analysis_source,
                "transfer_run_id",
                getattr(source.default_snapshot, "sync_transfer_run_id", None),
            ),
            "sync_alignment_id": getattr(
                selected_analysis_source,
                "alignment_id",
                getattr(source.default_snapshot, "sync_alignment_id", None),
            ),
            "sync_event_projection_id": (
                getattr(selected_analysis_source, "event_projection_id", None)
                or f"event_projection:{getattr(selected_analysis_source, 'transfer_run_id', '')}"
                if selected_analysis_source is not None
                and str(getattr(selected_analysis_source, "kind", "")) == "synced_external"
                and getattr(selected_analysis_source, "transfer_run_id", None)
                else getattr(source.default_snapshot, "sync_event_projection_id", None)
            ),
        })
        self._pinned_snapshots[recording_id] = snapshot
        return True


