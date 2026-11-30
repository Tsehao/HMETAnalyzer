"""Metadata dialog shared by visual SAM AOIs and semantic-only AOIs."""

from __future__ import annotations

import random
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.themes.analysis_light_theme import is_analysis_light_widget
from hmet_analyzer.app.widgets.recording_multi_select_dropdown import (
    CheckmarkIcon,
    RecordingItemRow,
    RecordingMultiSelectDropdown,
    RecordingMultiSelectPopup,
)
from PySide6.QtCore import QCoreApplication

# Backward compatibility aliases
_CheckmarkIcon = CheckmarkIcon
_RecordingItemRow = RecordingItemRow
_RecordingMultiSelectPopup = RecordingMultiSelectPopup
_RecordingMultiSelectDropdown = RecordingMultiSelectDropdown

# Curated palette of distinctive, vibrant, high-contrast AOI colors
_AOI_DEFAULT_COLORS: tuple[str, ...] = (
    "#3B82F6",  # Blue
    "#10B981",  # Emerald
    "#F59E0B",  # Amber
    "#EF4444",  # Red
    "#8B5CF6",  # Violet
    "#EC4899",  # Pink
    "#06B6D4",  # Cyan
    "#F97316",  # Orange
    "#14B8A6",  # Teal
    "#6366F1",  # Indigo
    "#84CC16",  # Lime
    "#D946EF",  # Fuchsia
    "#0EA5E9",  # Sky Blue
    "#E11D48",  # Rose
    "#EAB308",  # Yellow
    "#22C55E",  # Green
    "#A855F7",  # Purple
    "#00D2D3",  # Aqua
    "#FF6B6B",  # Coral
    "#48DBFB",  # Light Cyan
    "#20BF6B",  # Jade
    "#FA8231",  # Tangerine
)

_last_aoi_color_idx: int = -1


def _get_next_random_color() -> str:
    """Return a random vibrant color, ensuring consecutive AOIs get different colors."""
    global _last_aoi_color_idx
    available = [i for i in range(len(_AOI_DEFAULT_COLORS)) if i != _last_aoi_color_idx]
    idx = random.choice(available)
    _last_aoi_color_idx = idx
    return _AOI_DEFAULT_COLORS[idx]


