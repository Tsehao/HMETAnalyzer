"""Recording group scope editor for AOI Library."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.analysis_source_display import (
    analysis_source_display_name,
    analysis_source_tooltip,
)
from hmet_analyzer.app.themes.analysis_light_theme import (
    prepare_translucent_popup_window,
    install_analysis_light_combo_popup_style,
    is_analysis_light_widget,
)
from hmet_analyzer.app.themes.tokens import ControlSize
from hmet_analyzer.app.widgets.app_combo_box import AppComboBox
from hmet_analyzer.app.widgets.recording_multi_select_dropdown import RecordingMultiSelectDropdown
from PySide6.QtCore import QCoreApplication


class _AoiScopeComboBox(AppComboBox):
    """Compact Golden Page combo used by the AOI mapping-scope dialog."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, size=ControlSize.COMPACT)
        self.setFixedHeight(32)
        self.setMinimumWidth(0)
        self.setMinimumContentsLength(0)
        self.setMaxVisibleItems(8)
        self.view().setObjectName("aoiScopePopupView")
        self.view().setProperty("analysisLightTheme", is_analysis_light_widget(self))
        self.view().setFrameShape(QFrame.Shape.NoFrame)
        self.view().setSpacing(2)

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName("aoiScopePopup")
            popup.setProperty("analysisLightTheme", is_analysis_light_widget(self))
            prepare_translucent_popup_window(popup)
        super().showPopup()
        popup = self.view().window()
        if popup is None:
            return
        popup.setProperty("analysisLightTheme", is_analysis_light_widget(self))
        install_analysis_light_combo_popup_style(popup, self.view())
        anchor = self.mapToGlobal(QPoint(0, self.height() + 4))
        screen = self.screen()
        if screen is None:
            popup.move(anchor)
            return
        available = screen.availableGeometry()
        x = max(available.left(), min(anchor.x(), available.right() - popup.width() + 1))
        y = anchor.y()
        if y + popup.height() > available.bottom() + 1:
            y = max(available.top(), self.mapToGlobal(QPoint(0, -popup.height() - 4)).y())
        popup.move(x, y)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_theme = is_analysis_light_widget(self)
        painter.setPen(QPen(QColor("#77756D" if light_theme else "#64748B"), 1.5))
        x = self.width() - 17
        y = self.height() // 2 - 2
        painter.drawLine(x, y, x + 4, y + 4)
        painter.drawLine(x + 4, y + 4, x + 8, y)


