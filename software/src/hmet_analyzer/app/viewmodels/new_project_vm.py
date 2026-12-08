"""View-models for New/Edit Project form and Project Selection page (Q5.14)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.qml.table_model import SimpleTableModel
from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.application.dto.project import (
    CreateProjectDraft,
    ProjectEditDraft,
)


class NewProjectViewModel(PageViewModel):
    """View-model preserving ``ProjectOverviewPage``'s create/edit form contract."""

    enter_analysis_requested = Signal()
    create_project_requested = Signal(str)
    quick_check_requested = Signal(object)
    back_requested = Signal()
    settings_requested = Signal()
    project_edit_submitted = Signal(object)

    formChanged = Signal()
    validationChanged = Signal()
    customImportChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._form_mode = "create"
        self._editing_project_id: str | None = None
        self._editing_workspace_root: Path | None = None
        self._default_workspace_root = ""
        self._name = ""
        self._description = ""
        self._adapter_id = "sol_glasses"
        self._source_folder = ""
        self._analysis_folder = ""
        self._validation_text = ""
        self._custom_import: QObject | None = None

    # ------------------------------------------------------------------
    # Custom devices (X1 wizard)
    # ------------------------------------------------------------------
    def set_custom_import(self, vm: QObject | None) -> None:
        """Attach the "Add unsupported data" wizard; a saved device becomes the selected one."""
        previous = self._custom_import
        if vm is None and previous is not None:
            # AI assist switched off: a selected custom device is gone from the list.
            try:
                saved = {str(d.get("id", "")) for d in (previous.property("devices") or [])}
            except (RuntimeError, AttributeError, TypeError):
                saved = set()
            if self._adapter_id in saved:
                self.adapterId = "sol_glasses"
        if self._custom_import is not None:
            try:
                self._custom_import.deviceSaved.disconnect(self._on_custom_device_saved)
                self._custom_import.deviceRemoved.disconnect(self._on_custom_device_removed)
            except (RuntimeError, TypeError):
                pass
        self._custom_import = vm
        if vm is not None:
            vm.deviceSaved.connect(self._on_custom_device_saved)
            vm.deviceRemoved.connect(self._on_custom_device_removed)
        self.customImportChanged.emit()

    def _on_custom_device_saved(self, adapter_id: str, _name: str) -> None:
        self.adapterId = adapter_id

    def _on_custom_device_removed(self, adapter_id: str) -> None:
        if self._adapter_id == adapter_id:
            self.adapterId = "sol_glasses"

    @Property(QObject, notify=customImportChanged)
    def customImport(self) -> QObject | None:
        return self._custom_import

    # ------------------------------------------------------------------
    # Public methods matching ProjectOverviewPage
    # ------------------------------------------------------------------
    def set_default_workspace_root(self, root: str | Path) -> None:
        self._default_workspace_root = str(root or "")
        if self._form_mode == "create" and not self._analysis_folder:
            self._analysis_folder = self._default_workspace_root
            self.formChanged.emit()

    def load_edit_project(self, project: Any, workspace_root: Path) -> None:
        self._form_mode = "edit"
        self._editing_project_id = project.project_id
        self._editing_workspace_root = Path(workspace_root)
        self._name = project.name
        self._description = project.description or ""
        self._source_folder = ""
        self._analysis_folder = str(workspace_root)
        self._adapter_id = str(getattr(project, "device_type", "sol_glasses") or "sol_glasses")
        self._validation_text = ""
        self.formChanged.emit()
        self.validationChanged.emit()

    def reset_form(self) -> None:
        self._form_mode = "create"
        self._editing_project_id = None
        self._editing_workspace_root = None
        self._name = ""
        self._description = ""
        self._source_folder = ""
        self._analysis_folder = self._default_workspace_root
        self._adapter_id = "sol_glasses"
        self._validation_text = ""
        self.formChanged.emit()
        self.validationChanged.emit()

    def set_validation_error(self, message: str) -> None:
        self._validation_text = str(message or "")
        self.validationChanged.emit()

    # ------------------------------------------------------------------
    # QML properties
    # ------------------------------------------------------------------
    @Property(bool, notify=formChanged)
    def isEditMode(self) -> bool:
        return self._form_mode == "edit"

    @Property(str, notify=formChanged)
    def projectName(self) -> str:
        return self._name

    @projectName.setter
    def projectName(self, value: str) -> None:
        if self._name != value:
            self._name = value
            self.formChanged.emit()

    @Property(str, notify=formChanged)
    def description(self) -> str:
        return self._description

    @description.setter
    def description(self, value: str) -> None:
        if self._description != value:
            self._description = value
            self.formChanged.emit()

    @Property(str, notify=formChanged)
    def adapterId(self) -> str:
        return self._adapter_id

    @adapterId.setter
    def adapterId(self, value: str) -> None:
        if self._adapter_id != value:
            self._adapter_id = value
            self.formChanged.emit()

    @Property(str, notify=formChanged)
    def sourceFolder(self) -> str:
        return self._source_folder

    @sourceFolder.setter
    def sourceFolder(self, value: str) -> None:
        if self._source_folder != value:
            self._source_folder = value
            self.formChanged.emit()

    @Property(str, notify=formChanged)
    def analysisFolder(self) -> str:
        return self._analysis_folder

    @analysisFolder.setter
    def analysisFolder(self, value: str) -> None:
        if self._analysis_folder != value:
            self._analysis_folder = value
            self.formChanged.emit()

    @Property(str, notify=formChanged)
    def derivedProjectPath(self) -> str:
        if self.isEditMode:
            return ""
        src = self._source_folder.strip()
        if not src:
            return ""
        name = self._name.strip() or "<project_name>"
        return str(Path(src) / "projects" / name)

    @Property(str, notify=validationChanged)
    def validationText(self) -> str:
        return self._validation_text

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot()
    def browseSourceFolder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            None, self.tr("Select Data Source Folder"), self._source_folder or ""
        )
        if selected:
            self.sourceFolder = selected

    @Slot()
    def browseAnalysisFolder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            None, self.tr("Select Analysis Output Folder"), self._analysis_folder or ""
        )
        if selected:
            self.analysisFolder = selected

    @Slot()
    def cancel(self) -> None:
        self.back_requested.emit()

    @Slot()
    def submit(self) -> None:
        name = self._name.strip()
        if not name:
            self.set_validation_error(self.tr("Please enter a project name."))
            return
        self.set_validation_error("")
        src_text = self._source_folder.strip()
        ana_text = self._analysis_folder.strip()
        src_path = Path(src_text).expanduser().resolve() if src_text else Path()
        ana_path = Path(ana_text).expanduser().resolve() if ana_text else Path()

        if self._form_mode == "edit":
            draft = ProjectEditDraft(
                project_id=self._editing_project_id or "",
                name=name,
                description=self._description.strip(),
                current_workspace_root=self._editing_workspace_root or Path(),
                destination_workspace_root=ana_path,
                adapter_id=self._adapter_id or "sol_glasses",
                source_parent=src_path if src_text else None,
            )
            self.project_edit_submitted.emit(draft)
        else:
            draft = CreateProjectDraft(
                name=name,
                description=self._description.strip(),
                analysis_root=ana_path,
                adapter_id=self._adapter_id or "sol_glasses",
                source_parent=src_path,
                storage_mode="relative_link",
            )
            self.quick_check_requested.emit(draft)


