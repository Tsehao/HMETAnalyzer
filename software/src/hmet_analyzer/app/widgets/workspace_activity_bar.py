"""Reusable shared activity control for the application footer.

The main window owns one :class:`WorkspaceActivityBar`.  Pages and backends do
not need to know how the footer is laid out: they publish a task snapshot,
update it as work advances, and finish/remove it when the work is done.  The
bar keeps a small task registry so a second backend can report progress
without destroying the first task's state.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from uuid import uuid4

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from hmet_analyzer.app.widgets.style_state import set_style_property, set_style_properties
from hmet_analyzer.application.dto.common import ProgressView
from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP


_KEEP = object()


@dataclass
class _WorkspaceTask:
    """Internal mutable snapshot for one page/backend activity item."""

    task_id: str
    workspace: str
    message: str
    progress: int | None
    status: str
    project_name: str | None
    recording_label: str | None
    details: str
    sequence: int
    # Wall-clock seconds; ended_at stays 0 while the task is active.
    started_at: float = 0.0
    ended_at: float = 0.0


class WorkspaceActivityBar(QFrame):
    """Shared bottom workspace control for task and backend progress.

    Public task API
    ---------------
    ``start_task``/``publish_task`` creates a task and makes it visible.
    ``update_task`` changes its recording, message, progress, or status.  Use
    ``finish_task``, ``fail_task``, ``cancel_task`` and ``remove_task`` for
    terminal lifecycle transitions.  ``update_progress`` is a compatibility
    adapter for the application's existing ``ProgressView`` snapshots.

    The widget intentionally renders one compact row.  When several tasks are
    registered, the newest running task wins; once all tasks are idle, the
    latest task remains visible until its owner calls ``remove_task`` or
    ``clear_tasks``.  This gives other pages a stable place to publish status
    without adding page-local progress cards.
    """

    task_started = Signal(str)
    task_updated = Signal(str, object)
    task_finished = Signal(str)
    task_removed = Signal(str)
    details_toggled = Signal(bool)

    _ACTIVE_STATUSES = frozenset({"running", "cancelling"})
    _STATUS_LABELS = {
        "idle": QT_TRANSLATE_NOOP("_WorkspaceTask", "Idle"),
        "running": QT_TRANSLATE_NOOP("_WorkspaceTask", "Running"),
        "cancelling": QT_TRANSLATE_NOOP("_WorkspaceTask", "Cancelling"),
        "succeeded": QT_TRANSLATE_NOOP("_WorkspaceTask", "Done"),
        "success": QT_TRANSLATE_NOOP("_WorkspaceTask", "Done"),
        "completed": QT_TRANSLATE_NOOP("_WorkspaceTask", "Done"),
        "failed": QT_TRANSLATE_NOOP("_WorkspaceTask", "Failed"),
        "error": QT_TRANSLATE_NOOP("_WorkspaceTask", "Error"),
        "warning": QT_TRANSLATE_NOOP("_WorkspaceTask", "Warning"),
        "ready": QT_TRANSLATE_NOOP("_WorkspaceTask", "Ready"),
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("workspaceActivityBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(38)

        self._tasks: dict[str, _WorkspaceTask] = {}
        self._active_task_id: str | None = None
        self._sequence = 0
        self._workspace = QCoreApplication.translate("_WorkspaceTask", "Analysis")
        self._workspace_prefix = QCoreApplication.translate("_WorkspaceTask", "Workspace")
        self._project_name: str | None = None
        self._base_message = ""
        self._base_status = "idle"
        self._details_expanded = False

        self._build_ui()
        self._render()

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 3, 8, 3)
        layout.setSpacing(10)

        self.workspace_label = QLabel()
        self.workspace_label.setObjectName("workspaceActivityWorkspace")
        self.workspace_label.setMinimumWidth(90)
        self.workspace_label.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Preferred,
        )
        layout.addWidget(self.workspace_label)

        divider = QLabel("|")
        divider.setObjectName("workspaceActivityDivider")
        layout.addWidget(divider)

        self.recording_label = QLabel()
        self.recording_label.setObjectName("workspaceActivityRecording")
        self.recording_label.setMinimumWidth(120)
        self.recording_label.setMaximumWidth(230)
        self.recording_label.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Preferred,
        )
        self.recording_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.recording_label.setAccessibleName(QCoreApplication.translate("_WorkspaceTask", "Recording being processed"))
        layout.addWidget(self.recording_label)

        self.message_label = QLabel()
        self.message_label.setObjectName("workspaceActivityMessage")
        self.message_label.setMinimumWidth(120)
        self.message_label.setToolTip(QCoreApplication.translate("_WorkspaceTask", "Current workspace task information"))
        self.message_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        # ``label`` is kept as the old GlobalTaskIndicator compatibility name.
        self.label = self.message_label
        layout.addWidget(self.message_label, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("workspaceActivityProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedWidth(168)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setAccessibleName(QCoreApplication.translate("_WorkspaceTask", "Workspace task progress"))
        layout.addWidget(self.progress_bar)

        self.percent_label = QLabel()
        self.percent_label.setObjectName("workspaceActivityPercent")
        self.percent_label.setFixedWidth(42)
        self.percent_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.percent_label.setAccessibleName(QCoreApplication.translate("_WorkspaceTask", "Current task progress percentage"))
        layout.addWidget(self.percent_label)

        self.state_label = QLabel()
        self.state_label.setObjectName("workspaceActivityStatus")
        self.state_label.setMinimumWidth(72)
        self.state_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.status_label = self.state_label
        layout.addWidget(self.state_label)

        self.project_label = QLabel()
        self.project_label.setObjectName("workspaceActivityProject")
        self.project_label.setMinimumWidth(70)
        self.project_label.setMaximumWidth(210)
        self.project_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.project_label.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Preferred,
        )
        layout.addWidget(self.project_label)

        self.arrow_button = QToolButton()
        self.arrow_button.setObjectName("workspaceActivityArrow")
        self.arrow_button.setCheckable(True)
        self.arrow_button.setAutoRaise(True)
        self.arrow_button.setFixedSize(24, 28)
        self.arrow_button.setAccessibleName(QCoreApplication.translate("_WorkspaceTask", "Expand workspace task details"))
        self.arrow_button.setToolTip(QCoreApplication.translate("_WorkspaceTask", "Expand workspace task details"))
        self.arrow_button.toggled.connect(self._on_details_toggled)
        layout.addWidget(self.arrow_button)

    # ------------------------------------------------------------------
    # Context API
    # ------------------------------------------------------------------
    def set_workspace(self, workspace: str, *, prefix: str | None = None) -> None:
        """Set the workspace name displayed at the left of the row."""
        value = str(workspace).strip()
        if value:
            self._workspace = value
        if prefix is not None and str(prefix).strip():
            self._workspace_prefix = str(prefix).strip()
        self._render()

    set_workspace_name = set_workspace

    def set_project_name(self, name: str | None) -> None:
        """Set the project context used by the footer and future tasks."""
        value = str(name).strip() if name else ""
        self._project_name = value or None
        for task in self._tasks.values():
            if task.project_name is None:
                task.project_name = self._project_name
        self._render()

    def set_state(self, state: str) -> None:
        """Set the idle/base state for shell-level status updates."""
        self._base_status = self._normalise_status(state)
        if self._selected_task() is None:
            self._render()

    set_status = set_state

    # ------------------------------------------------------------------
    # Task lifecycle API
    # ------------------------------------------------------------------
    def start_task(
        self,
        task_id: str | None = None,
        *,
        workspace: str | None = None,
        message: str | None = None,
        progress: int | None = 0,
        status: str = "running",
        project_name: str | None = None,
        recording_label: str | None = None,
        details: str = "",
    ) -> str:
        """Create or replace a task and make it the visible task."""
        resolved_id = str(task_id or f"workspace_task_{uuid4().hex[:8]}")
        self._sequence += 1
        self._tasks[resolved_id] = _WorkspaceTask(
            task_id=resolved_id,
            workspace=str(workspace or self._workspace),
            message=str(message or "").strip() or QCoreApplication.translate("_WorkspaceTask", "Running"),
            progress=self._normalise_progress(progress),
            status=self._normalise_status(status),
            project_name=(
                str(project_name).strip()
                if project_name is not None and str(project_name).strip()
                else self._project_name
            ),
            recording_label=(
                str(recording_label).strip()
                if recording_label is not None and str(recording_label).strip()
                else None
            ),
            details=str(details or "").strip(),
            sequence=self._sequence,
            started_at=time.time(),
        )
        self._active_task_id = resolved_id
        self._reset_arrow()
        self._render()
        self.task_started.emit(resolved_id)
        return resolved_id

    def publish_task(
        self,
        task_id: str,
        *,
        workspace: str | None = None,
        message: str | None = None,
        progress: int | None = 0,
        status: str = "running",
        project_name: str | None = None,
        recording_label: str | None = None,
        details: str = "",
    ) -> str:
        """Named alias for callers that publish backend work items."""
        return self.start_task(
            task_id,
            workspace=workspace,
            message=message,
            progress=progress,
            status=status,
            project_name=project_name,
            recording_label=recording_label,
            details=details,
        )

    def update_task(
        self,
        task_id: str,
        *,
        workspace: str | None = None,
        message: str | None = None,
        progress: int | None | object = _KEEP,
        status: str | None = None,
        project_name: str | None = None,
        recording_label: str | None = None,
        details: str | None = None,
    ) -> None:
        """Update a task; an unknown id is registered as a running task."""
        resolved_id = str(task_id)
        task = self._tasks.get(resolved_id)
        if task is None:
            initial_progress = 0 if progress is _KEEP else self._normalise_progress(progress)
            self.start_task(
                resolved_id,
                workspace=workspace,
                message=message or QCoreApplication.translate("_WorkspaceTask", "Running"),
                progress=initial_progress,
                status=status or "running",
                project_name=project_name,
                recording_label=recording_label,
                details=details or "",
            )
            return

        self._sequence += 1
        task.sequence = self._sequence
        if workspace is not None and str(workspace).strip():
            task.workspace = str(workspace).strip()
        if message is not None:
            task.message = str(message).strip() or QCoreApplication.translate("_WorkspaceTask", "Text to display")
        if progress is not _KEEP:
            task.progress = self._normalise_progress(progress)
        if status is not None:
            task.status = self._normalise_status(status)
            if task.status in self._ACTIVE_STATUSES or task.status == "queued":
                task.ended_at = 0.0
            elif not task.ended_at:
                task.ended_at = time.time()
        if project_name is not None:
            task.project_name = str(project_name).strip() or None
        if recording_label is not None:
            task.recording_label = str(recording_label).strip() or None
        if details is not None:
            task.details = str(details).strip()
        self._active_task_id = resolved_id
        self._render()
        self.task_updated.emit(resolved_id, self.task_snapshot(resolved_id))

    def set_task_state(
        self,
        task_id: str,
        state: str,
        *,
        message: str | None = None,
    ) -> None:
        """Update only the lifecycle state of a registered task."""
        self.update_task(task_id, status=state, message=message)

    def finish_task(
        self,
        task_id: str,
        *,
        message: str | None = None,
        progress: int | None = 100,
        status: str = "idle",
        details: str | None = None,
    ) -> None:
        """Keep a completed task visible while returning its status to idle."""
        self.update_task(
            task_id,
            message=message if message is not None else QCoreApplication.translate("_WorkspaceTask", "Run finished"),
            progress=progress,
            status=status,
            details=details,
        )
        self.task_finished.emit(str(task_id))

    def fail_task(
        self,
        task_id: str,
        *,
        message: str | None = None,
        details: str | None = None,
    ) -> None:
        """Mark a task as failed and leave the failure visible for retry."""
        self.update_task(
            task_id,
            message=message if message is not None else QCoreApplication.translate("_WorkspaceTask", "Run failed"),
            status="error",
            details=details,
        )

    def cancel_task(self, task_id: str, *, message: str | None = None) -> None:
        """Mark a task as cancelled without hiding the shared control."""
        if message is None:
            message = QCoreApplication.translate("_WorkspaceTask", "Cancelled")
        self.update_task(task_id, message=message, status="idle", progress=0)

    def remove_task(self, task_id: str) -> None:
        """Remove one task and reveal the newest remaining task, if any."""
        resolved_id = str(task_id)
        if resolved_id not in self._tasks:
            return
        del self._tasks[resolved_id]
        if self._active_task_id == resolved_id:
            self._active_task_id = None
        self._render()
        self.task_removed.emit(resolved_id)

    def clear_tasks(self) -> None:
        """Remove all published tasks and restore the idle row."""
        removed = tuple(self._tasks)
        self._tasks.clear()
        self._active_task_id = None
        self._reset_arrow()
        self._render()
        for task_id in removed:
            self.task_removed.emit(task_id)

    clear = clear_tasks

    def set_active_task(self, task_id: str | None) -> None:
        """Select one retained task for display without changing its state."""
        resolved_id = str(task_id) if task_id is not None else None
        if resolved_id is not None and resolved_id not in self._tasks:
            return
        self._active_task_id = resolved_id
        self._render()

    def set_idle(self, task_id: str | None = None) -> None:
        """Compatibility helper that marks the visible task as idle."""
        resolved_id = str(task_id) if task_id is not None else self._active_task_id
        if resolved_id and resolved_id in self._tasks:
            self.update_task(resolved_id, status="idle")
            return
        self._base_status = "idle"
        self._render()

    # ------------------------------------------------------------------
    # Existing ProgressView adapter and inspection helpers
    # ------------------------------------------------------------------
    def update_progress(self, view: ProgressView) -> None:
        """Render an existing controller ``ProgressView`` in this footer."""
        task_id = str(view.task_id)
        formatted_message = (
            f"[{view.stage}] {view.message}" if str(view.stage).strip() else str(view.message)
        ).strip()
        if task_id not in self._tasks:
            self.start_task(
                task_id,
                workspace=self._workspace,
                message=formatted_message or QCoreApplication.translate("_WorkspaceTask", "Running"),
                progress=None if view.total is None else int(view.percent),
                status="running",
            )
            return
        self.update_task(
            task_id,
            message=formatted_message or QCoreApplication.translate("_WorkspaceTask", "Running"),
            progress=None if view.total is None else int(view.percent),
            status="running",
        )

    def task_ids(self) -> tuple[str, ...]:
        """Return currently retained task ids for diagnostics and integrations."""
        return tuple(self._tasks)

    @property
    def active_task_id(self) -> str | None:
        return self._active_task_id

    def task_snapshot(self, task_id: str) -> dict[str, object] | None:
        """Return a serialisable task snapshot for another UI surface."""
        task = self._tasks.get(str(task_id))
        if task is None:
            return None
        return {
            "task_id": task.task_id,
            "workspace": task.workspace,
            "message": task.message,
            "progress": task.progress,
            "status": task.status,
            "project_name": task.project_name,
            "recording_label": task.recording_label,
            "details": task.details,
            "started_at": task.started_at,
            "ended_at": task.ended_at,
        }

    # ------------------------------------------------------------------
    # Arrow/detail affordance
    # ------------------------------------------------------------------
    def _on_details_toggled(self, checked: bool) -> None:
        self._details_expanded = bool(checked)
        self.arrow_button.setText("↑" if checked else "↓")
        task = self._selected_task()
        if task is not None and task.details:
            self.arrow_button.setToolTip(task.details if checked else QCoreApplication.translate("_WorkspaceTask", "Expand workspace task details"))
        self.details_toggled.emit(bool(checked))

    def _reset_arrow(self) -> None:
        self._details_expanded = False
        self.arrow_button.blockSignals(True)
        self.arrow_button.setChecked(False)
        self.arrow_button.setText("↓")
        self.arrow_button.blockSignals(False)

    # ------------------------------------------------------------------
    # Rendering helpers
    # ------------------------------------------------------------------
    def _selected_task(self) -> _WorkspaceTask | None:
        active = self._tasks.get(self._active_task_id or "")
        running = [
            task for task in self._tasks.values() if task.status in self._ACTIVE_STATUSES
        ]
        if running:
            return max(running, key=lambda task: task.sequence)
        if active is not None:
            candidate = active
        elif self._tasks:
            candidate = max(self._tasks.values(), key=lambda task: task.sequence)
        else:
            candidate = None
        # A completed item from another route is historical status, not the
        # context of the page currently being shown. Hiding it avoids a stale
        # single-recording label (for example SYNC-4) following the user into
        # the project-wide Results workspace.
        if candidate is not None and candidate.workspace != self._workspace:
            return None
        if candidate is not None:
            return candidate
        return None

    def _render(self) -> None:
        task = self._selected_task()
        self.workspace_label.setText(f"{self._workspace_prefix}：{task.workspace if task else self._workspace}")

        if task is None:
            message = self._base_message
            status = self._base_status
            progress = 0
            project_name = self._project_name
            has_task = False
            details = ""
        else:
            message = task.message or self._base_message
            status = task.status
            progress = task.progress
            project_name = task.project_name or self._project_name
            has_task = True
            details = task.details

        self.message_label.setText(message)
        self.message_label.setToolTip(details or QCoreApplication.translate("_WorkspaceTask", "Current workspace task information"))
        recording_label = task.recording_label if task is not None else None
        self.recording_label.setText(recording_label or "")
        self.recording_label.setToolTip(recording_label or QCoreApplication.translate("_WorkspaceTask", "Recording being processed"))
        self.recording_label.setVisible(bool(recording_label))
        self._set_progress(progress, has_task=has_task)
        display_progress = self._normalise_progress(progress)
        self.percent_label.setText(
            f"{display_progress}%" if display_progress is not None else "—"
        )
        self.percent_label.setVisible(has_task)
        self._set_status(status)
        self.project_label.setText(project_name or "")
        self.project_label.setVisible(bool(project_name))
        self.arrow_button.setVisible(has_task)
        if has_task and not self._details_expanded:
            self.arrow_button.setText("↓")
            self.arrow_button.setToolTip(QCoreApplication.translate("_WorkspaceTask", "Expand workspace task details"))
        elif not has_task:
            self._reset_arrow()

    def _set_progress(self, progress: int | None, *, has_task: bool) -> None:
        set_style_properties(
            self.progress_bar,
            {"active": bool(has_task), "indeterminate": progress is None},
        )
        if progress is None:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(self._normalise_progress(progress) or 0)

    def _set_status(self, status: str) -> None:
        normalised = self._normalise_status(status)
        label = QCoreApplication.translate(
            "_WorkspaceTask", self._STATUS_LABELS.get(normalised, normalised or "Idle")
        )
        self.state_label.setText(f"● {label}")
        set_style_property(self.state_label, "status", normalised)
        self.state_label.setAccessibleName(QCoreApplication.translate("_WorkspaceTask", "Workspace status: {label}").format(label=label))

    @staticmethod
    def _normalise_status(status: str | None) -> str:
        return str(status or "idle").strip().lower() or "idle"

    @staticmethod
    def _normalise_progress(progress: int | float | None | object) -> int | None:
        if progress is None:
            return None
        try:
            return max(0, min(100, int(round(float(progress)))))
        except (TypeError, ValueError, OverflowError):
            return 0
