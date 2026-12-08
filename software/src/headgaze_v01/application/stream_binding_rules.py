"""Project rules that find a stream's file in every recording (B5).

Recordings of one study usually name their extra files the same way. After the
user binds a file in one recording, a rule remembers where that file was and
how it was read, so the same binding can be made in the other recordings and
in recordings imported later.

A rule has a base folder and a POSIX pattern below it:

- ``recording``: the pattern is matched inside each recording folder, for
  example ``source/*_gps.csv``. Folder parts may use ``*`` and ``?``.
- ``workspace``: the pattern is matched below the data folder, for example
  ``extra/{participant}/gps_*.csv``. Folder parts must be plain names, so each
  recording lists one folder only (the data folder may sit on a slow drive).

``{participant}`` and ``{recording}`` stand for the recording's participant ID
and recording ID. ``**`` and ``..`` are not allowed. Rules live in
``stream_binding_rules.json`` in the project folder, one rule per stream.
"""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.application.stream_bindings import ROLE_EXTENSIONS, STREAM_ROLES
from headgaze_v01.domain.validation import utc_now_iso

RULES_FILE_NAME = "stream_binding_rules.json"
RULE_BASES = ("recording", "workspace")
MAX_PATTERN_PARTS = 4
_PLACEHOLDERS = ("{participant}", "{recording}")
# Folders a rule never looks into: our own outputs.
_SKIPPED_TOP_FOLDERS = frozenset({"derived", "canonical"})
_GLOB_CHARS = frozenset("*?[")


class StreamRuleError(ValueError):
    """A rule pattern cannot be used; ``code`` is stable for the UI."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class StreamRule(BaseModel):
    """How to find and read one stream's file in any recording of a project."""

    model_config = ConfigDict(extra="forbid")

    role: str
    base: Literal["recording", "workspace"] = "recording"
    pattern: str
    # ``StreamProfile`` and ``ClockAlignment`` as JSON; None for external video.
    profile: dict[str, Any] | None = None
    alignment: dict[str, Any] | None = None
    # Apply to recordings imported later, when the stream is still missing.
    auto_apply: bool = True
    saved_at_utc: str = Field(default_factory=utc_now_iso)


class StreamRules(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: int = 1
    rules: dict[str, StreamRule] = Field(default_factory=dict)


def rules_path(project_dir: Path) -> Path:
    return Path(project_dir) / RULES_FILE_NAME


def load_stream_rules(project_dir: Path) -> StreamRules:
    """Saved rules; a missing or damaged file gives no rules."""
    path = rules_path(project_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rules = StreamRules.model_validate(payload)
    except (OSError, ValueError):
        return StreamRules()
    kept = {role: rule for role, rule in rules.rules.items() if role in STREAM_ROLES and rule.role == role}
    return rules.model_copy(update={"rules": kept})


def write_stream_rules(store: Any, project_dir: Path, rules: StreamRules) -> None:
    path = rules_path(project_dir)
    if not rules.rules:
        path.unlink(missing_ok=True)
        return
    store.write_json_atomic(path, rules)


def _has_glob(text: str) -> bool:
    return any(char in _GLOB_CHARS for char in text)


def pattern_parts(rule: StreamRule) -> tuple[str, ...]:
    """Check the pattern and split it; raises :class:`StreamRuleError`."""
    if rule.role not in STREAM_ROLES:
        raise StreamRuleError("unknown_role", f"Unknown stream {rule.role}.")
    text = rule.pattern.strip().replace("\\", "/")
    pure = PurePosixPath(text)
    parts = tuple(part for part in pure.parts if part not in ("", "."))
    if not parts or pure.is_absolute() or ":" in parts[0]:
        raise StreamRuleError("not_relative", "The pattern must be a relative path.")
    if any(part in ("..", "**") for part in parts):
        raise StreamRuleError("not_allowed", "The pattern cannot use '..' or '**'.")
    if len(parts) > MAX_PATTERN_PARTS:
        raise StreamRuleError("too_deep", f"The pattern can have at most {MAX_PATTERN_PARTS} parts.")
    if rule.base == "recording" and parts[0].casefold() in _SKIPPED_TOP_FOLDERS:
        raise StreamRuleError("not_allowed", "The pattern cannot look into the analysis output folders.")
    if rule.base == "workspace":
        folders = [part.replace("{participant}", "").replace("{recording}", "") for part in parts[:-1]]
        if not folders or any(_has_glob(part) for part in folders):
            raise StreamRuleError(
                "folder_wildcard", "Below the data folder, folder names must be written out; only the file name may use * or ?."
            )
    suffix = PurePosixPath(parts[-1]).suffix.casefold()
    if suffix and not _has_glob(suffix) and suffix not in ROLE_EXTENSIONS[rule.role]:
        raise StreamRuleError("wrong_file_type", f"A {rule.role} stream cannot use a '{suffix}' file.")
    return parts


def _filled(parts: tuple[str, ...], participant_id: str, recording_id: str) -> list[str] | None:
    out = []
    for part in parts:
        if "{participant}" in part and not participant_id:
            return None
        out.append(
            part.replace("{participant}", glob.escape(participant_id)).replace("{recording}", glob.escape(recording_id))
        )
    return out


def match_rule(
    rule: StreamRule,
    *,
    recording_dir: Path,
    workspace_root: Path,
    participant_id: str,
    recording_id: str,
) -> tuple[Path, ...]:
    """Files the rule finds for one recording, sorted; never scans deeper than the pattern."""
    parts = pattern_parts(rule)
    filled = _filled(parts, participant_id, recording_id)
    if filled is None:
        return ()
    root = Path(recording_dir) if rule.base == "recording" else Path(workspace_root)
    if not root.is_dir():
        return ()
    allowed = ROLE_EXTENSIONS[rule.role]
    try:
        found = list(root.glob("/".join(filled)))
    except (OSError, ValueError):
        return ()
    matches = []
    for path in found:
        relative = path.relative_to(root).parts
        if rule.base == "recording" and relative and relative[0].casefold() in _SKIPPED_TOP_FOLDERS:
            continue
        try:
            if path.suffix.casefold() in allowed and path.is_file() and not path.is_symlink():
                matches.append(Path(os.path.abspath(path)))
        except OSError:
            continue
    return tuple(sorted(matches, key=lambda item: str(item).casefold()))


def suggest_pattern(
    *,
    file_path: Path,
    recording_dir: Path,
    workspace_root: Path,
    participant_id: str,
    recording_id: str,
) -> tuple[str, str]:
    """``(base, pattern)`` that finds ``file_path`` again; IDs become placeholders."""
    target = Path(os.path.abspath(file_path))
    try:
        relative = target.relative_to(Path(os.path.abspath(recording_dir)))
        base = "recording"
    except ValueError:
        relative = target.relative_to(Path(os.path.abspath(workspace_root)))
        base = "workspace"
    parts = []
    for part in relative.parts:
        part = glob.escape(part)
        if recording_id:
            part = part.replace(recording_id, "{recording}")
        if participant_id and len(participant_id) >= 2:
            part = part.replace(glob.escape(participant_id), "{participant}")
        parts.append(part)
    return base, "/".join(parts)


__all__ = [
    "MAX_PATTERN_PARTS",
    "RULES_FILE_NAME",
    "RULE_BASES",
    "StreamRule",
    "StreamRuleError",
    "StreamRules",
    "load_stream_rules",
    "match_rule",
    "pattern_parts",
    "rules_path",
    "suggest_pattern",
    "write_stream_rules",
]
