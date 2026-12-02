"""Map V01 exceptions to GUI-side UserError.

This mapper is the single place where V01 error semantics are translated
into GUI-friendly messages with retryability and user-facing titles.
"""

from __future__ import annotations

from headgaze_v01.api.errors import ErrorCode, HeadGazeError

from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.core_text import translate_core
from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication

# ---------------------------------------------------------------------------
# Error code → (title, retryable) mapping
# ---------------------------------------------------------------------------

_ERROR_MAP: dict[ErrorCode, tuple[str, bool]] = {
    ErrorCode.PROJECT_ALREADY_EXISTS: (QT_TRANSLATE_NOOP("ErrorMapper", "Project already exists"), False),
    ErrorCode.ALREADY_EXISTS: (QT_TRANSLATE_NOOP("ErrorMapper", "Already exists"), True),
    ErrorCode.PROJECT_NOT_FOUND: (QT_TRANSLATE_NOOP("ErrorMapper", "Project not found"), False),
    ErrorCode.RECORDING_NOT_FOUND: (QT_TRANSLATE_NOOP("ErrorMapper", "Recording not found"), False),
    ErrorCode.SOURCE_NOT_FOUND: (QT_TRANSLATE_NOOP("ErrorMapper", "Data source not found"), False),
    ErrorCode.SOURCE_NOT_READABLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Data source not readable"), True),
    ErrorCode.ADAPTER_NOT_RECOGNIZED: (QT_TRANSLATE_NOOP("ErrorMapper", "Device type not recognized"), False),
    ErrorCode.REQUIRED_FILE_MISSING: (QT_TRANSLATE_NOOP("ErrorMapper", "Required file missing"), False),
    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED: (QT_TRANSLATE_NOOP("ErrorMapper", "Data format not supported"), False),
    ErrorCode.FRAME_MAPPING_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Frame mapping failed"), True),
    ErrorCode.QC_BLOCKED: (QT_TRANSLATE_NOOP("ErrorMapper", "Data quality check failed"), False),
    ErrorCode.PACKAGE_CONFLICT: (QT_TRANSLATE_NOOP("ErrorMapper", "Package conflict"), False),
    ErrorCode.JOB_CANCELLED: (QT_TRANSLATE_NOOP("ErrorMapper", "Operation cancelled"), False),
    ErrorCode.OPTIONAL_DEPENDENCY_MISSING: (QT_TRANSLATE_NOOP("ErrorMapper", "Optional dependency missing"), True),
    ErrorCode.SAM_UNAVAILABLE: (QT_TRANSLATE_NOOP("ErrorMapper", "SAM2 unavailable"), True),
    ErrorCode.SAM_INFERENCE_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "SAM2 segmentation failed"), True),
    ErrorCode.FIXATION_ATTRIBUTION_UNAVAILABLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Fixation mapping unavailable"), True),
    ErrorCode.FIXATION_ATTRIBUTION_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Fixation mapping failed"), True),
    ErrorCode.SOURCE_INSPECTION_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Source check failed"), True),
    ErrorCode.IMPORT_JOB_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Import failed"), True),
    ErrorCode.IMPORT_STORAGE_PREFLIGHT_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Import storage requirements not met"), True),
    ErrorCode.RECORDING_BLOCKED: (QT_TRANSLATE_NOOP("ErrorMapper", "Recording blocked"), False),
    ErrorCode.DISCOVERY_LIMIT_EXCEEDED: (QT_TRANSLATE_NOOP("ErrorMapper", "Import folder too large"), True),
    ErrorCode.SOURCE_DELETE_BLOCKED: (QT_TRANSLATE_NOOP("ErrorMapper", "Data source deletion blocked"), False),
    ErrorCode.ORIGINAL_SOURCE_PROTECTED: (QT_TRANSLATE_NOOP("ErrorMapper", "Original data source is protected"), False),
    ErrorCode.RECORDING_DELETE_CONFIRMATION_REQUIRED: (QT_TRANSLATE_NOOP("ErrorMapper", "Recording deletion needs confirmation"), False),
    ErrorCode.RECORDING_DELETE_BLOCKED: (QT_TRANSLATE_NOOP("ErrorMapper", "Recording deletion blocked"), False),
    ErrorCode.DELETE_OPERATION_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Delete operation failed"), True),
    ErrorCode.RECORDING_RESTORE_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Restoring the recording failed"), True),
    ErrorCode.COLUMN_NOT_ALLOWED: (QT_TRANSLATE_NOOP("ErrorMapper", "Column not allowed"), False),
    ErrorCode.EPOCH_FRAME_RANGE_INVALID: (QT_TRANSLATE_NOOP("ErrorMapper", "Invalid Epoch frame range"), False),
    ErrorCode.EPOCH_SAME_LABEL_OVERLAP: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch label intervals overlap"), False),
    ErrorCode.EPOCH_VIDEO_CHANGED: (QT_TRANSLATE_NOOP("ErrorMapper", "Scene video changed"), False),
    ErrorCode.EPOCH_REVISION_CONFLICT: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch revision conflict"), True),
    ErrorCode.EPOCH_LABEL_NAME_DUPLICATE: (QT_TRANSLATE_NOOP("ErrorMapper", "Duplicate Epoch label name"), False),
    ErrorCode.EPOCH_IMPORT_UNAVAILABLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch file import not configured"), False),
    ErrorCode.EPOCH_DESIGN_REVISION_CONFLICT: (QT_TRANSLATE_NOOP("ErrorMapper", "Experiment design version conflict"), True),
    ErrorCode.EPOCH_DESIGN_INVALID: (QT_TRANSLATE_NOOP("ErrorMapper", "Invalid experiment design"), False),
    ErrorCode.EPOCH_CONDITION_INCOMPLETE: (QT_TRANSLATE_NOOP("ErrorMapper", "Experiment conditions incomplete"), False),
    ErrorCode.EPOCH_CONDITION_INVALID: (QT_TRANSLATE_NOOP("ErrorMapper", "Invalid experiment condition"), False),
    ErrorCode.EPOCH_SECTION_OVERLAP: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch intervals overlap"), False),
    ErrorCode.EPOCH_TIME_UNRESOLVED: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch time boundaries not resolved"), True),
    ErrorCode.EPOCH_SCHEMA_UNSUPPORTED: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch data version not supported"), False),
    ErrorCode.EPOCH_NOT_FINALIZABLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch cannot be confirmed yet"), False),
    ErrorCode.EPOCH_EXPORT_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Epoch export failed"), True),
    ErrorCode.STATISTICS_SOURCE_INELIGIBLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics source unavailable"), False),
    ErrorCode.STATISTICS_FRAME_INCOMPATIBLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics frame index incompatible"), False),
    ErrorCode.STATISTICS_RECIPE_INVALID: (QT_TRANSLATE_NOOP("ErrorMapper", "Invalid statistics recipe"), False),
    ErrorCode.STATISTICS_VALIDATION_STALE: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics validation expired"), False),
    ErrorCode.STATISTICS_DATASET_NOT_FOUND: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics dataset not found"), False),
    ErrorCode.STATISTICS_SCHEMA_INCOMPATIBLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics schema incompatible"), False),
    ErrorCode.STATISTICS_METRIC_UNAVAILABLE: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics metric unavailable"), False),
    ErrorCode.STATISTICS_INSUFFICIENT_DATA: (QT_TRANSLATE_NOOP("ErrorMapper", "Not enough data for statistics"), False),
    ErrorCode.STATISTICS_ASSUMPTION_WARNING: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics assumption notice"), False),
    ErrorCode.STATISTICS_MODEL_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics model failed"), True),
    ErrorCode.STATISTICS_EXPORT_FAILED: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics export failed"), True),
    ErrorCode.LEGACY_DATASET_REBUILD_REQUIRED: (QT_TRANSLATE_NOOP("ErrorMapper", "Legacy dataset needs rebuilding"), True),
    ErrorCode.STATISTICS_CANCELLED: (QT_TRANSLATE_NOOP("ErrorMapper", "Statistics computation cancelled"), False),
    ErrorCode.INVALID_ARGUMENT: (QT_TRANSLATE_NOOP("ErrorMapper", "Invalid parameter"), False),
    ErrorCode.INTERNAL_ERROR: (QT_TRANSLATE_NOOP("ErrorMapper", "Internal error"), False),
}


def map_v01_error(exc: HeadGazeError) -> UserError:
    """Convert a V01 :class:`HeadGazeError` into a GUI :class:`UserError`.

    Parameters
    ----------
    exc:
        The caught V01 exception.

    Returns
    -------
    UserError
        A GUI-friendly error with translated title, message, and
        retryability flag.
    """
    title, retryable = _ERROR_MAP.get(
        exc.code,
        (QT_TRANSLATE_NOOP("ErrorMapper", "Unknown error"), False),
    )
    # Titles are marked with QT_TRANSLATE_NOOP; translate into the active UI language.
    title = QCoreApplication.translate("ErrorMapper", title)

    # Build technical detail including trace_id for bug reports
    technical = f"trace_id={exc.trace_id}"
    if exc.suggested_action:
        technical += f"\nsuggested_action={exc.suggested_action}"

    return UserError(
        code=exc.code.value,
        title=title,
        message=translate_core(exc.message),
        retryable=retryable or exc.recoverable,
        technical_detail=technical,
        # Keep the backend's operator-facing remediation hint so gate
        # guidance can surface it verbatim (e.g. V3 preflight failures).
        suggested_action=translate_core(exc.suggested_action) if exc.suggested_action else None,
    )
