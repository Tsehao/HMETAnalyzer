"""Normalize AOI confidence into compact Review timeline data."""

from __future__ import annotations

from dataclasses import dataclass

from headgaze_v01.application.aoi.models import (
    AoiTrackState,
    ConfidenceInterval,
    ConfidenceLevel,
    ConfidenceSample,
    ReviewIssue,
    ReviewIssueStatus,
)


@dataclass(frozen=True)
class ConfidenceThresholds:
    """Configurable confidence boundaries used by the first Review release."""

    high: float = 0.75
    low: float = 0.40

    def __post_init__(self) -> None:
        if not 0.0 <= self.low < self.high <= 1.0:
            raise ValueError("confidence thresholds must satisfy 0 <= low < high <= 1")


class ConfidenceService:
    """Convert existing frame scores into intervals and system Review issues."""

    def __init__(self, thresholds: ConfidenceThresholds | None = None) -> None:
        self.thresholds = thresholds or ConfidenceThresholds()

    def normalize_samples(self, states: list[AoiTrackState] | tuple[AoiTrackState, ...]) -> list[ConfidenceSample]:
        samples: list[ConfidenceSample] = []
        for state in states:
            confidence = state.quality_score if state.quality_score is not None else state.model_score_raw
            samples.append(
                ConfidenceSample(
                    frame_index=state.frame_idx,
                    aoi_id=state.aoi_id,
                    confidence=confidence,
                    level=self._level_for(confidence),
                )
            )
        return sorted(samples, key=lambda sample: (sample.aoi_id, sample.frame_index))

    def to_intervals(self, samples: list[ConfidenceSample] | tuple[ConfidenceSample, ...]) -> list[ConfidenceInterval]:
        intervals: list[ConfidenceInterval] = []
        current: ConfidenceInterval | None = None
        for sample in sorted(samples, key=lambda item: (item.aoi_id, item.frame_index)):
            if current is not None and self._can_extend(current, sample):
                min_confidence = self._min_confidence(current.min_confidence, sample.confidence)
                current = current.model_copy(update={"end_frame": sample.frame_index, "min_confidence": min_confidence})
                intervals[-1] = current
                continue

            current = ConfidenceInterval(
                start_frame=sample.frame_index,
                end_frame=sample.frame_index,
                aoi_id=sample.aoi_id,
                level=sample.level,
                min_confidence=sample.confidence,
            )
            intervals.append(current)
        return intervals

    def build_system_issues(
        self,
        review_session_id: str,
        intervals: list[ConfidenceInterval] | tuple[ConfidenceInterval, ...],
    ) -> list[ReviewIssue]:
        issues: list[ReviewIssue] = []
        for interval in intervals:
            if interval.level not in {ConfidenceLevel.LOW, ConfidenceLevel.MISSING}:
                continue
            issue_type = "missing_mapping" if interval.level is ConfidenceLevel.MISSING else "low_confidence"
            severity = "blocking" if interval.level is ConfidenceLevel.MISSING else "warning"
            issues.append(
                ReviewIssue(
                    issue_id=(
                        f"ISSUE_CONF_{review_session_id}_{interval.aoi_id}_"
                        f"{interval.start_frame}_{interval.end_frame}"
                    ),
                    review_session_id=review_session_id,
                    aoi_id=interval.aoi_id,
                    start_frame=interval.start_frame,
                    end_frame=interval.end_frame,
                    anchor_frame=interval.start_frame,
                    issue_type=issue_type,
                    severity=severity,
                    source="system",
                    confidence_min=interval.min_confidence,
                    status=ReviewIssueStatus.OPEN,
                )
            )
        return issues

    def _level_for(self, confidence: float | None) -> ConfidenceLevel:
        if confidence is None:
            return ConfidenceLevel.MISSING
        if confidence >= self.thresholds.high:
            return ConfidenceLevel.HIGH
        if confidence >= self.thresholds.low:
            return ConfidenceLevel.MEDIUM
        return ConfidenceLevel.LOW

    @staticmethod
    def _can_extend(current: ConfidenceInterval, sample: ConfidenceSample) -> bool:
        return (
            current.aoi_id == sample.aoi_id
            and current.level is sample.level
            and sample.frame_index == current.end_frame + 1
        )

    @staticmethod
    def _min_confidence(current: float | None, next_value: float | None) -> float | None:
        if current is None:
            return next_value
        if next_value is None:
            return current
        return min(current, next_value)

