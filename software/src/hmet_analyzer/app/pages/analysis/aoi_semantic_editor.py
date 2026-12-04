"""QML-hosted dialog for creating and editing YOLO semantic AOIs.

The form lives in ``AoiSemanticDialog.qml`` backed by ``SemanticAoiViewModel``.
This wrapper keeps the public API the AOI flow uses (``set_context``,
``set_recordings``, ``begin_create``, ``begin_edit``, ``save_requested`` …),
so the Bridge wiring is unchanged.
"""

from __future__ import annotations

from typing import Any, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from hmet_analyzer.application.dto.aoi import AoiSemanticSaveRequest
from hmet_analyzer.app.analysis_source_display import analysis_source_display_name
from hmet_analyzer.app.qml.page_host import QML_PAGES_DIR, QmlPageHost
from hmet_analyzer.app.viewmodels.aoi_semantic_vm import (
    BDD100K_CLASSES,
    PRESET_CATEGORIES,
    SemanticAoiViewModel,
)
from hmet_analyzer.app.widgets.recording_multi_select_dropdown import _human_display_name
from PySide6.QtCore import QCoreApplication

__all__ = (
    "BDD100K_CLASSES",
    "PRESET_CATEGORIES",
    "AoiSemanticDialog",
    "SemanticAoiDialog",
    "SemanticAoiEditor",
)


def _recording_rows(recordings: Sequence[Any]) -> list[dict[str, str]]:
    rows = []
    for recording in recordings:
        rec_id = str(
            getattr(recording, "recording_id", None)
            or (recording.get("recording_id") if isinstance(recording, dict) else "")
            or ""
        ).strip()
        if rec_id:
            rows.append({"id": rec_id, "label": _human_display_name(recording)})
    return rows


class SemanticAoiEditor(QDialog):
    """Modal editor for pretrained-YOLO semantic AOIs (no SAM, no training)."""

    save_requested = Signal(object)
    cancel_requested = Signal()
    model_selection_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiSemanticEditor")
        self.setWindowTitle(QCoreApplication.translate("SemanticAoiEditor", "New YOLO semantic AOI"))
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.setMinimumSize(520, 560)
        self.resize(600, 700)

        self.vm = SemanticAoiViewModel(self)
        self.vm.saveRequested.connect(self._on_save_requested)
        self.vm.cancelRequested.connect(self.reject)
        self.vm.moveRequested.connect(self._start_window_move)
        self.vm.modelSelectionRequested.connect(self.model_selection_requested.emit)

        self.page = QmlPageHost(None, QML_PAGES_DIR / "AoiSemanticDialog.qml", self.vm, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.page)
        self._rejecting = False

    # ------------------------------------------------------------------
    # Public API used by the AOI define flow
    # ------------------------------------------------------------------
    def set_context(self, context: dict[str, Any] | None) -> None:
        ctx = dict(context or {})
        if not ctx.get("analysis_source_display"):
            ctx["analysis_source_display"] = analysis_source_display_name(
                source_id=str(ctx.get("analysis_source_id") or "original_scene"),
                source_kind=str(ctx.get("analysis_source_kind") or "original_scene"),
                original_label=QCoreApplication.translate("SemanticAoiEditor", "Vendor video + vendor events"),
            )
        self.vm.set_context(ctx)

    def set_recordings(self, recordings: Sequence[Any], current_recording_id: str | None = None) -> None:
        checked = (current_recording_id,) if current_recording_id else self.vm.selected_recording_ids()
        self.vm.set_recordings(_recording_rows(recordings), checked, current_recording_id)

    def begin_create(self, used_colors: Sequence[str] = ()) -> None:
        self.setWindowTitle(QCoreApplication.translate("SemanticAoiEditor", "New YOLO semantic AOI"))
        self.vm.begin_create(used_colors)

    def begin_edit(self, definition: Any) -> None:
        self.setWindowTitle(QCoreApplication.translate("SemanticAoiEditor", "Edit YOLO semantic AOI"))
        self.vm.begin_edit(definition)

    def build_payload(self) -> AoiSemanticSaveRequest:
        return self.vm.build_payload()

    def payload(self) -> AoiSemanticSaveRequest:
        return self.vm.build_payload()

    def validate_fields(self) -> tuple[bool, str]:
        return self.vm.validate()

    def set_busy(self, busy: bool) -> None:
        self.vm.set_busy(busy)

    # ------------------------------------------------------------------
    def _on_save_requested(self, payload: AoiSemanticSaveRequest) -> None:
        self.save_requested.emit(payload)
        self.accept()

    def _start_window_move(self) -> None:
        handle = self.windowHandle()
        if handle is not None:
            handle.startSystemMove()

    def reject(self) -> None:
        if self._rejecting:
            super().reject()
            return
        self._rejecting = True
        try:
            super().reject()
            self.cancel_requested.emit()
        finally:
            self._rejecting = False


# Aliases for compatibility
SemanticAoiDialog = SemanticAoiEditor
AoiSemanticDialog = SemanticAoiEditor