class AoiSaveDialog(QDialog):
    def __init__(self, recordings, current_recording_id: str | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiSaveDialog")
        self.setProperty("analysisLightTheme", is_analysis_light_widget(parent))
        self.setWindowTitle(QCoreApplication.translate("AoiSaveDialog", "Save AOI"))
        self.setModal(True)
        self.resize(420, 260)
        self._recordings = tuple(recordings)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(QCoreApplication.translate("AoiSaveDialog", "Enter an AOI name"))

        self.description_edit = QLineEdit()
        self.description_edit.setPlaceholderText(QCoreApplication.translate("AoiSaveDialog", "Enter a description (optional)"))

        # Color picker: randomized default color per AOI, clickable preview swatch
        initial_color = _get_next_random_color()
        self.color_edit = QLineEdit(initial_color)
        self.color_preview = QPushButton()
        self.color_preview.setObjectName("aoiSaveColorPreview")
        self.color_preview.setFixedSize(28, 28)
        self.color_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_preview.setToolTip(QCoreApplication.translate("AoiSaveDialog", "Click to pick a colour"))
        self.color_preview.clicked.connect(self._pick_color)
        self.color_edit.textChanged.connect(self._update_color_preview)
        self._update_color_preview(initial_color)

        color_container = QWidget()
        color_layout = QHBoxLayout(color_container)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(8)
        color_layout.addWidget(self.color_preview)
        color_layout.addWidget(self.color_edit, 1)

        # Scope selection
        self.scope_combo = QComboBox()
        self.scope_combo.addItem(QCoreApplication.translate("AoiSaveDialog", "All participants (every recording contains this AOI)"), "ALL")
        self.scope_combo.addItem(QCoreApplication.translate("AoiSaveDialog", "Only the selected recordings"), "EXPLICIT")
        self.scope_combo.currentIndexChanged.connect(self._scope_changed)

        # Recording container
        initial_selected = {current_recording_id} if current_recording_id else set()
        self.all_recordings_label = QLabel(QCoreApplication.translate("AoiSaveDialog", "All participants"))
        self.all_recordings_label.setObjectName("aoiSaveAllRecordingsLabel")
        self.all_recordings_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.all_recordings_label.setFixedHeight(34)

        self.recording_dropdown = RecordingMultiSelectDropdown(
            self._recordings, initial_selected, self
        )

        self.recording_box = QWidget()
        self.recording_box.setObjectName("aoiSaveRecordingBox")
        self.recording_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.recording_box.setFixedHeight(34)
        self.recording_box_layout = QStackedLayout(self.recording_box)
        self.recording_box_layout.setContentsMargins(0, 0, 0, 0)
        self.recording_box_layout.addWidget(self.all_recordings_label)
        self.recording_box_layout.addWidget(self.recording_dropdown)

        form = QFormLayout()
        form.addRow(QCoreApplication.translate("AoiSaveDialog", "Name"), self.name_edit)
        form.addRow(QCoreApplication.translate("AoiSaveDialog", "Description"), self.description_edit)
        form.addRow(QCoreApplication.translate("AoiSaveDialog", "Colour"), color_container)
        form.addRow(QCoreApplication.translate("AoiSaveDialog", "Applies to"), self.scope_combo)
        form.addRow(QCoreApplication.translate("AoiSaveDialog", "Select recordings"), self.recording_box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.setObjectName("aoiSaveDialogButtons")
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if save_button is not None:
            save_button.setObjectName("aoiSaveConfirmButton")
            save_button.setText(QCoreApplication.translate("AoiSaveDialog", "Save"))
        if cancel_button is not None:
            cancel_button.setObjectName("aoiSaveCancelButton")
            cancel_button.setText(QCoreApplication.translate("AoiSaveDialog", "Cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self._scope_changed(0)

    @property
    def recording_checks(self) -> list[tuple[str, Any]]:
        return [(row.recording_id, row) for row in self.recording_dropdown._rows]

    def _pick_color(self) -> None:
        curr_text = self.color_edit.text().strip()
        color = QColor(curr_text)
        if not color.isValid():
            color = QColor("#3B82F6")
        chosen = QColorDialog.getColor(color, self, QCoreApplication.translate("AoiSaveDialog", "Select AOI colour"))
        if chosen.isValid():
            self.color_edit.setText(chosen.name().upper())

    def _update_color_preview(self, hex_text: str | None = None) -> None:
        if hex_text is None:
            hex_text = self.color_edit.text().strip()
        color = QColor(hex_text)
        if color.isValid():
            self.color_preview.setStyleSheet(
                f"QPushButton#aoiSaveColorPreview {{ background-color: {color.name()}; border: 1px solid #CBD5E1; border-radius: 6px; }}"
            )
        else:
            self.color_preview.setStyleSheet(
                "QPushButton#aoiSaveColorPreview { background-color: transparent; border: 1px dashed #CBD5E1; border-radius: 6px; }"
            )

    def payload(self) -> dict:
        scope_mode = str(self.scope_combo.currentData())
        if scope_mode == "EXPLICIT":
            selected = self.recording_dropdown.selected_ids()
        else:
            selected = ()
        return {
            "name": self.name_edit.text().strip(),
            "description": self.description_edit.text().strip(),
            "color_hex": self.color_edit.text().strip() or "#3B82F6",
            "scope_mode": scope_mode,
            "recording_ids": selected,
        }

    def _scope_changed(self, index: int) -> None:
        is_explicit = str(self.scope_combo.itemData(index)) == "EXPLICIT"
        self.recording_box_layout.setCurrentIndex(1 if is_explicit else 0)
        self.all_recordings_label.setVisible(not is_explicit)
        self.recording_dropdown.setVisible(is_explicit)
