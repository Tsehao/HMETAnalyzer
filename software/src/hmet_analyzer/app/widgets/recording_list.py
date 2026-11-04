"""Reusable recording browser composition shared by analysis pages.

The list owns only display and selection state.  It does not instantiate a
page controller or inspect project files, which keeps the left navigation
consistent while allowing each analysis page to provide its own data source.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.analysis_source_display import (
    analysis_source_display_name,
    analysis_source_tooltip,
)
from hmet_analyzer.app.themes.analysis_light_theme import (
    prepare_translucent_popup_window,
    ANALYSIS_LIGHT_CARD,
    install_analysis_light_combo_popup_style,
)
from hmet_analyzer.app.themes.tokens import ControlSize
from hmet_analyzer.app.themes.page5_tokens import (
    PAGE5_RECORDING_ROW_MAX,
    PAGE5_RECORDING_ROW_MIN,
    PAGE5_RECORDINGS_WIDTH,
)
from hmet_analyzer.app.widgets.app_combo_box import AppComboBox
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler


@lru_cache(maxsize=1)
def _event_recording_browser_stylesheet() -> str:
    """One stylesheet for the three opted-in recording browsers."""
    return (Path(__file__).resolve().parents[1] / "themes" / "recording_browser.qss").read_text(encoding="utf-8")



class _RecordingSourceComboBox(AppComboBox):
    """Compact source combo whose detached popup follows the light Analysis theme.

    Qt reparents the popup container out of the selector's ancestor chain, so
    the ``#aoiVisualPage`` rules cannot reach it and the dark theme painted it
    black.  The popup and its list are named and styled directly, as the AOI
    Page6 source selector does; the helper is a no-op outside light pages.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, size=ControlSize.COMPACT)
        self.view().setObjectName("recordingAnalysisSourcePopupView")

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName("recordingAnalysisSourcePopup")
            prepare_translucent_popup_window(popup)
        super().showPopup()
        popup = self.view().window()
        if popup is None:
            return
        view = self.view()
        white = QColor(ANALYSIS_LIGHT_CARD)
        palette = view.palette()
        palette.setColor(QPalette.ColorRole.Window, white)
        palette.setColor(QPalette.ColorRole.Base, white)
        view.setPalette(palette)
        viewport = view.viewport()
        viewport.setPalette(palette)
        viewport.setAutoFillBackground(True)
        install_analysis_light_combo_popup_style(
            popup,
            view,
            preserve_golden_geometry=True,
        )


class RecordingAnalysisSourceSelector(QWidget):
    """Small source selector embedded below a recording card.

    The selector is deliberately a presentation-only widget.  It receives
    immutable source views from the application bootstrap and emits the
    selected source id; persistence and source resolution remain behind the
    ``AnalysisSourcePort`` boundary.  ``AppComboBox`` keeps the popup and
    disabled-item styling consistent with the rest of HMET Analyzer instead
    of falling back to the native PySide palette.
    """

    source_changed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        show_label: bool = True,
        combo: QComboBox | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("recordingAnalysisSourceSelector")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(5)
        self.label = QLabel("分析数据源")
        self.label.setObjectName("recordingAnalysisSourceLabel")
        self.label.setToolTip("选择后续 AOI、Epoch 与 Statistics 使用的数据源")
        self.label.setVisible(bool(show_label))
        layout.addWidget(self.label, 0)
        self.combo = combo if combo is not None else _RecordingSourceComboBox(self)
        if combo is None:
            self.combo.setObjectName("recordingAnalysisSourceCombo")
        self.combo.setToolTip("选择后续分析使用的 recording 数据源")
        self.combo.currentIndexChanged.connect(self._on_current_changed)
        layout.addWidget(self.combo, 1)
        self._sources: tuple[Any, ...] = ()
        self._updating = False

    @property
    def sources(self) -> tuple[Any, ...]:
        return self._sources

    @property
    def current_source_id(self) -> str:
        return str(self.combo.currentData() or "")

    def set_sources(self, sources: Sequence[Any] | None) -> None:
        self._sources = tuple(sources or ())
        previous = self.current_source_id
        self._updating = True
        self.combo.clear()
        selected_index = -1
        for source in self._sources:
            source_id = str(getattr(source, "source_id", "") or "").strip()
            if not source_id:
                continue
            text = self._display_text(source)
            self.combo.addItem(text, source_id)
            index = self.combo.count() - 1
            self.combo.setItemData(index, source_id, Qt.ItemDataRole.UserRole)
            self.combo.setItemData(
                index,
                analysis_source_tooltip(source),
                Qt.ItemDataRole.ToolTipRole,
            )
            available = bool(getattr(source, "available", True))
            if not available:
                # Keep unavailable sources visible for provenance/debugging,
                # but never let the user select an incomplete/failed bundle.
                item = self.combo.model().item(index)
                if item is not None:
                    item.setEnabled(False)
                reason = str(getattr(source, "unavailable_reason", "") or "").strip()
                if reason:
                    self.combo.setItemData(index, reason, Qt.ItemDataRole.ToolTipRole)
            # Do not let a stale persisted external source remain selected in
            # the card after the catalog has marked it unavailable.  The
            # service exposes the original source as the safe fallback, and
            # the card mirrors that fallback visually.
            if available and (
                source_id == previous or bool(getattr(source, "selected", False))
            ):
                selected_index = index
        if selected_index < 0 and self.combo.count():
            selected_index = 0
        if selected_index >= 0:
            self.combo.setCurrentIndex(selected_index)
        self.combo.setEnabled(self.combo.count() > 0)
        self._updating = False

    def set_current_source(self, source_id: str | None) -> None:
        target = str(source_id or "")
        index = self.combo.findData(target, Qt.ItemDataRole.UserRole)
        if index < 0 or not self._index_is_enabled(index):
            return
        self._updating = True
        self.combo.setCurrentIndex(index)
        self._updating = False

    def _index_is_enabled(self, index: int) -> bool:
        item = self.combo.model().item(index)
        return item is None or item.isEnabled()

    @staticmethod
    def _display_text(source: Any) -> str:
        kind = str(getattr(source, "kind", "") or "").strip()
        if kind == "synced_external":
            status = str(getattr(source, "status", "") or "").strip()
            if status == "SYNC_READY" or status == "READY":
                return analysis_source_display_name(
                    source,
                    original_label="原始视频+原厂事件",
                )
            return f"{analysis_source_display_name(source)} · 不可用"
        return analysis_source_display_name(
            source,
            original_label="原始视频+原厂事件",
        )

    def _on_current_changed(self, index: int) -> None:
        if self._updating:
            return
        if not self._index_is_enabled(index):
            # ``QComboBox.setCurrentIndex`` can bypass the view's disabled
            # item guard.  Keep the widget's public state safe as well as the
            # popup interaction: fall back to the first available source.
            fallback = next(
                (
                    candidate
                    for candidate in range(self.combo.count())
                    if self._index_is_enabled(candidate)
                ),
                -1,
            )
            if fallback >= 0:
                self._updating = True
                self.combo.setCurrentIndex(fallback)
                self._updating = False
            return
        source_id = self.current_source_id
        if source_id:
            self.source_changed.emit(source_id)


