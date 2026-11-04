"""Pure deterministic priority arbitration across multiple AOI strategies.

Implements the strict multi-tier hierarchy:
  Tier 10: REFERENCE_V3 (Frame AOI and legacy Photo reference)
  Tier 20: CUSTOM_YOLO_SEG (Self-trained photo segmentation)
  Tier 30: PRETRAINED_YOLO (Pretrained YOLO detector)
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from headgaze_v01.application.aoi.composite.contracts import (
    CompositeFixationDecision,
    StrategyFixationEvidence,
    strategy_priority,
)


def resolve_fixation_priority(
    fixation_key: tuple[str, str, str, str],
    evidences: Sequence[StrategyFixationEvidence],
    *,
    aoi_parent_map: Mapping[str, Optional[str]] | None = None,
    manual_override: Optional[Mapping[str, Any]] = None,
) -> CompositeFixationDecision:
    """Arbitrate the winning AOI for one target fixation across all strategy candidates.

    Pure function: no network, model, or filesystem I/O.
    """
    fixation_id = fixation_key[3]
    candidate_evidences = tuple(evidences)
    parent_map = aoi_parent_map or {}

    # 1. Manual review decision takes highest precedence
    if manual_override is not None:
        edit_type = str(manual_override.get("edit_type", "")).upper()
        if edit_type in ("UNASSIGN_FIXATION_AOI", "UNASSIGN"):
            # Fixation exists but has explicitly no effective AOI
            # Lower-level automated strategies must NOT fill back!
            return CompositeFixationDecision(
                fixation_id=fixation_id,
                fixation_key=fixation_key,
                primary_aoi_id=None,
                secondary_aoi_id=None,
                winning_strategy=None,
                assignment_status="UNMAPPED",
                unmapped_reason="MANUAL_UNASSIGNED",
                candidate_evidences=candidate_evidences,
            )
        if edit_type in ("MARK_NON_FIXATION", "NON_FIXATION"):
            return CompositeFixationDecision(
                fixation_id=fixation_id,
                fixation_key=fixation_key,
                primary_aoi_id=None,
                secondary_aoi_id=None,
                winning_strategy=None,
                assignment_status="NOT_PROCESSED",
                unmapped_reason="NON_FIXATION",
                candidate_evidences=candidate_evidences,
            )
        if edit_type in ("ASSIGN_FIXATION_AOI", "ASSIGN"):
            assigned_aoi_id = manual_override.get("aoi_id")
            return CompositeFixationDecision(
                fixation_id=fixation_id,
                fixation_key=fixation_key,
                primary_aoi_id=assigned_aoi_id,
                secondary_aoi_id=None,
                winning_strategy=None,
                assignment_status="MATCHED",
                unmapped_reason="MANUAL_ASSIGNED",
                candidate_evidences=candidate_evidences,
            )

    if not candidate_evidences:
        return CompositeFixationDecision(
            fixation_id=fixation_id,
            fixation_key=fixation_key,
            primary_aoi_id=None,
            secondary_aoi_id=None,
            winning_strategy=None,
            assignment_status="UNMAPPED",
            unmapped_reason="NO_STRATEGY_EVIDENCE",
            candidate_evidences=(),
        )

    # 2. Group evidences by strategy tier
    tiers: dict[int, list[StrategyFixationEvidence]] = {}
    for ev in candidate_evidences:
        tier = strategy_priority(ev.strategy_kind)
        tiers.setdefault(tier, []).append(ev)

    sorted_tier_keys = sorted(tiers.keys())

    # 3. Evaluate tiers from highest priority (10) to lowest (30)
    for tier in sorted_tier_keys:
        tier_evs = tiers[tier]
        strategy_name = tier_evs[0].strategy_kind.value

        # A) Fail-closed check: FAILED or UNAVAILABLE blocks silent descent
        failed_ev = next(
            (ev for ev in tier_evs if ev.native_status in ("FAILED", "UNAVAILABLE")),
            None,
        )
        if failed_ev is not None:
            return CompositeFixationDecision(
                fixation_id=fixation_id,
                fixation_key=fixation_key,
                primary_aoi_id=None,
                secondary_aoi_id=None,
                winning_strategy=None,
                assignment_status="UNAVAILABLE",
                unmapped_reason=f"{strategy_name}_EXECUTION_FAILED: {failed_ev.reason or 'model/input error'}",
                candidate_evidences=candidate_evidences,
            )

        # B) High-tier ambiguity check: AMBIGUOUS blocks silent descent
        ambiguous_ev = next(
            (ev for ev in tier_evs if ev.native_status == "AMBIGUOUS"),
            None,
        )
        if ambiguous_ev is not None:
            return CompositeFixationDecision(
                fixation_id=fixation_id,
                fixation_key=fixation_key,
                primary_aoi_id=None,
                secondary_aoi_id=None,
                winning_strategy=None,
                assignment_status="AMBIGUOUS",
                unmapped_reason=f"{strategy_name}_AMBIGUOUS: {ambiguous_ev.reason or 'candidate score margin below threshold'}",
                candidate_evidences=candidate_evidences,
            )

        # C) Matched candidates in this tier
        matched_evs = [ev for ev in tier_evs if ev.native_status == "MATCHED"]
        if len(matched_evs) > 1:
            # Sort by native_score descending
            matched_evs.sort(key=lambda item: item.native_score, reverse=True)
            top1 = matched_evs[0]
            top2 = matched_evs[1]
            margin = top1.native_score - top2.native_score
            min_margin = max(top1.native_margin, 0.05)
            if margin < min_margin:
                return CompositeFixationDecision(
                    fixation_id=fixation_id,
                    fixation_key=fixation_key,
                    primary_aoi_id=None,
                    secondary_aoi_id=None,
                    winning_strategy=None,
                    assignment_status="AMBIGUOUS",
                    unmapped_reason=f"{strategy_name}_SAME_TIER_CONFLICT: AOI '{top1.aoi_id}' vs '{top2.aoi_id}' margin {margin:.3f} < {min_margin:.3f}",
                    candidate_evidences=candidate_evidences,
                )
            winner = top1
        elif len(matched_evs) == 1:
            winner = matched_evs[0]
        else:
            winner = None

        if winner is not None:
            # Winner found at this tier!
            # Find suppressed lower-tier evidences and check for secondary / parent evidence
            suppressed = [ev for ev in candidate_evidences if ev != winner]
            secondary_aoi_id: Optional[str] = None

            # Check if any lower-tier matched candidate has parent relationship or same-object evidence
            for other in suppressed:
                if other.native_status == "MATCHED":
                    # Check parent relationship: does winner declare other as parent?
                    if parent_map.get(winner.aoi_id) == other.aoi_id:
                        secondary_aoi_id = other.aoi_id
                        break
                    # Or do candidate_object_ids overlap?
                    if winner.candidate_object_ids and other.candidate_object_ids:
                        overlap = set(winner.candidate_object_ids) & set(other.candidate_object_ids)
                        if overlap:
                            secondary_aoi_id = other.aoi_id
                            break

            return CompositeFixationDecision(
                fixation_id=fixation_id,
                fixation_key=fixation_key,
                primary_aoi_id=winner.aoi_id,
                secondary_aoi_id=secondary_aoi_id,
                winning_strategy=winner.strategy_kind,
                assignment_status="MATCHED",
                unmapped_reason=None,
                primary_score=winner.native_score,
                primary_margin=winner.native_margin,
                candidate_evidences=candidate_evidences,
                suppressed_evidences=tuple(suppressed),
            )

        # If not matched, fall through to lower tier

    # 4. All tiers evaluated and none matched
    return CompositeFixationDecision(
        fixation_id=fixation_id,
        fixation_key=fixation_key,
        primary_aoi_id=None,
        secondary_aoi_id=None,
        winning_strategy=None,
        assignment_status="UNMAPPED",
        unmapped_reason="ALL_STRATEGIES_NOT_MATCHED",
        candidate_evidences=candidate_evidences,
    )