class AoiScopeDialog(QDialog):
    def __init__(
        self,
        recordings,
        selected_ids=(),
        scope_mode="ALL",
        parent: QWidget | None = None,
        analysis_sources=(),
        selected_source_id: str | None = None,
        color_hex: str = "#3B82F6",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aoiScopeDialog")
        self.setProperty("analysisLightTheme", is_analysis_light_widget(parent))
        self.setWindowTitle(QCoreApplication.translate("_AoiScopeComboBox", "Edit AOI mapping"))
        self.setMinimumSize(420, 260)
        self.resize(460, 310)
        self._recordings = tuple(recordings)

        # Source selector
        self.source_combo = _AoiScopeComboBox(self)
        self.source_combo.setObjectName("aoiScopeSourceCombo")
        self.source_combo.setMinimumWidth(260)
        self.source_combo.setToolTip(QCoreApplication.translate("_AoiScopeComboBox", "Select the data source this AOI group finally uses for mapping"))
        self._populate_sources(analysis_sources, selected_source_id)

        # Color editor
        self.color_edit = QLineEdit(color_hex or "#3B82F6")
        self.color_edit.setObjectName("aoiScopeColorEdit")
        self.color_preview = QPushButton()
        self.color_preview.setObjectName("aoiScopeColorPreview")
        self.color_preview.setFixedSize(28, 28)
        self.color_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_preview.setToolTip(QCoreApplication.translate("_AoiScopeComboBox", "Click to pick a colour"))
        self.color_preview.clicked.connect(self._pick_color)
        self.color_edit.textChanged.connect(self._update_color_preview)
        self._update_color_preview(color_hex)

        color_container = QWidget()
        color_layout = QHBoxLayout(color_container)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(8)
        color_layout.addWidget(self.color_preview)
        color_layout.addWidget(self.color_edit, 1)

        # Scope selector
        self.scope_combo = _AoiScopeComboBox(self)
        self.scope_combo.setObjectName("aoiScopeScopeCombo")
        self.scope_combo.addItem(QCoreApplication.translate("_AoiScopeComboBox", "All participants (every recording contains this AOI)"), "ALL")
        self.scope_combo.addItem(QCoreApplication.translate("_AoiScopeComboBox", "Only the selected recordings"), "EXPLICIT")
        self.scope_combo.setCurrentIndex(0 if scope_mode == "ALL" else 1)
        self.scope_combo.currentIndexChanged.connect(self._scope_changed)

        # Recordings multi-select dropdown and all-recordings label
        selected = set(selected_ids)
        if not selected and self._recordings:
            selected = {str(getattr(self._recordings[0], "recording_id", ""))}

        self.all_recordings_label = QLabel(QCoreApplication.translate("_AoiScopeComboBox", "All participants"))
        self.all_recordings_label.setObjectName("aoiScopeAllRecordingsLabel")
        self.all_recordings_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.all_recordings_label.setFixedHeight(34)

        self.recording_dropdown = RecordingMultiSelectDropdown(
            self._recordings,
            selected,
            self,
            dropdown_object_name="aoiScopeRecordingDropdownBtn",
            row_object_name="aoiScopeRecordingCheck",
        )

        self.recording_box = QWidget()
        self.recording_box.setObjectName("aoiScopeRecordingBox")
        self.recording_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.recording_box.setFixedHeight(34)
        self.recording_box_layout = QStackedLayout(self.recording_box)
        self.recording_box_layout.setContentsMargins(0, 0, 0, 0)
        self.recording_box_layout.addWidget(self.all_recordings_label)
        self.recording_box_layout.addWidget(self.recording_dropdown)

        surface = QFrame(self)
        surface.setObjectName("aoiScopeSurface")
        surface.setProperty("analysisLightTheme", is_analysis_light_widget(self))
        surface_layout = QVBoxLayout(surface)
        surface_layout.setContentsMargins(18, 16, 18, 14)
        surface_layout.setSpacing(10)

        title = QLabel(QCoreApplication.translate("_AoiScopeComboBox", "Edit AOI mapping"))
        title.setObjectName("aoiScopeDialogTitle")
        surface_layout.addWidget(title)
        hint = QLabel(QCoreApplication.translate("_AoiScopeComboBox", "Select the video, events, scope and display colour this AOI finally uses."))
        hint.setObjectName("aoiScopeDialogHint")
        hint.setWordWrap(True)
        surface_layout.addWidget(hint)

        form = QFormLayout()
        form.setContentsMargins(0, 4, 0, 0)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        source_label = QLabel("Mapping source")
        source_label.setObjectName("aoiScopeFieldLabel")
        color_label = QLabel(QCoreApplication.translate("_AoiScopeComboBox", "Colour"))
        color_label.setObjectName("aoiScopeFieldLabel")
        scope_label = QLabel(QCoreApplication.translate("_AoiScopeComboBox", "Applies to"))
        scope_label.setObjectName("aoiScopeFieldLabel")
        recordings_label = QLabel(QCoreApplication.translate("_AoiScopeComboBox", "Select recordings"))
        recordings_label.setObjectName("aoiScopeFieldLabel")

        form.addRow(source_label, self.source_combo)
        form.addRow(color_label, color_container)
        form.addRow(scope_label, self.scope_combo)
        form.addRow(recordings_label, self.recording_box)
        surface_layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.setObjectName("aoiScopeDialogButtons")
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if save_button is not None:
            save_button.setObjectName("aoiScopeSaveButton")
            save_button.setText(QCoreApplication.translate("_AoiScopeComboBox", "Save mapping"))
        if cancel_button is not None:
            cancel_button.setObjectName("aoiScopeCancelButton")
            cancel_button.setText(QCoreApplication.translate("_AoiScopeComboBox", "Cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(0)
        layout.addWidget(surface)
        surface_layout.addWidget(buttons)
        self._scope_changed(self.scope_combo.currentIndex())

    @property
    def recording_checks(self) -> list[tuple[str, Any]]:
        return [(row.recording_id, row) for row in self.recording_dropdown._rows]

    def _pick_color(self) -> None:
        curr_text = self.color_edit.text().strip()
        color = QColor(curr_text)
        if not color.isValid():
            color = QColor("#3B82F6")
        chosen = QColorDialog.getColor(color, self, QCoreApplication.translate("_AoiScopeComboBox", "Select AOI colour"))
        if chosen.isValid():
            self.color_edit.setText(chosen.name().upper())

    def _update_color_preview(self, hex_text: str | None = None) -> None:
        if hex_text is None:
            hex_text = self.color_edit.text().strip()
        color = QColor(hex_text)
        if color.isValid():
            self.color_preview.setStyleSheet(
                f"QPushButton#aoiScopeColorPreview {{ background-color: {color.name()}; border: 1px solid #CBD5E1; border-radius: 6px; }}"
            )
        else:
            self.color_preview.setStyleSheet(
                "QPushButton#aoiScopeColorPreview { background-color: transparent; border: 1px dashed #CBD5E1; border-radius: 6px; }"
            )

    def _populate_sources(self, sources, selected_source_id: str | None) -> None:
        selected = str(selected_source_id or "").strip()
        self.source_combo.clear()
        available_index = -1
        selected_index = -1
        seen: set[str] = set()
        for source in tuple(sources or ()):
            source_id = str(getattr(source, "source_id", "") or "").strip()
            if not source_id or source_id in seen:
                continue
            seen.add(source_id)
            label = analysis_source_display_name(
                source,
                original_label=QCoreApplication.translate("_AoiScopeComboBox", "Original video + vendor events"),
            )
            index = self.source_combo.count()
            self.source_combo.addItem(label, source_id)
            self.source_combo.setItemData(
                index,
                analysis_source_tooltip(source),
                Qt.ItemDataRole.ToolTipRole,
            )
            available = bool(getattr(source, "available", True))
            item = self.source_combo.model().item(index)
            if not available and item is not None:
                item.setEnabled(False)
            if available and available_index < 0:
                available_index = index
            if source_id == selected:
                selected_index = index

        if selected and selected_index < 0:
            selected_kind = "synced_external" if selected.startswith("sync:") else "original_scene"
            label = analysis_source_display_name(
                source_id=selected,
                source_kind=selected_kind,
                fallback=selected,
                original_label=QCoreApplication.translate("_AoiScopeComboBox", "Original video + vendor events"),
            )
            selected_index = self.source_combo.count()
            self.source_combo.addItem(QCoreApplication.translate("_AoiScopeComboBox", "{label} · unavailable").format(label=label), selected)
            self.source_combo.setItemData(
                selected_index,
                QCoreApplication.translate("_AoiScopeComboBox", 'Data source ID: {selected}\nThis data source is not in the catalogue; select an available source before saving.').format(selected=selected),
                Qt.ItemDataRole.ToolTipRole,
            )
            item = self.source_combo.model().item(selected_index)
            if item is not None:
                item.setEnabled(False)

        if self.source_combo.count() == 0:
            self.source_combo.addItem(QCoreApplication.translate("_AoiScopeComboBox", "Original video + vendor events"), "original_scene")
            selected_index = 0
        elif selected_index < 0:
            selected_index = available_index if available_index >= 0 else 0
        self.source_combo.setCurrentIndex(selected_index)

    def payload(self) -> dict:
        scope_mode = str(self.scope_combo.currentData())
        return {
            "analysis_source_id": str(self.source_combo.currentData() or "original_scene"),
            "scope_mode": scope_mode,
            "recording_ids": (
                ()
                if scope_mode == "ALL"
                else self.recording_dropdown.selected_ids()
            ),
            "color_hex": self.color_edit.text().strip() or "#3B82F6",
        }

    def _scope_changed(self, index: int) -> None:
        is_explicit = str(self.scope_combo.itemData(index)) == "EXPLICIT"
        self.recording_box.setEnabled(is_explicit)
        self.recording_box_layout.setCurrentIndex(1 if is_explicit else 0)
        self.all_recordings_label.setVisible(not is_explicit)
        self.recording_dropdown.setVisible(is_explicit)