class RecordingRow(QFrame):
    """Compact recording row matching the Golden Page left browser.

    Epoch pages may add a third, compact status line below the recording
    metadata.  The status is deliberately kept inside the shared row so the
    recording browser remains the single source of truth for selection and
    page geometry across analysis workspaces.
    """

    HEIGHT = 58
    SOURCE_HEIGHT = 94

    analysis_source_changed = Signal(str)

    def __init__(
        self,
        display_label: str,
        meta: str,
        ready: bool = True,
        mapping_available: bool = False,
        parent: QWidget | None = None,
        analysis_sources: Sequence[Any] | None = None,
        panel_mode: str = "event",
        epoch_labeled: bool = False,
        golden_geometry: bool = False,
        meta_tooltip: str | None = None,
        event_style: bool = False,
    ) -> None:
        super().__init__(parent)
        self._event_style = bool(event_style)
        is_aoi_mode = panel_mode in ("aoi", "aoi_review", "epoch") and not self._event_style
        self.setObjectName("aoiPage6RecordingRow" if is_aoi_mode else "eventPage5RecordingRow")
        # Dynamic property consumed by QSS to scope review-state colors to the
        # AOI Review surface only; AOI Define rows keep the eventPage5 look.
        self.setProperty("panelMode", str(panel_mode or "default"))
        self.mapping_available = bool(mapping_available)
        self.review_available = bool(mapping_available if panel_mode == "aoi_review" else ready)
        self.setProperty("mappingAvailable", self.mapping_available)
        self.setProperty("reviewAvailable", self.review_available)
        self._golden_geometry = bool(golden_geometry)
        self.setProperty("goldenGeometry", self._golden_geometry)
        self._raw_title = str(display_label or "")
        self._raw_meta = str(meta or "")
        self._meta_tooltip = str(meta_tooltip if meta_tooltip is not None else meta or "")
        sources = tuple(analysis_sources or ())
        self._has_analysis_source_selector = bool(sources)
        self.setFixedHeight(self.SOURCE_HEIGHT if self._has_analysis_source_selector else self.HEIGHT)
        if self._golden_geometry:
            self.setObjectName("eventPage5RecordingRowHost" if self._event_style else "aoiPage6RecordingRowHost")
            host_layout = QVBoxLayout(self)
            host_layout.setContentsMargins(0, 2 if self._event_style else 5, 0, 2 if self._event_style else 5)
            host_layout.setSpacing(0)
            self.card = QFrame(self)
            self.card.setObjectName("eventPage5RecordingRow" if self._event_style else "aoiPage6RecordingRow")
            self.card.setProperty("goldenGeometry", True)
            self.card.setProperty("panelMode", str(panel_mode or "default"))
            self.card.setProperty("mappingAvailable", self.mapping_available)
            self.card.setProperty("reviewAvailable", self.review_available)
            host_layout.addWidget(self.card)
            layout = QHBoxLayout(self.card)
            # The shared Event browser needs room for 14/12 px text even
            # in a 44 px slot. Review rows keep the legacy card height but
            # carry a QSS border, so their 14/11 px text only fits without
            # an extra card margin.
            vertical_text_margin = 0 if is_aoi_mode else (1 if self._event_style else 4)
            layout.setContentsMargins(8, vertical_text_margin, 4, vertical_text_margin)
            layout.setSpacing(4)
            copy_spacing = 0
        else:
            self.card = self
            layout = QHBoxLayout(self)
            layout.setContentsMargins(10, 7, 5, 7)
            layout.setSpacing(4)
            copy_spacing = 1
        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(copy_spacing)
        self.title = QLabel(display_label)
        self.title.setObjectName("aoiPage6RecordingId" if is_aoi_mode else "eventPage5RecordingId")
        self.title.setProperty("mappingAvailable", self.mapping_available)
        self.title.setProperty("reviewAvailable", self.review_available)
        self.subtitle = QLabel(meta)
        self.subtitle.setObjectName("aoiPage6RecordingMeta" if is_aoi_mode else "eventPage5RecordingMeta")
        self.subtitle.setProperty("mappingAvailable", self.mapping_available)
        self.subtitle.setProperty("reviewAvailable", self.review_available)
        self.subtitle.setToolTip(self._meta_tooltip)
        if self._golden_geometry:
            for label in (self.title, self.subtitle):
                label.setMinimumWidth(0)
                label.setSizePolicy(
                    QSizePolicy.Policy.Ignored,
                    QSizePolicy.Policy.Preferred,
                )
            self.title.setToolTip(self._raw_title)
            self.subtitle.setToolTip(self._meta_tooltip)
        self.epoch_status = None
        if panel_mode == "epoch":
            compact_epoch_status = bool(self._golden_geometry)
            self.epoch_status = QLabel(
                "已标签" if compact_epoch_status else "已有 Epoch Label"
            )
            self.epoch_status.setObjectName("epochRecordingLabelStatus")
            self.epoch_status.setProperty("epochLabeled", bool(epoch_labeled))
            self.epoch_status.setToolTip("此 recording 已保存至少一个 Epoch Label 区间")
            if compact_epoch_status:
                self.epoch_status.setAccessibleName("已有 Epoch Label")
                self.epoch_status.setAccessibleDescription(
                    "此 recording 已保存至少一个 Epoch Label 区间"
                )
        if panel_mode == "epoch" and self._golden_geometry:
            # Preserve saved-Label state without squeezing in a third row.
            title_row = QWidget(self.card)
            title_row.setObjectName("epochRecordingTitleRow")
            title_row_layout = QHBoxLayout(title_row)
            title_row_layout.setContentsMargins(0, 0, 0, 0)
            title_row_layout.setSpacing(4)
            title_row_layout.addWidget(self.title, 1)
            title_row_layout.addWidget(self.epoch_status, 0)
            copy.addWidget(title_row)
            copy.addWidget(self.subtitle)
            self.epoch_title_row = title_row
        else:
            copy.addWidget(self.title)
            copy.addWidget(self.subtitle)
            if self.epoch_status is not None:
                copy.addWidget(self.epoch_status)
            self.epoch_title_row = None
        layout.addLayout(copy, 1)
        if sources:
            selector = RecordingAnalysisSourceSelector(self)
            selector.set_sources(sources)
            selector.source_changed.connect(self.analysis_source_changed)
            layout.addWidget(selector, 0)
            self.analysis_source_selector = selector
        else:
            self.analysis_source_selector = None
        self._card = self.card
        self.set_epoch_labeled(epoch_labeled)
        self._apply_golden_label_elision()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._apply_golden_label_elision()

    def _apply_golden_label_elision(self) -> None:
        """Keep compact rows inside the 172 px rail while retaining full text."""
        if not self._golden_geometry or not hasattr(self, "title"):
            return
        self.setAccessibleName(self._raw_title)
        self.setAccessibleDescription(self._raw_meta)
        for label, raw in (
            (self.title, self._raw_title),
            (self.subtitle, self._raw_meta),
        ):
            label.setToolTip(
                self._meta_tooltip if label is self.subtitle else raw
            )
            label.setAccessibleName(raw)
            available = label.contentsRect().width()
            if available <= 0:
                label.setText(raw)
                continue
            elided = QFontMetrics(label.font()).elidedText(
                raw,
                Qt.TextElideMode.ElideMiddle if self._event_style and label is self.title else Qt.TextElideMode.ElideRight,
                available,
            )
            if label.text() != elided:
                label.setText(elided)

    def update_data(
        self,
        display_label: str,
        meta: str,
        ready: bool = True,
        mapping_available: bool = False,
        analysis_sources: Sequence[Any] | None = None,
        epoch_labeled: bool = False,
        meta_tooltip: str | None = None,
    ) -> None:
        self._raw_title = str(display_label or "")
        self._raw_meta = str(meta or "")
        self._meta_tooltip = str(meta_tooltip if meta_tooltip is not None else meta or "")
        if self._golden_geometry:
            self._apply_golden_label_elision()
        else:
            if self.title.text() != display_label:
                self.title.setText(display_label)
            if self.subtitle.text() != meta:
                self.subtitle.setText(meta)
            self.subtitle.setToolTip(self._meta_tooltip)
        self.mapping_available = bool(mapping_available)
        self.review_available = bool(mapping_available if self.property("panelMode") == "aoi_review" else ready)
        self.setProperty("mappingAvailable", self.mapping_available)
        self.setProperty("reviewAvailable", self.review_available)
        self.title.setProperty("mappingAvailable", self.mapping_available)
        self.title.setProperty("reviewAvailable", self.review_available)
        self.subtitle.setProperty("mappingAvailable", self.mapping_available)
        self.subtitle.setProperty("reviewAvailable", self.review_available)
        self.card.setProperty("mappingAvailable", self.mapping_available)
        self.card.setProperty("reviewAvailable", self.review_available)
        sources = tuple(analysis_sources or ())
        if self.analysis_source_selector is not None and sources:
            self.analysis_source_selector.set_sources(sources)
        self.set_epoch_labeled(epoch_labeled)

    def set_epoch_labeled(self, labeled: bool) -> None:
        """Show the saved-Epoch marker only on the Epoch labeling surface."""
        value = bool(labeled)
        is_epoch_row = str(self.property("panelMode") or "") == "epoch"
        if self.epoch_status is None:
            return
        self.epoch_status.setProperty("epochLabeled", value)
        self.epoch_status.setVisible(is_epoch_row and value)
        if self._golden_geometry and self.epoch_title_row is not None:
            self.epoch_title_row.updateGeometry()
            card_layout = self.card.layout()
            if card_layout is not None:
                card_layout.activate()
            self._apply_golden_label_elision()
        style = self.epoch_status.style()
        style.unpolish(self.epoch_status)
        style.polish(self.epoch_status)
        self.epoch_status.update()

    def set_active(self, active: bool) -> None:
        value = bool(active)
        self.setProperty("activeRow", value)
        self.card.setProperty("activeRow", value)
        for child in self.findChildren(QLabel):
            child.setProperty("activeRow", value)
            child.style().unpolish(child)
            child.style().polish(child)
            child.update()
        style = self.card.style()
        style.unpolish(self.card)
        style.polish(self.card)
        self.card.update()
        self.update()


