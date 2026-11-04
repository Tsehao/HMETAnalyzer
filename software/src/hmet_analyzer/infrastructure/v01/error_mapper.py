"""Map V01 exceptions to GUI-side UserError.

This mapper is the single place where V01 error semantics are translated
into GUI-friendly messages with retryability and user-facing titles.
"""

from __future__ import annotations

from headgaze_v01.api.errors import ErrorCode, HeadGazeError

from hmet_analyzer.application.errors import UserError

# ---------------------------------------------------------------------------
# Error code → (title, retryable) mapping
# ---------------------------------------------------------------------------

_ERROR_MAP: dict[ErrorCode, tuple[str, bool]] = {
    ErrorCode.PROJECT_ALREADY_EXISTS: ("项目已存在", False),
    ErrorCode.PROJECT_NOT_FOUND: ("找不到项目", False),
    ErrorCode.RECORDING_NOT_FOUND: ("找不到录制数据", False),
    ErrorCode.SOURCE_NOT_FOUND: ("数据源未找到", False),
    ErrorCode.SOURCE_NOT_READABLE: ("数据源不可读", True),
    ErrorCode.ADAPTER_NOT_RECOGNIZED: ("无法识别设备类型", False),
    ErrorCode.REQUIRED_FILE_MISSING: ("缺少必需文件", False),
    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED: ("数据格式不支持", False),
    ErrorCode.FRAME_MAPPING_FAILED: ("帧映射失败", True),
    ErrorCode.QC_BLOCKED: ("数据质量不合格", False),
    ErrorCode.PACKAGE_CONFLICT: ("数据包冲突", False),
    ErrorCode.JOB_CANCELLED: ("操作已取消", False),
    ErrorCode.OPTIONAL_DEPENDENCY_MISSING: ("可选依赖缺失", True),
    ErrorCode.SAM_UNAVAILABLE: ("SAM2 不可用", True),
    ErrorCode.SAM_INFERENCE_FAILED: ("SAM2 分割失败", True),
    ErrorCode.FIXATION_ATTRIBUTION_UNAVAILABLE: ("Fixation mapping 不可用", True),
    ErrorCode.FIXATION_ATTRIBUTION_FAILED: ("Fixation mapping 失败", True),
    ErrorCode.SOURCE_INSPECTION_FAILED: ("来源检查失败", True),
    ErrorCode.IMPORT_JOB_FAILED: ("导入失败", True),
    ErrorCode.IMPORT_STORAGE_PREFLIGHT_FAILED: ("导入存储条件未满足", True),
    ErrorCode.RECORDING_BLOCKED: ("录制数据被阻止", False),
    ErrorCode.DISCOVERY_LIMIT_EXCEEDED: ("导入目录过大", True),
    ErrorCode.SOURCE_DELETE_BLOCKED: ("数据源删除被阻止", False),
    ErrorCode.ORIGINAL_SOURCE_PROTECTED: ("原始数据源受保护", False),
    ErrorCode.RECORDING_DELETE_CONFIRMATION_REQUIRED: ("需要确认删除记录", False),
    ErrorCode.RECORDING_DELETE_BLOCKED: ("记录删除被阻止", False),
    ErrorCode.DELETE_OPERATION_FAILED: ("删除操作失败", True),
    ErrorCode.COLUMN_NOT_ALLOWED: ("不允许的数据列", False),
    ErrorCode.EPOCH_FRAME_RANGE_INVALID: ("Epoch 帧区间无效", False),
    ErrorCode.EPOCH_SAME_LABEL_OVERLAP: ("Epoch 标签区间重叠", False),
    ErrorCode.EPOCH_VIDEO_CHANGED: ("场景视频已变更", False),
    ErrorCode.EPOCH_REVISION_CONFLICT: ("Epoch 修订冲突", True),
    ErrorCode.EPOCH_LABEL_NAME_DUPLICATE: ("Epoch 标签名称重复", False),
    ErrorCode.EPOCH_IMPORT_UNAVAILABLE: ("Epoch 文件导入未配置", False),
    ErrorCode.EPOCH_DESIGN_REVISION_CONFLICT: ("实验设计版本冲突", True),
    ErrorCode.EPOCH_DESIGN_INVALID: ("实验设计无效", False),
    ErrorCode.EPOCH_CONDITION_INCOMPLETE: ("实验条件未完成", False),
    ErrorCode.EPOCH_CONDITION_INVALID: ("实验条件无效", False),
    ErrorCode.EPOCH_SECTION_OVERLAP: ("Epoch 区间重叠", False),
    ErrorCode.EPOCH_TIME_UNRESOLVED: ("Epoch 时间边界未解析", True),
    ErrorCode.EPOCH_SCHEMA_UNSUPPORTED: ("Epoch 数据版本不支持", False),
    ErrorCode.EPOCH_NOT_FINALIZABLE: ("Epoch 还不能确认", False),
    ErrorCode.EPOCH_EXPORT_FAILED: ("Epoch 导出失败", True),
    ErrorCode.STATISTICS_SOURCE_INELIGIBLE: ("统计来源不可用", False),
    ErrorCode.STATISTICS_FRAME_INCOMPATIBLE: ("统计帧索引不兼容", False),
    ErrorCode.STATISTICS_RECIPE_INVALID: ("统计配方无效", False),
    ErrorCode.STATISTICS_VALIDATION_STALE: ("统计验证已过期", False),
    ErrorCode.STATISTICS_DATASET_NOT_FOUND: ("统计数据集不存在", False),
    ErrorCode.STATISTICS_SCHEMA_INCOMPATIBLE: ("统计结构不兼容", False),
    ErrorCode.STATISTICS_METRIC_UNAVAILABLE: ("统计指标不可用", False),
    ErrorCode.STATISTICS_INSUFFICIENT_DATA: ("统计数据不足", False),
    ErrorCode.STATISTICS_ASSUMPTION_WARNING: ("统计假设提示", False),
    ErrorCode.STATISTICS_MODEL_FAILED: ("统计模型失败", True),
    ErrorCode.STATISTICS_EXPORT_FAILED: ("统计导出失败", True),
    ErrorCode.LEGACY_DATASET_REBUILD_REQUIRED: ("旧版数据集需要重建", True),
    ErrorCode.STATISTICS_CANCELLED: ("统计计算已取消", False),
    ErrorCode.INVALID_ARGUMENT: ("无效参数", False),
    ErrorCode.INTERNAL_ERROR: ("内部错误", False),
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
        ("未知错误", False),
    )

    # Build technical detail including trace_id for bug reports
    technical = f"trace_id={exc.trace_id}"
    if exc.suggested_action:
        technical += f"\nsuggested_action={exc.suggested_action}"

    return UserError(
        code=exc.code.value,
        title=title,
        message=exc.message,
        retryable=retryable or exc.recoverable,
        technical_detail=technical,
        # Keep the backend's operator-facing remediation hint so gate
        # guidance can surface it verbatim (e.g. V3 preflight failures).
        suggested_action=str(exc.suggested_action) if exc.suggested_action else None,
    )
