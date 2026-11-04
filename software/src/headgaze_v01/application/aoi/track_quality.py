"""Object-specific and temporal quality checks for AOI tracking masks.

The Cutie runtime always returns a hard object label for every pixel.  This
module therefore treats visibility as a separate decision from segmentation:
an object profile is learned from masks that have already been accepted, and
large temporal or geometric changes move the AOI into an uncertain/lost state
until an independent re-identification step confirms it.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
import math
from typing import Optional

import numpy as np


class TrackQualityState(str, Enum):
    TRACKED = "TRACKED"
    UNCERTAIN = "UNCERTAIN"
    LOST = "LOST"
    REACQUIRING = "REACQUIRING"


@dataclass(frozen=True)
class TrackQualityDecision:
    accepted: bool
    state: TrackQualityState
    quality_score: Optional[float]
    requires_external_validation: bool = False
    reacquired: bool = False
    reason: str = ""


@dataclass(frozen=True)
class _MaskFeatures:
    area: float
    aspect: float
    fill: float
    centroid_x: float
    centroid_y: float


def _features(mask: np.ndarray) -> Optional[_MaskFeatures]:
    if mask is None or np.asarray(mask).ndim != 2:
        return None
    ys, xs = np.nonzero(np.asarray(mask) > 0)
    if len(xs) == 0:
        return None
    width = float(xs.max() - xs.min() + 1)
    height = float(ys.max() - ys.min() + 1)
    area = float(len(xs))
    return _MaskFeatures(
        area=area,
        aspect=width / max(height, 1.0),
        fill=area / max(width * height, 1.0),
        centroid_x=float(xs.mean()),
        centroid_y=float(ys.mean()),
    )


def _iou(left: np.ndarray, right: np.ndarray) -> float:
    left_bool = np.asarray(left) > 0
    right_bool = np.asarray(right) > 0
    union = np.count_nonzero(left_bool | right_bool)
    if union == 0:
        return 1.0
    return float(np.count_nonzero(left_bool & right_bool) / union)


class AdaptiveObjectQualityEvaluator:
    """Evaluate one AOI using its own accepted-mask history.

    Raw Cutie probabilities are retained for provenance but are deliberately
    not used as a global visibility threshold.  The evaluator uses robust
    deviations from the AOI's own geometry profile and temporal continuity,
    then requires an external validator before accepting a reappearance.
    """

    def __init__(
        self,
        anchor_mask: np.ndarray,
        *,
        warmup_frames: int = 5,
        lost_after_bad_frames: int = 2,
        reacquisition_confirmation_frames: int = 2,
        history_size: int = 32,
    ) -> None:
        anchor_features = _features(anchor_mask)
        if anchor_features is None:
            raise ValueError("An AOI quality profile requires a non-empty anchor mask.")
        if warmup_frames < 0:
            raise ValueError("warmup_frames must be non-negative")
        if lost_after_bad_frames < 1:
            raise ValueError("lost_after_bad_frames must be positive")
        if reacquisition_confirmation_frames < 1:
            raise ValueError("reacquisition_confirmation_frames must be positive")
        if history_size < 2:
            raise ValueError("history_size must be at least 2")

        self._anchor_features = anchor_features
        self._anchor_mask = (np.asarray(anchor_mask) > 0).astype(np.uint8)
        self._warmup_frames = warmup_frames
        self._lost_after_bad_frames = lost_after_bad_frames
        self._reacquisition_confirmation_frames = reacquisition_confirmation_frames
        self._history: deque[_MaskFeatures] = deque(maxlen=history_size)
        self._previous_mask: Optional[np.ndarray] = None
        self._accepted_count = 0
        self._bad_streak = 0
        self._missing_streak = 0
        self._reacquisition_streak = 0
        self._state = TrackQualityState.TRACKED

    @property
    def state(self) -> TrackQualityState:
        return self._state

    def reset_to_anchor(self) -> None:
        """Reset temporal state when a new forward/backward pass starts."""
        self._history.clear()
        self._previous_mask = None
        self._accepted_count = 0
        self._bad_streak = 0
        self._missing_streak = 0
        self._reacquisition_streak = 0
        self._state = TrackQualityState.TRACKED

    def evaluate(
        self,
        mask: Optional[np.ndarray],
        *,
        raw_score: Optional[float] = None,
        external_validated: bool = False,
    ) -> TrackQualityDecision:
        """Return a visibility decision for one candidate mask.

        ``raw_score`` is intentionally diagnostic only.  A finite score of
        any value cannot override the object-specific and temporal checks.
        ``external_validated`` is used only for a candidate after a gap or a
        continuity failure.
        """
        del raw_score  # kept in the API for explicit provenance, not gating
        current = _features(mask)
        if current is None:
            self._missing_streak += 1
            self._bad_streak += 1
            # A missing Cutie mask is expected while the runtime is being
            # reacquired.  Do not erase confirmations already obtained from
            # an independent validator merely because the tracker produced
            # another empty frame between two external checks.
            self._state = (
                TrackQualityState.LOST
                if self._missing_streak >= self._lost_after_bad_frames
                else TrackQualityState.UNCERTAIN
            )
            return TrackQualityDecision(
                accepted=False,
                state=self._state,
                quality_score=0.0,
                reason="empty_mask",
            )

        if self._missing_streak > 0:
            if not external_validated:
                self._state = TrackQualityState.REACQUIRING
                return TrackQualityDecision(
                    accepted=False,
                    state=self._state,
                    quality_score=self._profile_score(current),
                    requires_external_validation=True,
                    reason="candidate_after_visibility_gap",
                )
            self._reacquisition_streak += 1
            if self._reacquisition_streak < self._reacquisition_confirmation_frames:
                self._state = TrackQualityState.REACQUIRING
                return TrackQualityDecision(
                    accepted=False,
                    state=self._state,
                    quality_score=self._profile_score(current),
                    requires_external_validation=True,
                    reason="reacquisition_confirmation_pending",
                )
            self._accept(current, mask)
            self._state = TrackQualityState.TRACKED
            self._missing_streak = 0
            self._bad_streak = 0
            self._reacquisition_streak = 0
            return TrackQualityDecision(
                accepted=True,
                state=self._state,
                quality_score=self._profile_score(current),
                reacquired=True,
                reason="external_reacquisition_confirmed",
            )

        quality_score, continuity_break, geometry_break = self._score(current, mask)
        in_warmup = self._accepted_count < self._warmup_frames
        if not in_warmup and (continuity_break or geometry_break):
            self._bad_streak += 1
            self._missing_streak += 1
            self._reacquisition_streak = 0
            self._state = (
                TrackQualityState.LOST
                if self._bad_streak >= self._lost_after_bad_frames
                else TrackQualityState.UNCERTAIN
            )
            return TrackQualityDecision(
                accepted=False,
                state=self._state,
                quality_score=quality_score,
                requires_external_validation=True,
                reason=(
                    "temporal_continuity_break"
                    if continuity_break
                    else "object_profile_deviation"
                ),
            )

        self._accept(current, mask)
        self._state = TrackQualityState.TRACKED
        self._missing_streak = 0
        self._bad_streak = 0
        self._reacquisition_streak = 0
        return TrackQualityDecision(
            accepted=True,
            state=self._state,
            quality_score=quality_score,
            reason="profile_and_temporal_checks_passed",
        )

    def _accept(self, current: _MaskFeatures, mask: np.ndarray) -> None:
        self._history.append(current)
        self._previous_mask = (np.asarray(mask) > 0).astype(np.uint8).copy()
        self._accepted_count += 1

    def _profile_score(self, current: _MaskFeatures) -> float:
        scores = []
        for value, anchor in (
            (current.area, self._anchor_features.area),
            (current.aspect, self._anchor_features.aspect),
            (current.fill, self._anchor_features.fill),
        ):
            ratio = max(value, 1e-6) / max(anchor, 1e-6)
            scores.append(math.exp(-abs(math.log(ratio))))
        return float(np.mean(scores))

    def _score(
        self, current: _MaskFeatures, mask: np.ndarray
    ) -> tuple[float, bool, bool]:
        history = tuple(self._history) or (self._anchor_features,)
        geometry_scores: list[float] = []
        geometry_breaks = 0
        for value_name in ("area", "aspect", "fill"):
            values = np.asarray([getattr(item, value_name) for item in history], dtype=float)
            value = float(getattr(current, value_name))
            logs = np.log(np.maximum(values, 1e-6))
            median = float(np.median(logs))
            mad = float(np.median(np.abs(logs - median)))
            scale = max(1.4826 * mad, 0.08)
            z_value = abs(math.log(max(value, 1e-6)) - median) / scale
            geometry_scores.append(float(math.exp(-0.5 * min(z_value, 8.0))))
            if z_value >= 4.0:
                geometry_breaks += 1

        continuity_score = 1.0
        continuity_break = False
        if self._previous_mask is not None:
            previous = _features(self._previous_mask)
            assert previous is not None
            overlap = _iou(self._previous_mask, mask)
            displacement = math.hypot(
                current.centroid_x - previous.centroid_x,
                current.centroid_y - previous.centroid_y,
            ) / max(math.sqrt(previous.area), math.sqrt(current.area), 1.0)
            continuity_score = float(
                max(0.0, min(1.0, 0.5 * overlap + 0.5 * math.exp(-displacement / 3.0)))
            )
            continuity_break = overlap < 0.05 and displacement > 2.0

        quality_score = float(np.mean([*geometry_scores, continuity_score]))
        return quality_score, continuity_break, geometry_breaks >= 2
