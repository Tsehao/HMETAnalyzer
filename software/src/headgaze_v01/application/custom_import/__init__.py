"""Custom device import (rule-driven conversion of unknown recording folders).

The public names are re-exported by ``headgaze_v01.api.custom_import``.
This package stays headless: no Qt and no ``hmet_analyzer`` imports.
"""

from __future__ import annotations

from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.custom_import.rule import (
    SCHEMA_VERSION,
    CustomImportRule,
    dump_rule,
    load_rule,
    new_adapter_id,
    rule_json_schema,
)
from headgaze_v01.application.custom_import.sniffing import (
    ColumnStats,
    SniffedFile,
    SniffedTable,
    guess_time_unit,
    list_recording_files,
    sniff_table,
    suggest_candidates,
)
from headgaze_v01.application.custom_import.staging import (
    CANONICAL_FRAMES_FILE,
    CANONICAL_GAZE_FILE,
    ResolvedFiles,
    StagingResult,
    resolve_rule_files,
    stage_canonical_files,
)
from headgaze_v01.application.custom_import.trial import (
    TrialIssue,
    TrialReport,
    trial_convert,
)

__all__ = [
    "CANONICAL_FRAMES_FILE",
    "CANONICAL_GAZE_FILE",
    "SCHEMA_VERSION",
    "ColumnStats",
    "CustomImportError",
    "CustomImportRule",
    "ResolvedFiles",
    "SniffedFile",
    "SniffedTable",
    "StagingResult",
    "TrialIssue",
    "TrialReport",
    "dump_rule",
    "guess_time_unit",
    "list_recording_files",
    "load_rule",
    "new_adapter_id",
    "resolve_rule_files",
    "rule_json_schema",
    "sniff_table",
    "stage_canonical_files",
    "suggest_candidates",
    "trial_convert",
]
