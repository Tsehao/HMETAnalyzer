"""Sample models for the gallery's "Progress and data" section (illustrative values only).

Registered by ``gallery_models.install``; sets ``galleryTableModel`` for ``components/Table.qml``.
"""

from __future__ import annotations

from PySide6.QtQml import QQmlContext

from hmet_analyzer.app.qml.table_model import SimpleTableModel


def install(context: QQmlContext, keep_alive: list[object]) -> None:
    model = SimpleTableModel(
        ["Recording", "Duration", "Fixations", "Status"],
        [
            ["SYNC-4", "02:14", 412, "Done"],
            ["sub1", "02:03", 388, "Running"],
            ["sub2", "02:18", 297, "Check"],
            ["sub3", "01:56", 350, "Done"],
            ["pilot-01", "00:48", 121, "Ready"],
        ],
    )
    keep_alive.append(model)
    context.setContextProperty("galleryTableModel", model)
