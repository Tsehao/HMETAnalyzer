"""Shared video × event choices for Epoch and GPS Epoch headers.

Catalog retrieval remains in AnalysisController's recording-scoped pipeline.
Menu keys are presentation identities; only ``source_id`` may be persisted as
an AnalysisSourcePort selection.
"""

from __future__ import annotations

from dataclasses import dataclass

from hmet_analyzer.app.analysis_source_display import (
    analysis_source_display_name,
    analysis_source_tooltip,
)
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID


@dataclass(frozen=True)
class EpochSourceChoice:
    key: str
    label: str
    source_id: str
    event_run_id: str
    available: bool = True
    tooltip: str = ""


def epoch_source_choice_key(source_id: str, event_run_id: str | None = None) -> str:
    source = str(source_id or "original_scene")
    event = str(event_run_id or NATIVE_EVENT_RUN_ID)
    if source != "original_scene":
        return source
    return "original_scene" if event == NATIVE_EVENT_RUN_ID else f"event:{event}"


def build_epoch_source_choices(
    recording_id: str,
    sources,
    runs,
    catalog_failed: bool = False,
) -> tuple[EpochSourceChoice, ...]:
    """Apply the AOI menu's provenance/status rules to one recording only."""
    # Reuse AOI's existing normalization rather than interpreting provenance
    # and run-source identities differently on the two Epoch surfaces.
    from hmet_analyzer.app.pages.analysis.aoi_page import _Page6AoiLibrarySurface

    choices = [EpochSourceChoice(
        "original_scene", "原厂视频 + 原厂 Event", "original_scene", NATIVE_EVENT_RUN_ID,
        tooltip="视频来源：original_scene\n事件来源：原厂 Event",
    )]
    seen = {"original_scene"}
    for source in tuple(sources or ()):
        source_id = str(getattr(source, "source_id", "") or "")
        if (str(getattr(source, "recording_id", "") or "") != str(recording_id)
                or str(getattr(source, "kind", "")) != "synced_external"
                or not source_id or source_id in seen
                or (getattr(source, "provenance", {}) or {}).get("diagnostic_only", False)):
            continue
        seen.add(source_id)
        available = bool(getattr(source, "available", False)) and str(getattr(source, "status", "")).upper() != "SYNC_PENDING"
        choices.append(EpochSourceChoice(
            source_id, analysis_source_display_name(source), source_id, source_id,
            available=available,
            tooltip=str(getattr(source, "unavailable_reason", "") or analysis_source_tooltip(source)),
        ))
    for run in tuple(runs or ()):
        run_id = _Page6AoiLibrarySurface._event_run_id(run)
        if (not run_id or run_id == NATIVE_EVENT_RUN_ID or f"event:{run_id}" in seen
                or _Page6AoiLibrarySurface._event_run_recording_id(run) != str(recording_id)
                or _Page6AoiLibrarySurface._event_run_source_kind(run) != "RECOMPUTED"
                or _Page6AoiLibrarySurface._event_run_status(run) not in {"completed", "succeeded", "success"}):
            continue
        key = f"event:{run_id}"
        seen.add(key)
        created = str(_Page6AoiLibrarySurface._event_run_value(run, "created_at_utc", "") or "")
        algorithm = str(_Page6AoiLibrarySurface._event_run_value(run, "algorithm_id", "") or "event")
        suffix = created[:19] or run_id
        choices.append(EpochSourceChoice(
            key, f"原厂视频 + 计算 Event · {algorithm} · {suffix}",
            "original_scene", run_id,
            tooltip=f"视频来源：original_scene\nevent_run_id: {run_id}\n算法：{algorithm}\n创建时间：{created or '—'}",
        ))
    if catalog_failed:
        choices.append(EpochSourceChoice(
            "catalog_error", "事件目录读取失败，重新进入页面可重试", "", "",
            available=False, tooltip="本地事件目录读取失败；不代表该录制没有计算结果。",
        ))
    return tuple(choices)

