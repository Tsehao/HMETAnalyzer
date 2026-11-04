"""Compact provenance card shared by recipe/results/export pages."""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout


class StatisticsProvenancePanel(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("statisticsProvenancePanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.addWidget(QLabel("Provenance", objectName="statisticsCardTitle"))
        self.details = QLabel("No dataset selected", objectName="statisticsMuted")
        self.details.setWordWrap(True)
        layout.addWidget(self.details)

    def set_dataset(self, dataset) -> None:
        if dataset is None:
            self.details.setText("No dataset selected")
            return
        item = getattr(dataset, "dataset", dataset)
        self.details.setText(
            f"Dataset {item.dataset_id}\nSchema {item.analysis_schema_hash[:12]}…\nRecipe {item.recipe_id}/{item.recipe_revision_id}"
        )

    def set_summary(self, summary) -> None:
        """Render a path-free persisted dataset summary after project reopen."""

        if summary is None:
            self.details.setText("No dataset selected")
            return
        schema_hash = str(getattr(summary, "analysis_schema_hash", ""))
        self.details.setText(
            f"Dataset {getattr(summary, 'dataset_id', '—')}\n"
            f"Schema {schema_hash[:12]}…\n"
            f"Recipe {getattr(summary, 'recipe_id', '—')}/{getattr(summary, 'recipe_revision_id', '—')}"
        )
