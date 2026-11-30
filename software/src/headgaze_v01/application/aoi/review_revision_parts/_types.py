"""Shared exception and result types for ReviewRevisionService.

Moved verbatim from review_revision_service.py; re-exported there."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    MappingVersion,
    ReviewBatch,
    ReviewFixationView,
)


class ReviewRevisionConflict(ValueError):
    """Raised when a draft/batch no longer targets the selected branch head."""


class ReviewRevisionValidationError(ValueError):
    """Raised when a Review source, selection, or reference is inconsistent."""


class ReviewRevisionCancelled(RuntimeError):
    """Raised when a Review batch is cancelled before its child is committed."""


@dataclass(frozen=True)
class ReviewBatchExecution:
    """Result of one recording-scoped P1 batch commit."""

    batch: ReviewBatch
    versions: tuple[MappingVersion, ...]


@dataclass(frozen=True)
class ReviewRebuildResult:
    """Complete child snapshot produced by a Review rebuild executor.

    The executor owns inference and projection of the selected frames.  The
    revision service owns staging, delta persistence, CAS commit, and version
    lifecycle, so a Review rebuild cannot accidentally publish a second or
    divergent mapping graph.
    """

    masks: tuple[AoiMaskRevision, ...]
    track_states: tuple[AoiTrackState, ...]


@dataclass(frozen=True)
class FixationReviewCommit:
    """Result of one confirmed single-fixation revision (never a publish).

    L1 is draft-only: a confirmation is staged as a fixation decision draft
    (``draft``/``pending`` status) and ``version_id`` stays empty until the
    recording-level publish (L2) turns the staged decisions into exactly one
    immutable child version.  ``duplicate`` marks an idempotent retry that
    reused an already staged draft instead of creating a second one;
    ``draft_id`` names that draft and is ``None`` when the confirmation was a
    no-op restore (nothing staged).
    """

    version_id: str
    parent_version_id: str
    fixation: ReviewFixationView
    batch_id: str = ""
    duplicate: bool = False
    draft_id: str | None = None


@dataclass(frozen=True)
class ReviewSessionSummary:
    """Recording-level Review progress for the operation settlement area.

    ``confirmed`` counts fixations whose effective decision carries a manual
    source in the reviewed head (including earlier sessions); ``unreviewed``
    is the remainder, and ``can_publish`` mirrors the publish gate exactly.
    """

    head_version_id: str | None
    published_version_id: str | None = None
    review_session_id: str | None = None
    published_at_utc: str | None = None
    total_fixations: int = 0
    confirmed_fixations: int = 0
    unreviewed_fixations: int = 0
    effective_fixations: int = 0
    pending_draft_count: int = 0
    can_publish: bool = False
    blocking_reason: str | None = None
    staged_fixation_count: int = 0


@dataclass(frozen=True)
class _CompositeFrameObjectIndex:
    """Index over frame_objects.json that keeps the original per-frame iteration order.

    ``entries`` holds ``(frame_idx, raw objects value)`` in file order.  The raw
    value is kept so that iterating a frame reproduces the single-pass loader
    exactly, including its error behaviour for malformed ``objects`` values.
    ``positions_by_frame`` maps each frame index to its positions in ``entries``.
    """

    entries: tuple[tuple[int, object], ...]
    positions_by_frame: Mapping[int, tuple[int, ...]]
