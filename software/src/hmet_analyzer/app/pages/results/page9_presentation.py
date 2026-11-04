"""Page9-only presentation models for existing Statistics workspace state.

These helpers reshape UI facts for display. They do not validate recipes,
select recordings, or change the controller/backend contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PreflightStatus = Literal["ready", "warning", "blocking", "unconfigured", "info"]

PREFLIGHT_STATUS_LABELS: dict[PreflightStatus, str] = {
    "ready": "已通过",
    "warning": "提醒",
    "blocking": "需处理",
    "unconfigured": "需处理",
    "info": "信息",
}


@dataclass(frozen=True)
class Page9PreflightCheck:
    check_id: str
    label: str
    status: PreflightStatus
    summary: str


@dataclass(frozen=True)
class Page9PreflightViewModel:
    status: PreflightStatus
    checks: tuple[Page9PreflightCheck, ...]
    blocking_count: int
    warning_count: int
    diagnostics: tuple[str, ...]


def _diagnostic_text(finding: object) -> str:
    """Keep the complete existing validation finding readable in the UI."""

    severity = str(getattr(finding, "severity", "INFO") or "INFO").upper()
    code = str(getattr(finding, "code", "") or "").strip()
    recording = str(getattr(finding, "recording_id", "") or "").strip()
    message = str(getattr(finding, "message", "") or "").strip()
    action = str(getattr(finding, "resolution_action", "") or "").strip()
    identity = " · ".join(part for part in (recording, code) if part)
    text = f"{identity}：{message}" if identity and message else identity or message
    if action:
        text = f"{text} → {action}" if text else action
    return f"{severity} · {text}" if text else severity


def build_page9_preflight_view_model(
    *,
    source_loading: bool,
    recording_total: int,
    recording_eligible: int,
    recording_selected: int,
    recording_diagnostics: tuple[str, ...],
    factor_count: int,
    condition_count: int,
    selected_measure_count: int,
    row_identity: str,
    aoi_source_count: int,
    aoi_ready_count: int,
    validation: object | None,
    validation_current: bool,
) -> Page9PreflightViewModel:
    """Adapt current Page9/backend state into one text-backed status model.

    Recording eligibility comes from the existing source adapter projection;
    recipe errors/warnings come from its current-hash validation response.
    This model is never used to enable or disable an operation.
    """

    total = max(0, int(recording_total))
    eligible = max(0, min(total, int(recording_eligible)))
    selected = max(0, int(recording_selected))
    factors = max(0, int(factor_count))
    conditions = max(0, int(condition_count))
    measures = max(0, int(selected_measure_count))
    aoi_sources = max(0, int(aoi_source_count))
    aoi_ready = max(0, min(aoi_sources, int(aoi_ready_count)))

    checks: list[Page9PreflightCheck] = []
    if source_loading:
        coverage_status: PreflightStatus = "info"
        coverage_summary = "正在读取记录来源状态"
    elif total == 0:
        coverage_status = "unconfigured"
        coverage_summary = "尚无可纳入记录"
    elif selected == 0:
        coverage_status = "unconfigured"
        coverage_summary = (
            f"请选择记录 · {eligible}/{total} 条可纳入"
        )
    else:
        coverage_status = "warning" if eligible < total else "ready"
        coverage_summary = f"{eligible}/{total} 条可纳入 · 已选 {selected}"
    checks.append(
        Page9PreflightCheck("coverage", "记录覆盖", coverage_status, coverage_summary)
    )

    design_status: PreflightStatus = "info"
    design_summary = (
        f"{factors} 个因子 · {conditions} 个条件 · 来源：Label Epoch"
        if factors or conditions
        else "等待 Label Epoch 实验设计信息"
    )
    checks.append(
        Page9PreflightCheck("design", "实验设计", design_status, design_summary)
    )

    if row_identity == "RECORDING_AOI_FACTOR":
        if aoi_sources == 0:
            aoi_status: PreflightStatus = "info"
            aoi_summary = "已选择 AOI 粒度；等待记录来源"
        else:
            aoi_status = "ready" if aoi_ready == aoi_sources else "warning"
            aoi_summary = f"{aoi_ready}/{aoi_sources} 个来源已完成 AOI 映射"
    else:
        aoi_status = "info"
        aoi_summary = "按整体条件汇总，不拆分 AOI"
    checks.append(Page9PreflightCheck("aoi", "AOI 映射", aoi_status, aoi_summary))

    validation_findings = tuple(
        getattr(validation, "findings", ()) or ()
    ) if validation is not None else ()
    error_count = max(
        0, int(getattr(validation, "error_count", 0) or 0)
    ) if validation_current and validation is not None else 0
    warning_count = max(
        0, int(getattr(validation, "warning_count", 0) or 0)
    ) if validation_current and validation is not None else 0
    can_materialize = getattr(validation, "can_materialize", None)
    if not validation_current:
        validation_status: PreflightStatus = "info"
        validation_summary = (
            "上次检查结果已过期；生成时会重新检查当前配置"
            if validation is not None
            else "生成时将检查当前配置"
        )
    elif error_count or can_materialize is False:
        validation_status = "blocking"
        validation_summary = (
            f"{error_count} 项错误 · {warning_count} 项警告"
            if error_count
            else "当前来源检查未授权生成数据集"
        )
    elif warning_count:
        validation_status = "warning"
        validation_summary = f"没有阻塞错误 · {warning_count} 项警告"
    else:
        validation_status = "ready"
        validation_summary = "当前 recipe 来源检查已通过"
    checks.append(
        Page9PreflightCheck("validation", "来源检查", validation_status, validation_summary)
    )

    blocking_count = sum(
        check.status in {"blocking", "unconfigured"} for check in checks
    ) + int(not measures)
    warning_checks = sum(check.status == "warning" for check in checks)
    # Metrics are a required selection, shown in the metric area itself rather
    # than repeated as a separate checklist row.
    warning_count_for_view = warning_checks
    if blocking_count:
        status: PreflightStatus = "blocking"
    elif warning_checks:
        status = "warning"
    elif validation_current:
        status = "ready"
    else:
        status = "info"
    return Page9PreflightViewModel(
        status=status,
        checks=tuple(checks),
        blocking_count=blocking_count,
        warning_count=warning_count_for_view,
        diagnostics=(
            *tuple(
                _diagnostic_text(item)
                + (" · 上次检查结果，当前配置已变化" if not validation_current else "")
                for item in validation_findings
            ),
            *tuple(f"来源不可纳入 · {item}" for item in recording_diagnostics),
        ),
    )