class EventRecordingRow(RecordingRow):
    """Event browser row shared by Event Detection, AOI Define and Epoch."""

    def __init__(self, display_label: str, meta: str, ready: bool = True,
                 mapping_available: bool = False, parent: QWidget | None = None,
                 **kwargs: Any) -> None:
        kwargs["golden_geometry"] = True
        kwargs["event_style"] = True
        super().__init__(
            display_label, meta, ready, mapping_available, parent=parent, **kwargs,
        )



class RecordingListPanel(QFrame):
    """Searchable, selectable recording list matching the Golden Page standard."""

    RECORDINGS_PER_PAGE = 10

    recording_selected = Signal(str)
    analysis_source_changed = Signal(str, str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        show_analysis_source_selector: bool = False,
        panel_mode: str = "default",
        enable_shadow: bool = True,
        golden_geometry: bool = False,
        event_style: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5RecordingsCard")
        self._event_style = bool(event_style)
        self.setProperty("recordingBrowserStyle", "event" if self._event_style else "")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self._golden_geometry = bool(golden_geometry)
        self.setFixedWidth(PAGE5_RECORDINGS_WIDTH if self._golden_geometry else 220)
        self.setFixedHeight(770)
        self._enable_shadow = bool(enable_shadow)
        if self._enable_shadow:
            self._apply_shadow(self)
        self._panel_mode = str(panel_mode)
        self._recordings: tuple[Any, ...] = ()
        self._analysis_sources_by_recording: dict[str, tuple[Any, ...]] = {}
        self._gaze_availability_by_recording: dict[str, bool] = {}
        self._mapping_runs_by_recording: dict[str, tuple[Any, ...]] = {}
        self._epoch_label_status_by_recording: dict[str, bool] = {}
        # Review receives the persisted mapping registry asynchronously.  Do
        # not treat the initial empty registry as authoritative, otherwise a
        # freshly opened Review page would briefly look like it has no rows.
        self._mapping_status_loaded = False
        self._external_videos_by_recording: dict[str, bool] = {}
        self._show_analysis_source_selector = bool(show_analysis_source_selector)
        self._selected_recording_id = ""
        self._current_page = 0
        self._last_row_height: int | None = None
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._update_rows_after_resize,
        )
        self._build_ui()
        if self._event_style:
            self.setStyleSheet(_event_recording_browser_stylesheet())

    @staticmethod
    def _apply_shadow(widget: QWidget) -> None:
        shadow = QGraphicsDropShadowEffect(widget)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(15, 23, 42, 10))
        widget.setGraphicsEffect(shadow)

    def set_analysis_sources_by_recording(
        self, sources_by_recording: Mapping[str, Sequence[Any]] | None
    ) -> None:
        """Apply source catalog views to rows on pages after Sync."""
        self._analysis_sources_by_recording = {
            str(recording_id): tuple(sources or ())
            for recording_id, sources in (sources_by_recording or {}).items()
            if str(recording_id).strip()
        }
        if self._show_analysis_source_selector and self._recordings:
            self._render_page()

    def set_gaze_availability_by_recording(
        self, availability_by_recording: Mapping[str, bool] | None
    ) -> None:
        """Apply explicit gaze-data availability to Sync recording rows."""
        availability = {
            str(recording_id).strip(): bool(available)
            for recording_id, available in (availability_by_recording or {}).items()
            if str(recording_id).strip()
        }
        if self._recordings:
            current_ids = {self._recording_id(item) for item in self._recordings}
            availability = {
                recording_id: value
                for recording_id, value in availability.items()
                if recording_id in current_ids
            }
        self._gaze_availability_by_recording = availability
        if self._recordings:
            self._render_page()

    def set_mapping_runs_by_recording(
        self, mapping_runs: Mapping[str, Sequence[Any]] | None
    ) -> None:
        """Apply mapping run states to rows for AOI/Review workspaces."""
        self._mapping_runs_by_recording = {
            str(k): tuple(v or ())
            for k, v in (mapping_runs or {}).items()
            if str(k).strip()
        }
        if self._recordings:
            self._render_page()

    def set_mapping_status_loaded(self, loaded: bool) -> None:
        """Mark the Review mapping registry as authoritative and rerender."""
        self._mapping_status_loaded = bool(loaded)
        if self._recordings:
            self._render_page()

    def set_epoch_label_status(self, recording_id: str, labeled: bool) -> None:
        """Update one recording's saved Epoch Label marker."""
        key = str(recording_id or "").strip()
        if not key:
            return
        self._epoch_label_status_by_recording[key] = bool(labeled)
        if self._recordings:
            self._render_page()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10 if self._golden_geometry else 12, 12,
                                  10 if self._golden_geometry else 12, 12)
        layout.setSpacing(8)

        self.visual_recordings_title = QLabel("记录列表")
        self.visual_recordings_title.setObjectName("eventPage5SectionTitle")
        self.visual_recordings_title.setFixedHeight(22 if self._golden_geometry else 20)
        layout.addWidget(self.visual_recordings_title)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("eventPage5RecordingList")
        self.list_widget.setFrameShape(QFrame.Shape.NoFrame)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        layout.addWidget(self.list_widget, 1)

        pager = QWidget()
        pager.setObjectName("eventPage5RecordingPager")
        pager.setFixedHeight(28)
        pager_layout = QHBoxLayout(pager)
        pager_layout.setContentsMargins(0, 0, 0, 0)
        pager_layout.setSpacing(6)
        self.page_label = QLabel("1 / 1")
        self.page_label.setObjectName("eventPage5RecordingPagerLabel")
        pager_layout.addWidget(self.page_label)
        pager_layout.addStretch(1)

        self.prev_btn = QToolButton()
        self.prev_btn.setObjectName("eventPage5RecordingPagerButton")
        self.prev_btn.setText("‹")
        self.prev_btn.setToolTip("上一页 Recording")
        self.prev_btn.setFixedSize(28, 28)
        self.prev_btn.clicked.connect(lambda: self._change_page(-1))
        pager_layout.addWidget(self.prev_btn)

        self.next_btn = QToolButton()
        self.next_btn.setObjectName("eventPage5RecordingPagerButton")
        self.next_btn.setText("›")
        self.next_btn.setToolTip("下一页 Recording")
        self.next_btn.setFixedSize(28, 28)
        self.next_btn.clicked.connect(lambda: self._change_page(1))
        pager_layout.addWidget(self.next_btn)
        layout.addWidget(pager)

        self.card = self
        self.footer = self.page_label
        # Keep a dummy search widget to avoid breaking caller attribute access
        self.search = QLineEdit()
        self.search.hide()

    @staticmethod
    def _display_label(recording: Any) -> str:
        if isinstance(recording, str):
            return recording
        for attribute in ("subject_id", "display_label", "file_name", "recording_id"):
            value = str(getattr(recording, attribute, "") or "").strip()
            if value:
                return value
        return "—"

    @staticmethod
    def _recording_id(recording: Any) -> str:
        if isinstance(recording, str):
            return recording
        return str(getattr(recording, "recording_id", "") or "")

    def set_panel_mode(self, mode: str) -> None:
        """Update panel display mode and rerender rows."""
        self._panel_mode = str(mode or "event")
        if self._recordings:
            self._render_page()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_update_scheduler.request()

    def _update_rows_after_resize(self) -> None:
        self._resize_visible_rows(self.height())

    def set_external_videos_by_recording(
        self, external_videos: Mapping[str, bool] | None
    ) -> None:
        """Apply external video availability states to rows for Sync workspace."""
        self._external_videos_by_recording = {
            str(k): bool(v)
            for k, v in (external_videos or {}).items()
            if str(k).strip()
        }
        if self._recordings:
            self._render_page()

    def set_external_video_available(
        self, recording_id: str, available: bool
    ) -> None:
        """Update single recording external video availability."""
        self._external_videos_by_recording[str(recording_id)] = bool(available)
        if self._recordings:
            self._render_page()

    def set_mapping_available(
        self, recording_id: str, available: bool
    ) -> None:
        """Update single recording mapping availability."""
        self._mapping_runs_by_recording[str(recording_id)] = ("completed",) if available else ()
        if self._recordings:
            self._render_page()

    def set_sync_statuses(
        self, statuses: Mapping[str, Mapping[str, bool]] | None
    ) -> None:
        """Bulk update sync and external video statuses from fast scan."""
        for recording_id, stat in (statuses or {}).items():
            rid = str(recording_id).strip()
            if not rid:
                continue
            if "has_external" in stat or "has_external_video" in stat:
                has_ext = bool(stat.get("has_external", stat.get("has_external_video", False)))
                self._external_videos_by_recording[rid] = has_ext
            if "has_mapping" in stat or "mapping_available" in stat:
                has_map = bool(stat.get("has_mapping", stat.get("mapping_available", False)))
                self._mapping_runs_by_recording[rid] = ("completed",) if has_map else ()
        if self._recordings:
            self._render_page()

    def _meta(self, recording: Any, ready: bool) -> tuple[str, bool]:
        mapping, is_synced, has_external, gaze_available = self._recording_meta_state(
            recording
        )
        if self._panel_mode == "sync" and self._golden_geometry:
            return f"外部视频: {'有' if has_external else '无'}", mapping
        recording_id = self._recording_id(recording)
        if not ready:
            return "视频不可用 · 无法预览", mapping
        if self._panel_mode == "sync":
            sync_text = "已完成" if (is_synced or mapping) else "未处理"
            ext_text = "有" if has_external else "无"
            return f"同步处理: {sync_text} · 外部视频: {ext_text}", mapping
        if self._panel_mode == "aoi_review":
            return f"Mapping: {'已完成' if mapping else '未完成'} · {'Action' if is_synced else 'Scene'}", mapping
        if self._panel_mode == "aoi" and mapping:
            return f"Mapping: 已完成 · {'Action' if is_synced else 'Scene'}", mapping
        if is_synced:
            return "已同步 · 外部 Action 视角", mapping
        return f"未同步 · 眼动视野 ({'有注视' if gaze_available else '无注视'})", mapping

    def _recording_meta_state(self, recording: Any) -> tuple[bool, bool, bool, bool]:
        """Return mapping, sync, external-video, and gaze availability facts."""
        recording_id = self._recording_id(recording)
        mapping = bool(
            self._mapping_runs_by_recording.get(recording_id)
            or getattr(recording, "mapping_available", False)
        )
        sources = self._analysis_sources_by_recording.get(recording_id, ())
        is_synced = any(
            getattr(source, "kind", "") == "synced_external"
            and getattr(source, "available", False)
            for source in sources
        ) or bool(getattr(recording, "is_synced", False))
        has_external = bool(
            self._external_videos_by_recording.get(
                recording_id, getattr(recording, "has_external_video", False)
            )
        )
        gaze_available = bool(
            self._gaze_availability_by_recording.get(
                recording_id,
                getattr(
                    recording,
                    "gaze_available",
                    getattr(recording, "event_run_available", False),
                ),
            )
        )
        return mapping, is_synced, has_external, gaze_available

    def _meta_tooltip(self, recording: Any, visible_meta: str) -> str:
        """Keep detailed Sync status available alongside external video metadata."""
        if self._panel_mode != "sync" or not self._golden_geometry:
            return visible_meta
        mapping, is_synced, has_external, _ = self._recording_meta_state(recording)
        sync_text = "已完成" if (is_synced or mapping) else "未处理"
        external_text = "有" if has_external else "无"
        return (
            f"{visible_meta}\n"
            f"同步处理: {sync_text} · 外部视频: {external_text}"
        )

    def resize_to_height(self, height: int) -> None:
        """Dynamically fit the card into the real viewport height."""
        target_height = max(1, int(height)) if self._golden_geometry else max(500, height)
        if self.height() != target_height:
            self.setFixedHeight(target_height)
        self._resize_visible_rows(target_height)

    def _resize_visible_rows(self, target_height: int | None = None) -> None:
        if not hasattr(self, "list_widget"):
            return
        row_height = self._recording_row_height(target_height)
        if self._last_row_height == row_height:
            return
        self._last_row_height = row_height
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            row = self.list_widget.itemWidget(item)
            if item.sizeHint().height() != row_height:
                item.setSizeHint(QSize(0, row_height))
            if isinstance(row, RecordingRow) and row.height() != row_height:
                row.setFixedHeight(row_height)
        self.list_widget.doItemsLayout()

    def _recording_row_height(self, card_height: int | None = None) -> int:
        if card_height is None or card_height <= 100:
            card_height = self.height() if self.height() > 100 else 740
        if self._golden_geometry:
            title_height = (
                self.visual_recordings_title.height()
                if self.visual_recordings_title.height() > 0
                else 22
            )
            computed = (
                card_height - 24 - title_height - 16 - 28 - 2
            ) // self.RECORDINGS_PER_PAGE
            return min(
                PAGE5_RECORDING_ROW_MAX,
                max(PAGE5_RECORDING_ROW_MIN, computed),
            )
        title_height = getattr(self, "visual_recordings_title", None)
        title_height = title_height.height() if (title_height is not None and title_height.height() > 0) else 20
        layout_gaps = 16 if title_height else 8
        return max(
            58,
            (card_height - 24 - title_height - layout_gaps - 28 - 2)
            // self.RECORDINGS_PER_PAGE,
        )

    def _change_page(self, delta: int) -> None:
        visible_recordings = self._visible_recordings()
        total_pages = max(1, (len(visible_recordings) + self.RECORDINGS_PER_PAGE - 1) // self.RECORDINGS_PER_PAGE)
        new_page = max(0, min(self._current_page + delta, total_pages - 1))
        if new_page != self._current_page:
            self._current_page = new_page
            self._render_page()

    def _render_page(self) -> None:
        visible_recordings = self._visible_recordings()
        total_pages = max(1, (len(visible_recordings) + self.RECORDINGS_PER_PAGE - 1) // self.RECORDINGS_PER_PAGE)
        self._current_page = max(0, min(self._current_page, total_pages - 1))
        self.page_label.setText(f"{self._current_page + 1} / {total_pages}")
        show_pager = total_pages > 1
        self.prev_btn.setVisible(show_pager)
        self.next_btn.setVisible(show_pager)
        self.prev_btn.setEnabled(self._current_page > 0)
        self.next_btn.setEnabled(self._current_page < total_pages - 1)
        start = self._current_page * self.RECORDINGS_PER_PAGE
        page_items = visible_recordings[start : start + self.RECORDINGS_PER_PAGE]
        self.list_widget.blockSignals(True)
        row_height = self._recording_row_height()
        valid_items: list[Any] = [r for r in page_items if self._recording_id(r)]
        target_count = len(valid_items)
        row_type = EventRecordingRow if self._event_style else RecordingRow

        # 1. Update existing items or add new ones
        for i, recording in enumerate(valid_items):
            recording_id = self._recording_id(recording)
            label = self._display_label(recording)
            ready = bool(getattr(recording, "video_available", True))
            meta, mapping = self._meta(recording, ready)
            meta_tooltip = self._meta_tooltip(recording, meta)
            epoch_labeled = bool(
                self._epoch_label_status_by_recording.get(recording_id, False)
            )
            sources = (
                self._analysis_sources_by_recording.get(recording_id, ())
                if self._show_analysis_source_selector
                else ()
            )
            item_height = (
                RecordingRow.SOURCE_HEIGHT
                if sources
                else row_height
            )
            tooltip = f"{label} · {recording_id}"

            if i < self.list_widget.count():
                item = self.list_widget.item(i)
                item.setText(label)
                item.setData(Qt.ItemDataRole.UserRole, recording_id)
                item.setToolTip(tooltip)
                item.setSizeHint(QSize(0, item_height))
                if self._panel_mode == "aoi_review" and not mapping:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
                else:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                row = self.list_widget.itemWidget(item)
                if isinstance(row, RecordingRow):
                    row.setFixedHeight(item_height)
                    row.update_data(
                        label,
                        meta,
                        ready=ready,
                        mapping_available=mapping,
                        analysis_sources=sources,
                        epoch_labeled=epoch_labeled,
                        meta_tooltip=meta_tooltip,
                    )
                else:
                    row = row_type(
                        label,
                        meta,
                        ready,
                        mapping,
                        analysis_sources=sources,
                        panel_mode=self._panel_mode,
                        epoch_labeled=epoch_labeled,
                        golden_geometry=self._golden_geometry,
                        meta_tooltip=meta_tooltip,
                        event_style=self._event_style,
                    )
                    row.setFixedHeight(item_height)
                    row.analysis_source_changed.connect(
                        lambda source_id, rid=recording_id: self._on_analysis_source_changed(
                            rid, source_id
                        )
                    )
                    self.list_widget.setItemWidget(item, row)
            else:
                item = QListWidgetItem(label, self.list_widget)
                item.setData(Qt.ItemDataRole.UserRole, recording_id)
                item.setToolTip(tooltip)
                item.setSizeHint(QSize(0, item_height))
                if self._panel_mode == "aoi_review" and not mapping:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
                row = row_type(
                    label,
                    meta,
                    ready,
                    mapping,
                    analysis_sources=sources,
                    panel_mode=self._panel_mode,
                    epoch_labeled=epoch_labeled,
                    golden_geometry=self._golden_geometry,
                    meta_tooltip=meta_tooltip,
                    event_style=self._event_style,
                )
                row.setFixedHeight(item_height)
                row.analysis_source_changed.connect(
                    lambda source_id, rid=recording_id: self._on_analysis_source_changed(
                        rid, source_id
                    )
                )
                self.list_widget.setItemWidget(item, row)

            if self._event_style or (self._panel_mode == "sync" and self._golden_geometry):
                # The Golden row widget paints the visible title and metadata.
                # Keep QListWidgetItem text and UserRole for accessibility and
                # selection, but make its fallback delegate copy transparent.
                item.setForeground(QColor(0, 0, 0, 0))

        # 2. Trim excess items from the end
        while self.list_widget.count() > target_count:
            last_idx = self.list_widget.count() - 1
            last_item = self.list_widget.item(last_idx)
            self.list_widget.removeItemWidget(last_item)
            taken = self.list_widget.takeItem(last_idx)
            del taken

        selected = self._selected_recording_id
        selected_row = next(
            (
                index
                for index in range(self.list_widget.count())
                if str(self.list_widget.item(index).data(Qt.ItemDataRole.UserRole) or "") == selected
            ),
            -1,
        )
        if selected_row >= 0:
            self.list_widget.setCurrentRow(selected_row)
        elif self.list_widget.count():
            self.list_widget.setCurrentRow(0)
            self._selected_recording_id = str(self.list_widget.item(0).data(Qt.ItemDataRole.UserRole) or "")
        elif (
            self._panel_mode == "aoi_review"
            and self._mapping_status_loaded
        ):
            self._selected_recording_id = ""
        self.list_widget.blockSignals(False)
        self._refresh_active_row()

    def _visible_recordings(self) -> tuple[Any, ...]:
        """Return the rows allowed by the authoritative Review snapshot."""
        if self._panel_mode != "aoi_review" or not self._mapping_status_loaded:
            return self._recordings
        return tuple(
            recording
            for recording in self._recordings
            if self._mapping_runs_by_recording.get(self._recording_id(recording))
        )

    def set_recordings(self, recordings: Sequence[Any]) -> None:
        self._recordings = tuple(recordings)
        if self._gaze_availability_by_recording:
            current_recording_ids = {
                self._recording_id(recording) for recording in self._recordings
            }
            self._gaze_availability_by_recording = {
                recording_id: available
                for recording_id, available in self._gaze_availability_by_recording.items()
                if recording_id in current_recording_ids
            }
        if not self._selected_recording_id and self._recordings:
            self._selected_recording_id = self._recording_id(self._recordings[0])
        elif self._selected_recording_id:
            # Check if selected is in recordings, find its page
            for index, recording in enumerate(self._visible_recordings()):
                if self._recording_id(recording) == self._selected_recording_id:
                    self._current_page = index // self.RECORDINGS_PER_PAGE
                    break
        self._render_page()

    def current_recording_id(self) -> str:
        return self._selected_recording_id

    def set_current_recording(self, recording_id: str | None) -> None:
        target = str(recording_id or "")
        if not target:
            return
        self._selected_recording_id = target
        visible_recordings = self._visible_recordings()
        for index, recording in enumerate(visible_recordings):
            if self._recording_id(recording) == target:
                page = index // self.RECORDINGS_PER_PAGE
                if page != self._current_page:
                    self._current_page = page
                    self._render_page()
                    return
                break
        self.list_widget.blockSignals(True)
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            if str(item.data(Qt.ItemDataRole.UserRole) or "") == target:
                self.list_widget.setCurrentRow(index)
                break
        self.list_widget.blockSignals(False)
        self._refresh_active_row()

    def _on_row_changed(self, row: int) -> None:
        self._refresh_active_row()
        if row < 0 or row >= self.list_widget.count():
            return
        item = self.list_widget.item(row)
        if item is not None and not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if recording_id:
            self._selected_recording_id = recording_id
            self.recording_selected.emit(recording_id)

    def _on_analysis_source_changed(self, recording_id: str, source_id: str) -> None:
        self.analysis_source_changed.emit(str(recording_id), str(source_id))

    def _refresh_active_row(self) -> None:
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            row = self.list_widget.itemWidget(item)
            if isinstance(row, RecordingRow):
                row.set_active(index == self.list_widget.currentRow())
