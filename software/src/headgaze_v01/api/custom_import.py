"""Public Core surface for the custom device import.

The Bridge imports these names instead of the application modules. The
functions read and write only the files named by the caller (staging writes
into a folder the caller chooses, trial uses a temporary folder, the rule
store works inside the folder given to it).
"""

from __future__ import annotations

from headgaze_v01.adapters.custom_spec_adapter import CUSTOM_ADAPTER_PREFIX, CustomSpecAdapter
from headgaze_v01.application.custom_import import (
    CANONICAL_FRAMES_FILE,
    CANONICAL_GAZE_FILE,
    SCHEMA_VERSION,
    ColumnStats,
    CustomImportError,
    CustomImportRule,
    ResolvedFiles,
    SniffedFile,
    SniffedTable,
    StagingResult,
    TrialIssue,
    TrialReport,
    dump_rule,
    guess_time_unit,
    list_recording_files,
    load_rule,
    new_adapter_id,
    resolve_rule_files,
    rule_json_schema,
    sniff_table,
    stage_canonical_files,
    suggest_candidates,
    trial_convert,
)
from headgaze_v01.application.custom_import.rule import parse_rule
from headgaze_v01.application.custom_import.store import (
    DELETED_DIR_NAME,
    delete_rule,
    list_rules,
    register_custom_adapters,
    rename_rule,
    save_rule,
    unregister_custom_adapters,
)
from headgaze_v01.infrastructure.media_probe import (
    FrameCountPolicy,
    MediaInfo,
    display_dimensions,
    probe_media_file,
)

__all__ = [
    "CANONICAL_FRAMES_FILE",
    "CANONICAL_GAZE_FILE",
    "CUSTOM_ADAPTER_PREFIX",
    "DELETED_DIR_NAME",
    "SCHEMA_VERSION",
    "ColumnStats",
    "CustomImportError",
    "CustomImportRule",
    "CustomSpecAdapter",
    "FrameCountPolicy",
    "MediaInfo",
    "ResolvedFiles",
    "SniffedFile",
    "SniffedTable",
    "StagingResult",
    "TrialIssue",
    "TrialReport",
    "delete_rule",
    "display_dimensions",
    "dump_rule",
    "guess_time_unit",
    "list_recording_files",
    "list_rules",
    "load_rule",
    "new_adapter_id",
    "parse_rule",
    "probe_media_file",
    "register_custom_adapters",
    "rename_rule",
    "resolve_rule_files",
    "rule_json_schema",
    "save_rule",
    "sniff_table",
    "stage_canonical_files",
    "suggest_candidates",
    "trial_convert",
    "unregister_custom_adapters",
]
