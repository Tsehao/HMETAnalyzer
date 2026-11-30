"""Project Workspace Container Page embedding project, import, and recording pages."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from hmet_analyzer.app.qml.page_host import QML_PAGES_DIR, QmlPageHost
from hmet_analyzer.app.viewmodels.import_vm import ImportViewModel
from hmet_analyzer.app.viewmodels.new_project_vm import (
    NewProjectViewModel,
    ProjectSelectionViewModel,
)
from hmet_analyzer.app.viewmodels.overview_vm import OverviewViewModel
from hmet_analyzer.app.viewmodels.recordings_vm import RecordingsViewModel
from hmet_analyzer.application.ports.project_port import ProjectView
from PySide6.QtCore import QCoreApplication


class ProjectWorkspace(QWidget):
    """Container workspace embedding Overview, Import, Recordings, and selection pages."""

    enter_analysis_requested = Signal()
    create_project_requested = Signal(str)
    quick_check_requested = Signal(object)
    back_requested = Signal()
    project_switch_requested = Signal(str)
    project_delete_requested = Signal(str)
    project_rename_requested = Signal(str, str)
    project_edit_requested = Signal(str)
    project_edit_submitted = Signal(object)
    overview_shown = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Set by the entry point that opened the creation form so its Back /
        # Cancel can return to the same surface (selection page vs Welcome).
        self._creation_return_to_selection = False
        self.setup_ui()

    def setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Internal QStackedWidget for switching secondary sub-pages
        self.stack = QStackedWidget()

        self.overview_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "NewProjectDialog.qml",
            NewProjectViewModel(),
        )
        self.import_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "ImportPage.qml",
            ImportViewModel(),
        )
        self.recordings_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "RecordingsPage.qml",
            RecordingsViewModel(),
        )
        self.project_selection_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "ProjectSelectionPage.qml",
            ProjectSelectionViewModel(),
        )
        self.summary_overview_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "OverviewPage.qml",
            OverviewViewModel(),
        )
        self.stack.addWidget(self.summary_overview_page)   # Index 0
        self.stack.addWidget(self.import_page)             # Index 1
        self.stack.addWidget(self.recordings_page)         # Index 2
        self.stack.addWidget(self.project_selection_page)  # Index 3
        self.stack.addWidget(self.overview_page)           # Index 4 (create/edit form)
        self.summary_overview_page.vm.page_requested.connect(
            lambda _idx: self.enter_analysis_requested.emit()
        )

        main_layout.addWidget(self.stack)

        # Wire enter analysis signals
        self.overview_page.enter_analysis_requested.connect(self.enter_analysis_requested.emit)
        self.overview_page.create_project_requested.connect(
            self.create_project_requested.emit
        )
        self.overview_page.quick_check_requested.connect(
            self.quick_check_requested.emit
        )
        self.overview_page.back_requested.connect(self.back_requested.emit)
        self.project_selection_page.project_confirmed.connect(
            self.project_switch_requested.emit
        )
        self.project_selection_page.project_delete_requested.connect(
            self.project_delete_requested.emit
        )
        self.project_selection_page.project_rename_requested.connect(
            self.project_rename_requested.emit
        )
        self.project_selection_page.project_edit_requested.connect(
            self.project_edit_requested.emit
        )
        self.overview_page.project_edit_submitted.connect(
            self.project_edit_submitted.emit
        )

    def switch_sub_page(self, index: int) -> None:
        """Switch sub-page stack index."""
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            if self.stack.currentWidget() is self.summary_overview_page:
                self.overview_shown.emit()

    def show_creation_form(self, *, return_to_selection: bool = False) -> None:
        self._creation_return_to_selection = bool(return_to_selection)
        self.stack.setCurrentWidget(self.overview_page)

    def consume_creation_return_to_selection(self) -> bool:
        """Return and clear the create-form back target set by its entry point."""
        pending = self._creation_return_to_selection
        self._creation_return_to_selection = False
        return pending

    def show_project_selection(
        self,
        projects: list[ProjectView],
        *,
        active_project_id: str | None,
    ) -> None:
        self.project_selection_page.set_projects(
            projects, active_project_id=active_project_id
        )
        self.stack.setCurrentWidget(self.project_selection_page)
