"""QML-hosted marker-driven Epoch segmentation dialog.

The dialog never touches marker files or the V01 engine directly: every
operation goes through the bound EpochLabelingController, and every state
update arrives through the controller's marker signals.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFileDialog, QVBoxLayout, QWidget

from hmet_analyzer.app.qml.page_host import QML_PAGES_DIR, QmlPageHost
from hmet_analyzer.app.viewmodels.epoch_marker_vm import EpochMarkerViewModel
from PySide6.QtCore import QCoreApplication


class EpochMarkerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget,
        *,
        controller: Any,
        design: Any,
        current_frame_provider: Callable[[], int],
        total_frames_provider: Callable[[], int],
        draft_active_provider: Callable[[], bool],
        current_recording_provider: Callable[[], str | None],
        seek_frame: Callable[[int], None],
        target_recording_ids: Sequence[str] = (),
    ) -> None:
        super().__init__(parent)
        self.setObjectName("epochMarkerDialog")
        self.setWindowTitle(QCoreApplication.translate("EpochMarkerDialog", "Generate intervals from markers"))
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        # Non-modal so the main video can follow marker and preview row clicks.
        self.setModal(False)
        self.setMinimumSize(900, 620)
        self.resize(1080, 720)

        self.vm = EpochMarkerViewModel(
            controller=controller,
            design=design,
            current_frame_provider=current_frame_provider,
            total_frames_provider=total_frames_provider,
            draft_active_provider=draft_active_provider,
            current_recording_provider=current_recording_provider,
            seek_frame=seek_frame,
            target_recording_ids=target_recording_ids,
            parent=self,
        )
        self.vm.closeRequested.connect(self.reject)
        self.vm.moveRequested.connect(self._start_window_move)
        self.vm.importRequested.connect(self._import_marker_file)

        self.page = QmlPageHost(None, QML_PAGES_DIR / "EpochMarkerDialog.qml", self.vm, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.page)

        self.set_markers = self.vm.set_markers
        self.set_candidates = self.vm.set_candidates
        self.set_rules = self.vm.set_rules
        self.set_preview = self.vm.set_preview
        self.set_saved = self.vm.set_saved
        self.set_error = self.vm.set_error
        self.set_batch_progress = self.vm.set_batch_progress
        self.set_batch_finished = self.vm.set_batch_finished

    def _start_window_move(self) -> None:
        handle = self.windowHandle()
        if handle is not None:
            handle.startSystemMove()

    def _import_marker_file(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self, QCoreApplication.translate("EpochMarkerDialog", "Select experiment marker file"), "", QCoreApplication.translate("EpochMarkerDialog", "Marker files (*.csv *.json);;All files (*)"),
        )
        if path:
            self.vm.import_file(path)
