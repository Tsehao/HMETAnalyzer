"""Port for project stream rules: match, check and bind in many recordings (B5).

``preview_rule`` and ``apply_rule`` read and convert files; callers run them
off the GUI thread and pass ``should_cancel`` / ``on_progress``.
"""

from __future__ import annotations

from typing import Callable, Protocol

from hmet_analyzer.application.dto.stream_binding import (
    StreamCandidateFileView,
    StreamInspectionView,
    StreamPreviewView,
    StreamRuleCheckView,
    StreamRuleOutcomeView,
    StreamRuleView,
    StreamStateView,
)


class StreamBindingPort(Protocol):
    # ---- one recording (B4); profile and alignment are plain JSON dicts
    def list_streams(self, project_id: str, recording_id: str) -> tuple[StreamStateView, ...]: ...

    def candidate_files(self, project_id: str, recording_id: str, role: str) -> tuple[StreamCandidateFileView, ...]: ...

    def inspect_file(self, project_id: str, recording_id: str, role: str, file_path: str) -> StreamInspectionView: ...

    def preview(
        self, project_id: str, recording_id: str, role: str, file_path: str, profile: dict, alignment: dict
    ) -> StreamPreviewView: ...

    def bind(
        self,
        project_id: str,
        recording_id: str,
        role: str,
        file_path: str,
        profile: dict | None = None,
        alignment: dict | None = None,
        *,
        accept_stale: bool = False,
    ) -> StreamStateView: ...

    def unbind(self, project_id: str, recording_id: str, role: str, *, accept_stale: bool = False) -> StreamStateView: ...

    def dependents(self, project_id: str, recording_id: str, role: str) -> tuple[str, ...]: ...

    def dismiss_stale(self, project_id: str, recording_id: str, role: str) -> StreamStateView: ...

    # ---- project rules (B5)
    def list_rules(self, project_id: str) -> tuple[StreamRuleView, ...]: ...

    def rule_from_binding(self, project_id: str, recording_id: str, role: str) -> StreamRuleView: ...

    def save_rule(self, project_id: str, rule: StreamRuleView) -> StreamRuleView: ...

    def delete_rule(self, project_id: str, role: str) -> None: ...

    def match_rule(
        self, project_id: str, rule: StreamRuleView, recording_ids: tuple[str, ...] | None = None
    ) -> tuple[StreamRuleCheckView, ...]: ...

    def preview_rule(
        self,
        project_id: str,
        rule: StreamRuleView,
        recording_ids: tuple[str, ...] | None = None,
        *,
        files: dict[str, str] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[StreamRuleCheckView, ...]: ...

    def apply_rule(
        self,
        project_id: str,
        rule: StreamRuleView,
        recording_ids: tuple[str, ...],
        *,
        files: dict[str, str] | None = None,
        accept_stale: bool = False,
        should_cancel: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[StreamRuleOutcomeView, ...]: ...

    def apply_saved_rules(self, project_id: str, recording_ids: tuple[str, ...]) -> tuple[StreamRuleOutcomeView, ...]: ...
