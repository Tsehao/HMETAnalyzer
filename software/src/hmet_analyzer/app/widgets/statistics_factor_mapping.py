"""Compact, model-free factor mapping editor used by the recipe page."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout

from headgaze_v01.application.statistics_models import FactorDefinition, FactorLevel, LabelFactorBinding


class FactorMappingEditor(QFrame):
    mapping_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("statisticsFactorMapping")
        self._unmapped: list[str] = []
        self._levels: dict[str, set[str]] = {}
        self._factor_definitions: dict[str, FactorDefinition] = {}
        self._bindings: list[LabelFactorBinding] = []
        self._epoch_policy = "EXPAND"
        self._aoi_policy = "ALL_HITS"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        layout.addWidget(QLabel("Factors and levels", objectName="statisticsCardTitle"))
        self.summary_label = QLabel("No factor mappings yet", objectName="statisticsMuted")
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        self.add_button = QPushButton("＋ Add factor", objectName="SecondaryButton")
        self.add_button.clicked.connect(self._add_default_factor)
        layout.addWidget(self.add_button)
        self.policy_label = QLabel("Epoch overlap: EXPAND · AOI overlap: ALL_HITS", objectName="statisticsMuted")
        layout.addWidget(self.policy_label)

    def set_policies(self, epoch_policy: str, aoi_policy: str) -> None:
        self._epoch_policy = epoch_policy
        self._aoi_policy = aoi_policy
        self.policy_label.setText(f"Epoch overlap: {epoch_policy} · AOI overlap: {aoi_policy}")

    def set_factor_definitions(self, factors, bindings=()) -> None:
        self._factor_definitions = {factor.factor_id: factor for factor in factors}
        self._bindings = list(bindings)
        self._levels = {factor.factor_id: {level.level_id for level in factor.levels} for factor in factors}
        self.summary_label.setText(f"{len(self._factor_definitions)} factors · {len(self._bindings)} label bindings")
        self.mapping_changed.emit()

    def factor_definitions(self) -> tuple[FactorDefinition, ...]:
        return tuple(self._factor_definitions.values())

    def label_bindings(self) -> tuple[LabelFactorBinding, ...]:
        return tuple(self._bindings)

    def policies(self) -> tuple[str, str]:
        return self._epoch_policy, self._aoi_policy

    def _add_default_factor(self) -> None:
        factor = FactorDefinition(
            factor_id="factor_1",
            display_name="Factor 1",
            source_kind="EPOCH",
            role="WITHIN_RECORDING",
            levels=(FactorLevel(level_id="level_1", display_name="Level 1", order=0),),
        )
        self._factor_definitions[factor.factor_id] = factor
        self._levels.setdefault("factor_1", set()).add("level_1")
        self.summary_label.setText("Factor 1 · Level 1")
        self.mapping_changed.emit()
