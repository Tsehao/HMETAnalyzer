"""App side of the assistant: what it sees (page, project) and how its actions run.

``AskViewModel`` asks :meth:`AssistantActionBridge.context` for the current state when a
question is sent and calls :meth:`AssistantActionBridge.execute` for an action. Every
action goes through the same controls a user would press: page changes through
``ShellController.activate`` (so the route guards apply), event detection through the
Events page view model with the settings shown there.
"""

from __future__ import annotations

from typing import Any

from hmet_analyzer.agent.actions import PAGE_KEYS
from hmet_analyzer.agent.assistant import AssistantContext
from hmet_analyzer.infrastructure.logging.logger import log_event


class AssistantActionBridge:
    def __init__(self, shell: Any, bootstrap: Any) -> None:
        self._shell = shell
        self._bootstrap = bootstrap

    # -- what the assistant sees ----------------------------------------------------
    def context(self) -> AssistantContext:
        from hmet_analyzer.app.shell.shell_controller import LABELS, label

        key = str(getattr(self._shell, "currentKey", "") or "")
        state = getattr(self._bootstrap, "state", None)
        project_id = str(getattr(state, "active_project_id", "") or "")
        recording_id = str(getattr(state, "active_recording_id", "") or "")
        project_name = ""
        context = getattr(getattr(self._bootstrap, "project_context", None), "current_context", None)
        if project_id and context is not None:
            project_name = str(getattr(context, "name", "") or "")
        return AssistantContext(
            page_key=key,
            page_label=label(key) if key in LABELS else key,
            project_id=project_id,
            project_name=project_name,
            recording_id=recording_id,
        )

    # -- what it may do -------------------------------------------------------------
    def execute(self, name: str, args: dict[str, Any]) -> bool:
        log_event("agent.action_run", "Assistant action requested", action=name, args=dict(args))
        if name == "navigate_page":
            return self._open(str(args.get("page") or ""))
        if name == "run_event_detection":
            return self._run_event_detection(str(args.get("scope") or "checked"))
        return False

    def _open(self, key: str) -> bool:
        if key not in PAGE_KEYS:
            return False
        self._shell.activate(key)
        # A guard (no project open, unsaved settings) may keep the current page.
        return str(getattr(self._shell, "currentKey", "") or "") == key

    def _events_vm(self) -> Any:
        workspace = getattr(self._bootstrap, "analysis_workspace", None)
        page = getattr(workspace, "event_detection_page", None)
        return getattr(page, "vm", None)

    def _run_event_detection(self, scope: str) -> bool:
        if not self._open("events"):
            return False
        vm = self._events_vm()
        if vm is None or bool(getattr(vm, "taskRunning", False)):
            return False
        if scope == "all":
            vm.setCheckedIndexes(list(range(len(vm.recordings))))
        if not vm.checkedIndexes:
            return False  # nothing ticked: the page shows its own hint
        vm.runDetection()
        return True


__all__ = ["AssistantActionBridge"]
