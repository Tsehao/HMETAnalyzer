"""Shared video × event choices for Epoch and GPS Epoch headers.

Catalog retrieval remains in AnalysisController's recording-scoped pipeline.
Menu keys are presentation identities; only ``source_id`` may be persisted as
an AnalysisSourcePort selection.
"""

from __future__ import annotations

from dataclasses import dataclass

from hmet_analyzer.app.analysis_source_display import (
    analysis_source_option,
    event_run_option,
)
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from PySide6.QtCore import QCoreApplication


@dataclass(frozen=True)
class EpochSourceChoice:
    key: str
    label: str
    source_id: str
    event_run_id: str
    available: bool = True
    tooltip: str = ""
    # Second menu line (when it was made, what it holds) and the short time
    # shown at the right end of the closed picker.
    detail: str = ""
    stamp: str = ""


def epoch_source_choice_key(source_id: str, event_run_id: str | None = None) -> str:
    source = str(source_id or "original_scene")
    event = str(event_run_id or NATIVE_EVENT_RUN_ID)
    if source != "original_scene":
        return source
    return "original_scene" if event == NATIVE_EVENT_RUN_ID else f"event:{event}"


def _run_val(run: object, key: str, default: object = "") -> object:
    if isinstance(run, dict):
        return run.get(key, default)
    return getattr(run, key, default)


def build_epoch_source_choices(
    recording_id: str,
    sources,
    runs,
    catalog_failed: bool = False,
) -> tuple[EpochSourceChoice, ...]:
    """Apply the AOI menu's provenance/status rules to one recording only."""
    choices = [EpochSourceChoice(
        "original_scene", QCoreApplication.translate("EpochSourceChoice", "Vendor video + vendor events"), "original_scene", NATIVE_EVENT_RUN_ID,
        tooltip=QCoreApplication.translate("EpochSourceChoice", 'Video source: original_scene\nEvent source: vendor events'),
        detail=QCoreApplication.translate("EpochSourceChoice", "Eye-tracker video · events exported with the recording"),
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
        option = analysis_source_option(source)
        choices.append(EpochSourceChoice(
            source_id, option["text"], source_id, source_id,
            available=available,
            tooltip=str(getattr(source, "unavailable_reason", "") or option["tooltip"]),
            detail=option["detail"],
            stamp=option["stamp"],
        ))
    for run in tuple(runs or ()):
        run_id = str(_run_val(run, "event_run_id") or _run_val(run, "run_id") or "")
        rec_id = str(_run_val(run, "recording_id") or "")
        kind = str(_run_val(run, "source_kind") or _run_val(run, "kind") or "").upper()
        status = str(_run_val(run, "status") or "").lower()
        if (not run_id or run_id == NATIVE_EVENT_RUN_ID or f"event:{run_id}" in seen
                or rec_id != str(recording_id)
                or kind != "RECOMPUTED"
                or status not in {"completed", "succeeded", "success"}):
            continue
        key = f"event:{run_id}"
        seen.add(key)
        created = str(_run_val(run, "created_at_utc", "") or "")
        algorithm = str(_run_val(run, "algorithm_id", "") or "event")
        option = event_run_option(run_id, algorithm=algorithm, created_at_utc=created,
                                  total_events=int(_run_val(run, "total_events", 0) or 0))
        choices.append(EpochSourceChoice(
            key, QCoreApplication.translate("EpochSourceChoice", "Vendor video + computed events · {algorithm}").format(algorithm=algorithm),
            "original_scene", run_id,
            tooltip=QCoreApplication.translate("EpochSourceChoice", 'Video source: original_scene\nevent_run_id: {run_id}\nAlgorithm: {algorithm}\nCreated: {value}').format(run_id=run_id, algorithm=algorithm, value=created or '—'),
            detail=option["detail"],
            stamp=option["stamp"],
        ))
    if catalog_failed:
        choices.append(EpochSourceChoice(
            "catalog_error", QCoreApplication.translate("EpochSourceChoice", "Reading the event catalogue failed; reopen the page to retry"), "", "",
            available=False, tooltip=QCoreApplication.translate("EpochSourceChoice", "Reading the local event catalogue failed; this does not mean the recording has no computed results."),
        ))
    return tuple(choices)