class ProjectSelectionViewModel(PageViewModel):
    """View-model preserving ``ProjectSelectionPage``'s contract."""

    project_confirmed = Signal(str)
    project_delete_requested = Signal(str)
    project_rename_requested = Signal(str, str)
    project_edit_requested = Signal(str)
    settings_requested = Signal()
    route_requested = Signal(str)
    open_other_project_requested = Signal()
    create_project_requested = Signal()

    projectsChanged = Signal()
    selectionChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._projects: list[ProjectView] = []
        self._active_project_id: str | None = None
        self._selected_row = -1
        self._table_model = SimpleTableModel(
            ["PROJECT", self.tr("PROJECT ID"), "RECORDINGS", self.tr("CREATED (UTC)")], [], self
        )

    def project_path_for_id(self, project_id: str) -> Path | None:
        for p in self._projects:
            if p.project_id == project_id and p.project_path:
                return Path(p.project_path).expanduser().resolve()
        return None

    def set_projects(
        self,
        projects: list[Any],
        *,
        active_project_id: str | None = None,
    ) -> None:
        self._projects = list(projects or ())
        self._active_project_id = active_project_id
        rows: list[list[str]] = []
        self._selected_row = -1
        for idx, p in enumerate(self._projects):
            created = p.created_at_utc.isoformat().replace("+00:00", "Z")
            rows.append([p.name, p.project_id, str(p.recording_count), created])
            if p.project_id == active_project_id:
                self._selected_row = idx
        self._table_model.setRows(rows)
        self.projectsChanged.emit()
        self.selectionChanged.emit()

    @Property(QObject, notify=projectsChanged)
    def tableModel(self) -> SimpleTableModel:
        return self._table_model

    @Property(int, notify=selectionChanged)
    def selectedRow(self) -> int:
        return self._selected_row

    @Property(str, notify=selectionChanged)
    def selectedProjectId(self) -> str:
        if 0 <= self._selected_row < len(self._projects):
            return self._projects[self._selected_row].project_id
        return ""

    @Property(str, notify=selectionChanged)
    def selectedProjectName(self) -> str:
        """Name of the selected project (shown in the delete confirmation)."""
        if 0 <= self._selected_row < len(self._projects):
            return str(self._projects[self._selected_row].name or "")
        return ""

    @Property(str, notify=selectionChanged)
    def selectedProjectPath(self) -> str:
        """Folder of the selected project (shown in the delete confirmation)."""
        if 0 <= self._selected_row < len(self._projects):
            return str(getattr(self._projects[self._selected_row], "project_path", "") or "")
        return ""

    @Slot(int)
    def selectRow(self, row: int) -> None:
        if 0 <= row < len(self._projects):
            self._selected_row = row
            self.selectionChanged.emit()

    def _selection_block_reason(self) -> str:
        """Guard key when Open / Edit / Delete have no project selected, else ""."""
        if self.selectedProjectId:
            return ""
        return "select_project" if self._projects else "no_projects"

    @Property(bool, notify=selectionChanged)
    def selectionBlocked(self) -> bool:
        return bool(self._selection_block_reason())

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == "select_project":
            return (
                self.tr("Select a project first"),
                self.tr(
                    "Click a project in the list. Open project, Edit and Delete act on the "
                    "selected project."
                ),
            )
        if key == "no_projects":
            return (
                self.tr("Create or open a project first"),
                self.tr(
                    "This workspace has no projects yet. Use \"+ New project\" to create one, or "
                    "\"Open other…\" to open a project folder."
                ),
            )
        return super()._guard_text(key)

    @Slot()
    def openSelected(self) -> None:
        if reason := self._selection_block_reason():
            self._show_guard(reason)
            return
        pid = self.selectedProjectId
        if pid:
            self.project_confirmed.emit(pid)

    @Slot()
    def editSelected(self) -> None:
        if reason := self._selection_block_reason():
            self._show_guard(reason)
            return
        pid = self.selectedProjectId
        if pid:
            self.project_edit_requested.emit(pid)

    @Slot()
    def deleteSelected(self) -> None:
        # A blocked Delete only shows the hint: nothing is emitted without a selection.
        if reason := self._selection_block_reason():
            self._show_guard(reason)
            return
        pid = self.selectedProjectId
        if pid:
            self.project_delete_requested.emit(pid)

    @Slot()
    def createNewProject(self) -> None:
        self.create_project_requested.emit()

    @Slot()
    def openOtherProject(self) -> None:
        self.open_other_project_requested.emit()
