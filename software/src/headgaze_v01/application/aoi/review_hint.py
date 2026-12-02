"""How close one composite mapping decision is to its match cutoff.

Review uses this to list the fixations worth a manual check.  The distance is
measured from the cutoff of the method that produced the score, as saved with
the run, because scores of different methods are not comparable.  Only facts
are computed here; the width of the review range is chosen in the UI.
"""

from __future__ import annotations

from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict

ReviewHintKind = Literal["NONE", "ABOVE_CUTOFF", "BELOW_CUTOFF", "OTHER_RULE", "OTHER_OBJECT", "AMBIGUOUS"]

# Evidence reasons written by the composite strategies.
SCORE_FLOOR_REASON_PREFIX = "below_min_score"
DOMINANT_OBJECT_REASON_PREFIX = "Dominant detection"

_CUTOFF_SETTING = {
    "REFERENCE_V3": "reference_min_score",
    "CUSTOM_YOLO_SEG": "photo_yolo_min_score",
    "PRETRAINED_YOLO": "pretrained_min_score",
}
_MATCHED = frozenset({"MATCHED", "MATCHED_LOW", "ASSIGNED"})


class ReviewHint(BaseModel):
    """Distance from the match cutoff and why the fixation is close to it.

    ``gap`` is None when there is nothing to check (kind ``NONE``), so no
    review range includes the fixation.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ReviewHintKind = "NONE"
    gap: float | None = None
    score: float | None = None
    aoi_id: str | None = None


def match_cutoffs(plan_config: Mapping[str, Any] | None) -> dict[str, float]:
    """Return the saved cutoff of each strategy; missing settings are left out."""
    cutoffs: dict[str, float] = {}
    for strategy, setting in _CUTOFF_SETTING.items():
        value = _number((plan_config or {}).get(setting))
        if value is not None:
            cutoffs[strategy] = value
    return cutoffs


def build_review_hint(decision: Mapping[str, Any], cutoffs: Mapping[str, float]) -> ReviewHint | None:
    """Return the hint for one saved decision, or None if the run cannot tell.

    None (old runs without saved cutoffs or evidence) differs from kind
    ``NONE``, which means that the fixation is not worth a check.
    """
    evidences = decision.get("candidate_evidences")
    if not cutoffs or not isinstance(evidences, (list, tuple)):
        return None
    status = str(decision.get("assignment_status") or "").strip().upper()
    if status == "AMBIGUOUS":
        return ReviewHint(kind="AMBIGUOUS", gap=0.0)
    if status in _MATCHED:
        cutoff = cutoffs.get(str(decision.get("winning_strategy") or ""))
        score = _number(decision.get("primary_score"))
        if cutoff is None or score is None:
            return ReviewHint()
        return ReviewHint(
            kind="ABOVE_CUTOFF",
            gap=max(0.0, score - cutoff),
            score=score,
            aoi_id=_text(decision.get("primary_aoi_id")),
        )
    if status != "UNMAPPED":
        return ReviewHint()
    hints = [
        hint
        for evidence in evidences
        if isinstance(evidence, Mapping) and (hint := _unmatched_hint(evidence, cutoffs)) is not None
    ]
    # The closest evidence decides; on a tie the higher-priority strategy, listed first, wins.
    return min(hints, key=lambda hint: hint.gap, default=ReviewHint())


def _unmatched_hint(evidence: Mapping[str, Any], cutoffs: Mapping[str, float]) -> ReviewHint | None:
    strategy = str(evidence.get("strategy_kind") or "")
    cutoff = cutoffs.get(strategy)
    score = _number(evidence.get("native_score"))
    if cutoff is None or not score or evidence.get("native_status") != "NOT_MATCHED":
        return None
    aoi_id = _text(evidence.get("aoi_id"))
    reason = str(evidence.get("reason") or "")
    if strategy == "PRETRAINED_YOLO":
        if aoi_id is None:
            return None  # The score belongs to an object outside the AOI library.
        if reason.startswith(DOMINANT_OBJECT_REASON_PREFIX):
            if score < cutoff:
                return None
            return ReviewHint(kind="OTHER_OBJECT", gap=0.0, score=score, aoi_id=aoi_id)
        if score >= cutoff:
            return None
        return ReviewHint(kind="BELOW_CUTOFF", gap=cutoff - score, score=score, aoi_id=aoi_id)
    # Reference and custom matching: a high score can still fail a rule such as frame support.
    kind: ReviewHintKind = "BELOW_CUTOFF" if reason.startswith(SCORE_FLOOR_REASON_PREFIX) else "OTHER_RULE"
    return ReviewHint(kind=kind, gap=max(0.0, cutoff - score), score=score, aoi_id=aoi_id)


def _number(value: Any) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str | None:
    return str(value or "").strip() or None
