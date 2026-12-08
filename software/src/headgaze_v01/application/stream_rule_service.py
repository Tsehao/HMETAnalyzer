"""Bind the same kind of file in many recordings with one project rule (B5).

The rule says where the file is and how to read it (see
:mod:`stream_binding_rules`). This service

- builds a rule from a binding the user made by hand,
- finds each recording's file (cheap, file names only),
- checks each found file the way the binding dialog does (converts into a
  temporary folder; the recording is not changed),
- binds the files the user accepted, one recording after another,
- applies saved rules to newly imported recordings, only where the stream is
  still missing and the check is clean.

Every binding goes through :class:`StreamBindingService`, so stale results,
marker revisions and the sync-result rule for external video work as for a
binding made by hand. Long loops take ``should_cancel`` and ``on_progress``;
the caller runs them off the GUI thread.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.stream_alignment import ClockAlignment
from headgaze_v01.application.stream_binding_rules import (
    StreamRule,
    StreamRuleError,
    load_stream_rules,
    match_rule,
    pattern_parts,
    suggest_pattern,
    write_stream_rules,
)
from headgaze_v01.application.stream_binding_service import StreamBindingService, _error
from headgaze_v01.application.stream_bindings import (
    STREAM_EXTERNAL_VIDEO,
    load_stream_bindings,
    resolve_stream,
)
from headgaze_v01.application.stream_conversion import StreamProfile
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP
from headgaze_v01.domain.validation import utc_now_iso

ProgressCallback = Callable[[int, int], None]
CancelCheck = Callable[[], bool]

# Warnings that keep a saved rule from binding a new recording on its own.
_AUTO_SKIP_ISSUES = frozenset({"low_overlap", "rate_implausible"})


@dataclass(frozen=True)
class RuleMatch:
    recording_id: str
    participant_id: str
    # The stream's status now: native, bound, missing, detached or broken.
    current_status: str
    # no_match, ambiguous (several files) or found.
    status: str
    files: tuple[str, ...] = ()
    # The found file is the one bound now, read the same way.
    unchanged: bool = False


@dataclass(frozen=True)
class RuleCheck:
    recording_id: str
    participant_id: str
    current_status: str
    # no_match, ambiguous, unchanged, ready, warning, blocked or error.
    status: str
    files: tuple[str, ...] = ()
    file: str | None = None
    issues: tuple[str, ...] = ()
    dependents: tuple[str, ...] = ()
    rows_in_recording: int | None = None
    inside_ratio: float | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class RuleOutcome:
    recording_id: str
    # bound, skipped or failed.
    status: str
    file: str | None = None
    # Why it was skipped or failed: no_match, ambiguous, unchanged, not_missing,
    # check_warning, cancelled, or an error code.
    reason: str | None = None
    message: str | None = None


def _code(error: HeadGazeError) -> str:
    return str(getattr(error.code, "value", error.code))


class StreamRuleService:
    """Save, match, check and apply the project's stream rules."""

    def __init__(self, store: Any, bindings: StreamBindingService) -> None:
        self._store = store
        self._bindings = bindings

    # ------------------------------------------------------------- rules

    def _project_dir(self, project_id: str) -> Path:
        return Path(self._store.project_path(project_id))

    def list_rules(self, project_id: str) -> list[StreamRule]:
        return list(load_stream_rules(self._project_dir(project_id)).rules.values())

    def _checked_rule(self, rule: StreamRule) -> StreamRule:
        try:
            pattern_parts(rule)
        except StreamRuleError as error:
            raise _error(
                ErrorCode.INVALID_ARGUMENT,
                QT_TRANSLATE_NOOP("HeadGazeCore", "The file pattern cannot be used: {reason}"),
                reason=str(error),
                code=error.code,
            ) from error
        if rule.role == STREAM_EXTERNAL_VIDEO:
            return rule.model_copy(update={"profile": None, "alignment": None})
        try:
            StreamProfile.model_validate(rule.profile or {})
            alignment = ClockAlignment.model_validate(rule.alignment or {})
        except ValueError as error:
            raise _error(
                ErrorCode.INVALID_ARGUMENT,
                QT_TRANSLATE_NOOP("HeadGazeCore", "Choose the columns and how the times match the recording first."),
            ) from error
        # A typed UTC start belongs to one recording; each recording reads its own.
        stored = alignment.model_dump(mode="json")
        stored.pop("session_start_utc", None)
        return rule.model_copy(update={"alignment": stored})

    def save_rule(self, project_id: str, rule: StreamRule) -> StreamRule:
        checked = self._checked_rule(rule).model_copy(update={"saved_at_utc": utc_now_iso()})
        project_dir = self._project_dir(project_id)
        rules = load_stream_rules(project_dir)
        write_stream_rules(
            self._store, project_dir, rules.model_copy(update={"rules": {**rules.rules, checked.role: checked}})
        )
        return checked

    def delete_rule(self, project_id: str, role: str) -> None:
        project_dir = self._project_dir(project_id)
        rules = load_stream_rules(project_dir)
        if role in rules.rules:
            kept = {key: value for key, value in rules.rules.items() if key != role}
            write_stream_rules(self._store, project_dir, rules.model_copy(update={"rules": kept}))

    def rule_from_binding(self, project_id: str, recording_id: str, role: str) -> StreamRule:
        """A rule that finds this recording's bound file again, read the same way."""
        recording_dir = self._bindings._recording_dir(project_id, recording_id)
        binding = load_stream_bindings(recording_dir).bindings.get(role)
        if binding is None or binding.state != "bound" or not binding.relative_path:
            raise _error(
                ErrorCode.INVALID_ARGUMENT,
                QT_TRANSLATE_NOOP("HeadGazeCore", "Bind a file in this recording first; the rule is made from it."),
            )
        base, pattern = suggest_pattern(
            file_path=recording_dir / binding.relative_path,
            recording_dir=recording_dir,
            workspace_root=Path(self._store.workspace_root),
            participant_id=self._participant(recording_dir),
            recording_id=recording_id,
        )
        profile = binding.profile or {}
        return self._checked_rule(
            StreamRule(role=role, base=base, pattern=pattern, profile=profile.get("table"), alignment=profile.get("alignment"))
        )

    # ---------------------------------------------------------- matching

    @staticmethod
    def _participant(recording_dir: Path) -> str:
        try:
            manifest = json.loads((recording_dir / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        return str(manifest.get("participant_id") or "") if isinstance(manifest, dict) else ""

    def _recording_ids(self, project_id: str, recording_ids: Iterable[str] | None) -> list[str]:
        if recording_ids is not None:
            return list(dict.fromkeys(recording_ids))
        root = Path(self._store.recordings_dir(project_id))
        return sorted(
            child.name for child in root.iterdir() if child.is_dir() and (child / "manifest.json").is_file()
        )

    @staticmethod
    def _same_as_bound(recording_dir: Path, rule: StreamRule, path: Path) -> bool:
        binding = load_stream_bindings(recording_dir).bindings.get(rule.role)
        if binding is None or binding.state != "bound" or not binding.relative_path:
            return False
        if Path(os.path.abspath(recording_dir / binding.relative_path)) != path:
            return False
        if rule.role == STREAM_EXTERNAL_VIDEO:
            return True
        stored = dict(binding.profile.get("alignment") or {})
        stored.pop("session_start_utc", None)
        return binding.profile.get("table") == rule.profile and stored == rule.alignment

    def _match_one(self, project_id: str, recording_id: str, rule: StreamRule) -> RuleMatch:
        recording_dir = self._bindings._recording_dir(project_id, recording_id)
        participant = self._participant(recording_dir)
        current = resolve_stream(recording_dir, rule.role).status
        files = match_rule(
            rule,
            recording_dir=recording_dir,
            workspace_root=Path(self._store.workspace_root),
            participant_id=participant,
            recording_id=recording_id,
        )
        status = "found" if len(files) == 1 else ("ambiguous" if files else "no_match")
        unchanged = status == "found" and self._same_as_bound(recording_dir, rule, files[0])
        return RuleMatch(
            recording_id=recording_id,
            participant_id=participant,
            current_status=current,
            status=status,
            files=tuple(str(path) for path in files),
            unchanged=unchanged,
        )

    def match(self, project_id: str, rule: StreamRule, recording_ids: Iterable[str] | None = None) -> list[RuleMatch]:
        """Find each recording's file by name only; nothing is read or changed."""
        rule = self._checked_rule(rule)
        return [self._match_one(project_id, recording_id, rule) for recording_id in self._recording_ids(project_id, recording_ids)]

    # ----------------------------------------------------------- checking

    @staticmethod
    def _chosen_file(found: RuleMatch, files: dict[str, str] | None) -> str | None:
        """The user's pick for this row, else the single match."""
        picked = (files or {}).get(found.recording_id)
        if picked:
            return str(Path(os.path.abspath(picked)))
        return found.files[0] if found.status == "found" else None

    def _check_one(self, project_id: str, rule: StreamRule, found: RuleMatch, file: str | None) -> RuleCheck:
        base = {
            "recording_id": found.recording_id,
            "participant_id": found.participant_id,
            "current_status": found.current_status,
            "files": found.files,
            "file": file,
        }
        if file is None:
            return RuleCheck(status=found.status, **base)
        recording_dir = self._bindings._recording_dir(project_id, found.recording_id)
        if self._same_as_bound(recording_dir, rule, Path(file)):
            return RuleCheck(status="unchanged", **base)
        try:
            if rule.role == STREAM_EXTERNAL_VIDEO:
                self._bindings.inspect_file(project_id, found.recording_id, rule.role, file)
                dependents = self._bindings.dependents(project_id, found.recording_id, rule.role)
                return RuleCheck(status="ready", dependents=dependents, **base)
            preview = self._bindings.preview(
                project_id,
                found.recording_id,
                rule.role,
                file,
                StreamProfile.model_validate(rule.profile),
                ClockAlignment.model_validate(rule.alignment),
            )
        except HeadGazeError as error:
            return RuleCheck(status="error", error_code=_code(error), **base)
        check = preview.check
        status = "blocked" if check.blocking else ("warning" if check.issues else "ready")
        return RuleCheck(
            status=status,
            issues=tuple(issue.code for issue in check.issues),
            dependents=preview.dependents,
            rows_in_recording=check.rows_in_recording,
            inside_ratio=check.inside_ratio,
            **base,
        )

    def preview(
        self,
        project_id: str,
        rule: StreamRule,
        recording_ids: Iterable[str] | None = None,
        *,
        files: dict[str, str] | None = None,
        should_cancel: CancelCheck | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> list[RuleCheck]:
        """Check the file of each recording; stops early when cancelled."""
        rule = self._checked_rule(rule)
        ids = self._recording_ids(project_id, recording_ids)
        checks: list[RuleCheck] = []
        for index, recording_id in enumerate(ids):
            if should_cancel is not None and should_cancel():
                break
            found = self._match_one(project_id, recording_id, rule)
            checks.append(self._check_one(project_id, rule, found, self._chosen_file(found, files)))
            if on_progress is not None:
                on_progress(index + 1, len(ids))
        return checks

    # ------------------------------------------------------------ binding

    def _bind(self, project_id: str, recording_id: str, rule: StreamRule, file: str, accept_stale: bool) -> RuleOutcome:
        try:
            if rule.role == STREAM_EXTERNAL_VIDEO:
                self._bindings.bind(project_id, recording_id, rule.role, file, origin="rule")
            else:
                self._bindings.bind(
                    project_id,
                    recording_id,
                    rule.role,
                    file,
                    StreamProfile.model_validate(rule.profile),
                    ClockAlignment.model_validate(rule.alignment),
                    accept_stale=accept_stale,
                    origin="rule",
                )
        except HeadGazeError as error:
            return RuleOutcome(recording_id, "failed", file=file, reason=_code(error), message=str(error.message))
        return RuleOutcome(recording_id, "bound", file=file)

    def apply(
        self,
        project_id: str,
        rule: StreamRule,
        recording_ids: Iterable[str],
        *,
        files: dict[str, str] | None = None,
        accept_stale: bool = False,
        should_cancel: CancelCheck | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> list[RuleOutcome]:
        """Bind the rule's file in each listed recording; one failure does not stop the rest."""
        rule = self._checked_rule(rule)
        ids = self._recording_ids(project_id, recording_ids)
        outcomes: list[RuleOutcome] = []
        for index, recording_id in enumerate(ids):
            if should_cancel is not None and should_cancel():
                outcomes.extend(RuleOutcome(rest, "skipped", reason="cancelled") for rest in ids[index:])
                break
            found = self._match_one(project_id, recording_id, rule)
            file = self._chosen_file(found, files)
            if file is None:
                outcomes.append(RuleOutcome(recording_id, "skipped", reason=found.status))
            elif self._same_as_bound(self._bindings._recording_dir(project_id, recording_id), rule, Path(file)):
                outcomes.append(RuleOutcome(recording_id, "skipped", file=file, reason="unchanged"))
            else:
                outcomes.append(self._bind(project_id, recording_id, rule, file, accept_stale))
            if on_progress is not None:
                on_progress(index + 1, len(ids))
        return outcomes

    def apply_saved_rules(self, project_id: str, recording_ids: Iterable[str]) -> list[RuleOutcome]:
        """After an import: bind missing streams whose saved rule finds one clean file.

        Never raises for one recording; never replaces a device file, a binding
        or a stream the user detached; never marks results stale.
        """
        outcomes: list[RuleOutcome] = []
        ids = list(dict.fromkeys(recording_ids))
        for rule in self.list_rules(project_id):
            if not rule.auto_apply:
                continue
            try:
                rule = self._checked_rule(rule)
            except HeadGazeError:
                continue
            for recording_id in ids:
                try:
                    found = self._match_one(project_id, recording_id, rule)
                except (OSError, HeadGazeError) as error:
                    outcomes.append(RuleOutcome(recording_id, "failed", reason=type(error).__name__))
                    continue
                if found.current_status != "missing":
                    continue
                if found.status != "found":
                    outcomes.append(RuleOutcome(recording_id, "skipped", reason=found.status))
                    continue
                check = self._check_one(project_id, rule, found, found.files[0])
                if check.status == "error" or check.status == "blocked":
                    outcomes.append(RuleOutcome(recording_id, "failed", file=check.file, reason=check.error_code or "blocked"))
                    continue
                if set(check.issues) & _AUTO_SKIP_ISSUES or check.dependents:
                    outcomes.append(RuleOutcome(recording_id, "skipped", file=check.file, reason="check_warning"))
                    continue
                outcomes.append(self._bind(project_id, recording_id, rule, found.files[0], accept_stale=False))
        return outcomes


__all__ = ["RuleCheck", "RuleMatch", "RuleOutcome", "StreamRuleService"]
