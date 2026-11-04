"""Data Import Sub-Page."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.project import SourceInspectionView
from hmet_analyzer.application.dto.common import ProgressView, TaskState
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.app.widgets.chevron_combo_box import ChevronComboBox


class DataImportPage(QWidget):
    """Sub-page for selecting device type, inspecting source, and executing data import."""

    inspect_requested = Signal(Path, str)  # (source_dir, adapter_id)
    import_requested = Signal(Path, str)   # (source_dir, adapter_id)
    cancel_requested = Signal(str)
    retry_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._inspection_view: SourceInspectionView | None = None
        self._inspected_path: Path | None = None
        self._active_task_id: str | None = None
        self.setup_ui()

    def setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title = QLabel("Data Import & Package Creation")
        title.setStyleSheet("font-size: 20px; font-weight: bold; color: #111111;")
        layout.addWidget(title)

        # Source Selection Form
        form_frame = QFrame()
        form_frame.setStyleSheet("background-color: #FFFFFF; border-radius: 8px; padding: 16px;")
        form_layout = QVBoxLayout(form_frame)
        form_layout.setSpacing(12)

        # Device Adapter Selector
        adapter_layout = QHBoxLayout()
        adapter_layout.addWidget(QLabel("Device Adapter:"))
        self.adapter_combo = ChevronComboBox()
        self.adapter_combo.addItem("Sol Glasses (Sol_Glasses)", "sol_glasses")
        adapter_layout.addWidget(self.adapter_combo)
        adapter_layout.addStretch()
        form_layout.addLayout(adapter_layout)

        # Path input
        path_layout = QHBoxLayout()
        path_layout.addWidget(QLabel("Source Directory:"))
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Select raw device export folder...")
        self.path_input.textChanged.connect(self._invalidate_inspection)
        path_layout.addWidget(self.path_input)

        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._on_browse)
        path_layout.addWidget(browse_btn)

        form_layout.addLayout(path_layout)

        # Inspection Trigger
        self.inspect_btn = QPushButton("Inspect Source Data")
        self.inspect_btn.setProperty("class", "actionBtnSecondary")
        self.inspect_btn.clicked.connect(self._on_inspect)
        form_layout.addWidget(self.inspect_btn)

        layout.addWidget(form_frame)

        # Inspection Results Box
        self.result_box = QFrame()
        self.result_box.setStyleSheet("background-color: #FFFFFF; border-radius: 8px; padding: 16px;")
        res_layout = QVBoxLayout(self.result_box)

        self.status_lbl = QLabel("No source data inspected yet.")
        self.status_lbl.setStyleSheet("color: #666666;")
        res_layout.addWidget(self.status_lbl)

        self.issues_lbl = QLabel("")
        self.issues_lbl.setWordWrap(True)
        res_layout.addWidget(self.issues_lbl)

        layout.addWidget(self.result_box)

        self.task_status_lbl = QLabel("Import task: Idle")
        layout.addWidget(self.task_status_lbl)
        self.task_progress = QProgressBar()
        self.task_progress.setRange(0, 100)
        self.task_progress.setValue(0)
        self.task_progress.setTextVisible(True)
        self.task_progress.setFormat("%p%")
        layout.addWidget(self.task_progress)

        # Start Import Action Bar
        action_bar = QHBoxLayout()
        action_bar.addStretch()

        self.start_import_btn = QPushButton("Start Import Job")
        self.start_import_btn.setProperty("class", "actionBtnPrimary")
        self.start_import_btn.setEnabled(False)
        self.start_import_btn.clicked.connect(self._on_import)
        action_bar.addWidget(self.start_import_btn)

        self.cancel_btn = QPushButton("Cancel Import")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        action_bar.addWidget(self.cancel_btn)

        self.retry_btn = QPushButton("Retry Import")
        self.retry_btn.hide()
        self.retry_btn.clicked.connect(self.retry_requested.emit)
        action_bar.addWidget(self.retry_btn)

        layout.addLayout(action_bar)
        layout.addStretch()

    def _on_browse(self) -> None:
        dir_path = QFileDialog.getExistingDirectory(self, "Select Raw Export Directory")
        if dir_path:
            self.path_input.setText(dir_path)

    def _on_inspect(self) -> None:
        path_str = self.path_input.text().strip()
        if path_str:
            adapter_id = self.adapter_combo.currentData()
            self.inspect_requested.emit(Path(path_str), adapter_id)

    def set_inspection_results(self, view: SourceInspectionView) -> None:
        self._inspection_view = view
        self._inspected_path = Path(self.path_input.text().strip())
        if not view.matched or view.blocking_issues:
            self.status_lbl.setText(f"Inspection Failed — {len(view.blocking_issues)} blocking issue(s)")
            self.status_lbl.setStyleSheet("color: #EF4444; font-weight: bold;")
            msg = "\n".join([f"• [{iss.code}] {iss.message}" for iss in view.blocking_issues])
            self.issues_lbl.setText(msg)
            self.issues_lbl.setStyleSheet("color: #EF4444;")
            self.start_import_btn.setEnabled(False)
        else:
            self.status_lbl.setText(f"Inspection Matched (Adapter: {view.adapter_id}, Confidence: {view.confidence:.0%})")
            self.status_lbl.setStyleSheet("color: #10B981; font-weight: bold;")
            self.issues_lbl.setText("All required files & schema validated. Ready to import.")
            self.issues_lbl.setStyleSheet("color: #10B981;")
            self.start_import_btn.setEnabled(True)

    def _invalidate_inspection(self) -> None:
        current = Path(self.path_input.text().strip()) if self.path_input.text().strip() else None
        if self._inspected_path is not None and current != self._inspected_path:
            self._inspection_view = None
            self._inspected_path = None
            self.start_import_btn.setEnabled(False)
            self.status_lbl.setText("Source changed — inspect again before importing.")

    def _on_import(self) -> None:
        path_str = self.path_input.text().strip()
        if path_str:
            adapter_id = self.adapter_combo.currentData()
            self.import_requested.emit(Path(path_str), adapter_id)

    def _on_cancel(self) -> None:
        if self._active_task_id is not None:
            self.cancel_requested.emit(self._active_task_id)

    def set_task_state(self, task_id: str, state: TaskState) -> None:
        if task_id.startswith("inspect_"):
            self.inspect_btn.setEnabled(state is not TaskState.RUNNING)
            self.status_lbl.setText(f"Inspection task: {state.value}")
            return
        if not task_id.startswith("import_"):
            return
        self._active_task_id = task_id if state in {TaskState.RUNNING, TaskState.CANCELLING} else None
        self.task_status_lbl.setText(f"Import task: {state.value}")
        self.cancel_btn.setEnabled(state is TaskState.RUNNING)
        self.start_import_btn.setEnabled(
            state not in {TaskState.RUNNING, TaskState.CANCELLING}
            and self._inspection_view is not None
            and self._inspection_view.matched
            and not self._inspection_view.blocking_issues
        )
        self.retry_btn.setVisible(state in {TaskState.FAILED, TaskState.CANCELLED})

    def set_progress(self, view: ProgressView) -> None:
        if view.total is None:
            self.task_status_lbl.setText(
                f"Import task: {view.stage} — {view.message} — {view.percent:.0f}%"
            )
            self.task_progress.setRange(0, 0)
        else:
            self.task_status_lbl.setText(
                f"Import task: {view.stage} — {view.message} — {view.percent:.0f}%"
            )
            self.task_progress.setRange(0, 100)
            self.task_progress.setValue(round(view.percent))

    def set_error(self, error: UserError) -> None:
        self.task_status_lbl.setText(f"{error.title}: {error.message}")
