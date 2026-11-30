"""Public AOI Review type, exception and result surface for the app bridge and tests.

Re-exports the Review models, recompute progress types, revision exceptions
and artifact exceptions the bridge needs.  The exception classes are the same
objects the Core raises, so ``except`` clauses in the bridge keep working.
Review computation, file access and mask math go through ``HeadGazeEngine``
methods instead.
"""

from __future__ import annotations

from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    CorrectionRequest,
    CorrectionStatus,
    EditedSeedMask,
    FrameRangeSelection,
    MaskSource,
    ReviewDraftStatus,
    ReviewEditType,
    ReviewIssueStatus,
    TrackState,
)
from headgaze_v01.application.aoi.recompute_service import RecomputeProgress
from headgaze_v01.application.aoi.review_revision_service import (
    ReviewRebuildResult,
    ReviewRevisionConflict,
    ReviewRevisionValidationError,
)
from headgaze_v01.application.aoi.trackers.base import TrackedFrameResult
from headgaze_v01.application.aoi.v3_review_artifacts import V3ReviewArtifactError

__all__ = [
    "AoiMaskRevision",
    "AoiTrackState",
    "CorrectionRequest",
    "CorrectionStatus",
    "EditedSeedMask",
    "FrameRangeSelection",
    "MaskSource",
    "RecomputeProgress",
    "ReviewDraftStatus",
    "ReviewEditType",
    "ReviewIssueStatus",
    "ReviewRebuildResult",
    "ReviewRevisionConflict",
    "ReviewRevisionValidationError",
    "TrackState",
    "TrackedFrameResult",
    "V3ReviewArtifactError",
]
