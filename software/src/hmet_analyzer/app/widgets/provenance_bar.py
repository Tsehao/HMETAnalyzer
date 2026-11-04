"""Provenance Bar Widget for algorithm and model traceability."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel

from hmet_analyzer.application.dto.analysis import ProvenanceView


class ProvenanceBar(QFrame):
    """Bar displaying provenance details (Project, Recording, Run ID, Algorithm, Version, Hash)."""

    def __init__(self, parent: QFrame | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background-color: #FFFFFF; border-radius: 6px; border: 1px solid #F0F0EE; padding: 8px 12px;")
        self.setup_ui()

    def setup_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        self.info_lbl = QLabel("Provenance: None")
        self.info_lbl.setStyleSheet("font-size: 12px; color: #666666;")
        self.info_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.info_lbl.setToolTip("Provenance: None")
        layout.addWidget(self.info_lbl)
        layout.addStretch()

    def set_provenance(self, prov: ProvenanceView) -> None:
        run_str = prov.run_id or "N/A"
        hash_str = prov.config_hash or "N/A"
        cap_str = prov.capability.value.upper()
        full_text = (
            f"Provenance [{cap_str}] | Project: {prov.project_id} | Rec: {prov.recording_id} | "
            f"Run: {run_str} | Alg: {prov.algorithm_or_model} ({prov.version}) | Hash: {hash_str}"
        )
        self.info_lbl.setText(full_text)
        self.info_lbl.setToolTip(full_text)
        self.info_lbl.setAccessibleName("Complete analysis provenance")
        self.info_lbl.setAccessibleDescription(full_text)
