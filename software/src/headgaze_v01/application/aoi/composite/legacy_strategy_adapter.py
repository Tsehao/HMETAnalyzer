"""Adapter bridging legacy Reference V3 and Custom YOLO Seg pipelines into composite evidences."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from headgaze_v01.application.aoi.composite.contracts import (
    AoiExecutionPlan,
    AoiStrategyKind,
    CompositeMappingConfig,
    StrategyFixationEvidence,
)
from headgaze_v01.application.aoi.fixation.contracts import WeightedMappingV3Config
from headgaze_v01.application.aoi.fixation.weighted_service_v3 import WeightedMappingV3Service
from headgaze_v01.application.aoi.review_hint import SCORE_FLOOR_REASON_PREFIX


@dataclass(frozen=True)
class LegacyStrategyExecutionResult:
    strategy_kind: AoiStrategyKind
    child_run_id: Optional[str]
    evidences: tuple[StrategyFixationEvidence, ...]
    processed_fixation_ids: tuple[str, ...]
    excluded_fixation_ids: tuple[str, ...]
    excluded_reasons: dict[str, str] = field(default_factory=dict)


def _v3_run_results(v3_run: Any) -> tuple[Any, ...]:
    """Per-fixation results of a V3 child run.

    ``WeightedMappingV3Run`` carries them in ``fixations``; ``results`` is the
    older attribute name. Reading only ``results`` silently dropped every
    reference/custom-model decision from the composite result. As a defense in
    depth, also fall back to ``summary['fixation_results']`` and the persisted
    ``fixation_results.json`` artifact when in-memory attributes are absent.
    """
    for name in ("fixations", "results"):
        value = getattr(v3_run, name, None)
        if isinstance(value, (list, tuple)) and value:
            return tuple(value)

    summary = getattr(v3_run, "summary", None)
    if isinstance(summary, Mapping):
        for key in ("fixation_results", "fixations", "results"):
            items = summary.get(key)
            if isinstance(items, (list, tuple)) and items:
                return tuple(items)

    candidate_paths: list[Path] = []
    raw_results_path = getattr(v3_run, "fixation_results_path", None)
    if raw_results_path:
        candidate_paths.append(Path(str(raw_results_path)))
    raw_output_dir = getattr(v3_run, "output_dir", None)
    if raw_output_dir:
        candidate_paths.append(Path(str(raw_output_dir)) / "fixation_results.json")

    for path in candidate_paths:
        try:
            if not path.is_file():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, list) and payload:
                return tuple(payload)
            if isinstance(payload, Mapping):
                for key in ("fixations", "results", "fixation_results"):
                    items = payload.get(key)
                    if isinstance(items, list) and items:
                        return tuple(items)
        except (OSError, ValueError, TypeError):
            continue

    return ()


def _assert_v3_results_not_dropped(
    v3_run: Any,
    results: Sequence[Any],
    strategy_kind: AoiStrategyKind,
) -> None:
    """Fail closed if a completed V3 child run reported fixations but returned no results."""
    if results:
        return
    expected_fixations = int(getattr(v3_run, "fixation_count", 0) or 0)
    expected_matched = int(getattr(v3_run, "matched_count", 0) or 0)
    if expected_fixations > 0 or expected_matched > 0:
        run_id = getattr(v3_run, "run_id", "<unknown>")
        raise RuntimeError(
            f"{strategy_kind.value} child run {run_id} reported "
            f"fixation_count={expected_fixations}, matched_count={expected_matched}, "
            "but 0 fixation results were extracted."
        )


def to_strategy_evidence(
    result: Any,
    recording_id: str,
    analysis_source_id: str,
    event_run_id: Optional[str],
    strategy_kind: AoiStrategyKind,
) -> StrategyFixationEvidence:
    """Convert one WeightedMappingV3FixationResult or dict into standard StrategyFixationEvidence."""
    fixation_id = str(getattr(result, "fixation_id", "") or (result.get("fixation_id") if isinstance(result, Mapping) else ""))
    fixation_key = (
        recording_id,
        analysis_source_id,
        event_run_id or "default",
        fixation_id,
    )
    aoi_id = str(getattr(result, "aoi_id", "") or (result.get("aoi_id") if isinstance(result, Mapping) else "") or "")
    status = str(getattr(result, "final_status", "") or (result.get("final_status") if isinstance(result, Mapping) else "NOT_MATCHED"))
    score = float(getattr(result, "weighted_mean_score", 0.0) or (result.get("weighted_mean_score", 0.0) if isinstance(result, Mapping) else 0.0) or 0.0)
    margin = float(getattr(result, "weighted_score_margin", 0.0) or (result.get("weighted_score_margin", 0.0) if isinstance(result, Mapping) else 0.0) or 0.0)
    support_frames = int(getattr(result, "geometry_support_frames", 0) or (result.get("geometry_support_frames", 0) if isinstance(result, Mapping) else 0) or 0)
    duration_frames = int(getattr(result, "duration_frames", 0) or (result.get("duration_frames", 0) if isinstance(result, Mapping) else 0) or 0)
    support_time_ms = float(duration_frames * 1000.0 / 30.0)

    selected_cand = getattr(result, "selected_candidate_id", None) or (result.get("selected_candidate_id") if isinstance(result, Mapping) else None)
    cands = (str(selected_cand),) if selected_cand else ()
    reason = str(getattr(result, "final_reason", "") or (result.get("final_reason") if isinstance(result, Mapping) else "") or "")
    geom = "POLYGON" if strategy_kind == AoiStrategyKind.CUSTOM_YOLO_SEG else "MASK"

    return StrategyFixationEvidence(
        fixation_key=fixation_key,
        strategy_kind=strategy_kind,
        aoi_id=aoi_id,
        native_status=status,
        native_score=score,
        native_margin=margin,
        support_frames=support_frames,
        support_time_ms=support_time_ms,
        candidate_object_ids=cands,
        reason=reason,
        geometry_kind=geom,
        analysis_source_id=analysis_source_id,
    )


def apply_min_score_floor(
    evidence: StrategyFixationEvidence,
    min_score: Optional[float],
) -> StrategyFixationEvidence:
    """Demote a MATCHED/AMBIGUOUS V3 evidence whose score is below ``min_score``.

    The V3 child run decides MATCHED with its own internal threshold
    (``WeightedMappingV3Config.matched_score_minimum``, at most 0.40; see
    ``v3_child_config``).  The composite plan's ``reference_min_score`` / ``custom_min_score`` (the mapping page's
    "minimum match score") is applied here on top of it, so the operator's
    setting is honoured and a stored run can be re-merged without re-running
    V3.  The AOI id and score are kept for audit; only the status changes, so
    lower-tier strategies (e.g. PRETRAINED_YOLO) may now win the fixation.
    """
    if min_score is None or float(min_score) <= 0.0:
        return evidence
    if evidence.native_status not in ("MATCHED", "AMBIGUOUS"):
        return evidence
    if float(evidence.native_score) >= float(min_score):
        return evidence
    previous = f"; v3: {evidence.reason}" if evidence.reason else ""
    return evidence.model_copy(
        update={
            "native_status": "NOT_MATCHED",
            "reason": (
                f"{SCORE_FLOOR_REASON_PREFIX}({evidence.native_score:.3f}<{float(min_score):.2f}, "
                f"was {evidence.native_status}){previous}"
            ),
        }
    )


def v3_child_config(
    config: CompositeMappingConfig,
    *,
    min_score: float,
    lead_margin: float,
) -> WeightedMappingV3Config:
    """V3 settings for one child run, taken from the composite plan.

    ``min_score`` may only lower V3's own score threshold. Higher values are
    applied afterwards by ``apply_min_score_floor``, so stored child runs can
    still be re-merged with another minimum of 0.40 or more.
    """
    return WeightedMappingV3Config(
        coverage_mode=config.coverage_mode,
        spatial_shortlist_max_per_frame=config.candidate_limit,
        matched_score_minimum=min(WeightedMappingV3Config.matched_score_minimum, min_score),
        matched_margin_minimum=lead_margin,
    )


def run_reference_strategy(
    v3_service: WeightedMappingV3Service,
    project_id: str,
    recording_id: str,
    plan: AoiExecutionPlan,
    parent_run_id: str,
    *,
    target_fixation_ids: Optional[Sequence[str]] = None,
    cancellation: Any | None = None,
    progress: Any | None = None,
) -> LegacyStrategyExecutionResult:
    """Execute the REFERENCE_V3 subset of bindings as an internal child run."""
    ref_bindings = [b for b in plan.bindings if b.strategy_kind == AoiStrategyKind.REFERENCE_V3]
    if not ref_bindings:
        return LegacyStrategyExecutionResult(
            strategy_kind=AoiStrategyKind.REFERENCE_V3,
            child_run_id=None,
            evidences=(),
            processed_fixation_ids=(),
            excluded_fixation_ids=(),
            excluded_reasons={},
        )

    effective_fixation_ids = (
        tuple(target_fixation_ids)
        if target_fixation_ids is not None
        else tuple(plan.target_fixation_ids)
    )
    if plan.target_fixation_ids and not effective_fixation_ids:
        excluded_ids = list(plan.target_fixation_ids)
        return LegacyStrategyExecutionResult(
            strategy_kind=AoiStrategyKind.REFERENCE_V3,
            child_run_id=None,
            evidences=(),
            processed_fixation_ids=(),
            excluded_fixation_ids=tuple(excluded_ids),
            excluded_reasons={fid: "EXCLUDED_BY_REFERENCE_PREFLIGHT_OR_PREVIDEO" for fid in excluded_ids},
        )

    aoi_ids = [b.aoi_id for b in ref_bindings]
    child_context = {
        "parent_run_id": parent_run_id,
        "strategy_kind": AoiStrategyKind.REFERENCE_V3.value,
        "run_role": "child",
    }

    v3_run = v3_service.run_weighted_mapping_v3(
        project_id=project_id,
        recording_id=recording_id,
        analysis_source_id=plan.analysis_source_id,
        event_run_id=plan.event_run_id,
        config=v3_child_config(
            plan.config,
            min_score=plan.config.reference_min_score,
            lead_margin=plan.config.reference_lead_margin,
        ),
        aoi_ids=aoi_ids,
        fixation_ids=effective_fixation_ids if effective_fixation_ids else None,
        cancellation=cancellation,
        progress=progress,
        child_execution_context=child_context,
    )

    evidences: list[StrategyFixationEvidence] = []
    processed_ids: list[str] = []
    results = _v3_run_results(v3_run)
    _assert_v3_results_not_dropped(v3_run, results, AoiStrategyKind.REFERENCE_V3)
    for res in results:
        ev = to_strategy_evidence(
            res,
            recording_id,
            plan.analysis_source_id,
            plan.event_run_id,
            AoiStrategyKind.REFERENCE_V3,
        )
        evidences.append(ev)
        processed_ids.append(ev.fixation_key[3])

    processed_set = set(processed_ids)
    excluded_ids = [fid for fid in plan.target_fixation_ids if fid not in processed_set]

    return LegacyStrategyExecutionResult(
        strategy_kind=AoiStrategyKind.REFERENCE_V3,
        child_run_id=v3_run.run_id,
        evidences=tuple(evidences),
        processed_fixation_ids=tuple(processed_ids),
        excluded_fixation_ids=tuple(excluded_ids),
        excluded_reasons={fid: "EXCLUDED_BY_REFERENCE_PREFLIGHT_OR_PREVIDEO" for fid in excluded_ids},
    )


def run_custom_strategy(
    v3_service: WeightedMappingV3Service,
    project_id: str,
    recording_id: str,
    plan: AoiExecutionPlan,
    parent_run_id: str,
    *,
    target_fixation_ids: Optional[Sequence[str]] = None,
    cancellation: Any | None = None,
    progress: Any | None = None,
) -> LegacyStrategyExecutionResult:
    """Execute the CUSTOM_YOLO_SEG subset of bindings as an internal child run."""
    custom_bindings = [b for b in plan.bindings if b.strategy_kind == AoiStrategyKind.CUSTOM_YOLO_SEG]
    if not custom_bindings:
        return LegacyStrategyExecutionResult(
            strategy_kind=AoiStrategyKind.CUSTOM_YOLO_SEG,
            child_run_id=None,
            evidences=(),
            processed_fixation_ids=(),
            excluded_fixation_ids=(),
            excluded_reasons={},
        )

    effective_fixation_ids = (
        tuple(target_fixation_ids)
        if target_fixation_ids is not None
        else tuple(plan.target_fixation_ids)
    )
    if plan.target_fixation_ids and not effective_fixation_ids:
        excluded_ids = list(plan.target_fixation_ids)
        return LegacyStrategyExecutionResult(
            strategy_kind=AoiStrategyKind.CUSTOM_YOLO_SEG,
            child_run_id=None,
            evidences=(),
            processed_fixation_ids=(),
            excluded_fixation_ids=tuple(excluded_ids),
            excluded_reasons={fid: "EXCLUDED_BY_CUSTOM_PREFLIGHT_OR_PREVIDEO" for fid in excluded_ids},
        )

    aoi_ids = [b.aoi_id for b in custom_bindings]
    child_context = {
        "parent_run_id": parent_run_id,
        "strategy_kind": AoiStrategyKind.CUSTOM_YOLO_SEG.value,
        "run_role": "child",
    }

    v3_run = v3_service.run_weighted_mapping_v3(
        project_id=project_id,
        recording_id=recording_id,
        analysis_source_id=plan.analysis_source_id,
        event_run_id=plan.event_run_id,
        config=v3_child_config(
            plan.config,
            min_score=plan.config.custom_min_score,
            lead_margin=plan.config.custom_lead_margin,
        ),
        aoi_ids=aoi_ids,
        fixation_ids=effective_fixation_ids if effective_fixation_ids else None,
        cancellation=cancellation,
        progress=progress,
        child_execution_context=child_context,
    )

    evidences: list[StrategyFixationEvidence] = []
    processed_ids: list[str] = []
    results = _v3_run_results(v3_run)
    _assert_v3_results_not_dropped(v3_run, results, AoiStrategyKind.CUSTOM_YOLO_SEG)
    for res in results:
        ev = to_strategy_evidence(
            res,
            recording_id,
            plan.analysis_source_id,
            plan.event_run_id,
            AoiStrategyKind.CUSTOM_YOLO_SEG,
        )
        evidences.append(ev)
        processed_ids.append(ev.fixation_key[3])

    processed_set = set(processed_ids)
    excluded_ids = [fid for fid in plan.target_fixation_ids if fid not in processed_set]

    return LegacyStrategyExecutionResult(
        strategy_kind=AoiStrategyKind.CUSTOM_YOLO_SEG,
        child_run_id=v3_run.run_id,
        evidences=tuple(evidences),
        processed_fixation_ids=tuple(processed_ids),
        excluded_fixation_ids=tuple(excluded_ids),
        excluded_reasons={fid: "EXCLUDED_BY_CUSTOM_PREFLIGHT_OR_PREVIDEO" for fid in excluded_ids},
    )
