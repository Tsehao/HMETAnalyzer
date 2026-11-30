"""Versioned Page7 review edits and effective mapping snapshots.

This module is intentionally independent from the Qt/application DTO layer.
It is the single V01 boundary for the Review page's source lineage, sparse
assignment edits, and immutable child-version commits.  The legacy mapping
artifacts are normalized once per source snapshot; frame rendering can then
read a cached in-memory snapshot instead of hashing the source bundle or
decoding a full video/PNG collection for every frame.
"""

from __future__ import annotations

import copy
import csv
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
from collections.abc import Callable
from typing import Iterable, Mapping, Sequence

import pyarrow as pa
import pyarrow.parquet as pq
import numpy as np
from PIL import Image

from headgaze_v01.application.aoi.mapping_version_service import MappingVersionService
from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    EffectiveMappingSnapshot,
    FrameRangeSelection,
    MappingAssignment,
    MappingAssignmentStatus,
    MaskSource,
    MappingVersion,
    PublishedMappingPointer,
    ReviewBatch,
    ReviewBatchStatus,
    ReviewDraftStatus,
    ReviewEditDraft,
    ReviewEditType,
    ReviewFixationView,
    ReviewReference,
    ReviewSourceArtifact,
    ReviewSourceSnapshot,
)
from headgaze_v01.application.aoi.rle import decode_mask, encode_mask
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_dirs, source_aoi_path
from headgaze_v01.application.aoi.v3_review_artifacts import (
    V3ReviewArtifactError,
    read_v3_artifact_index,
    read_v3_indexed_csv,
)
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.domain.manifests import RecordingManifest, SourceFilesManifest
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.mapping_version_store import MappingVersionStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path
from headgaze_v01.infrastructure.artifact_read_cache import cached_read
from headgaze_v01.application.aoi.review_revision_parts.source_lineage import SourceLineageMixin
from headgaze_v01.application.aoi.review_revision_parts.legacy_source_discovery import LegacySourceDiscoveryMixin
from headgaze_v01.application.aoi.review_revision_parts.effective_snapshot import EffectiveSnapshotMixin
from headgaze_v01.application.aoi.review_revision_parts.drafts import DraftMutationMixin
from headgaze_v01.application.aoi.review_revision_parts.references import ReferenceMixin
from headgaze_v01.application.aoi.review_revision_parts.batches import BatchExecutionMixin
from headgaze_v01.application.aoi.review_revision_parts.review_sessions import ReviewSessionMixin
from headgaze_v01.application.aoi.review_revision_parts.mask_materialization import MaskMaterializationMixin
from headgaze_v01.application.aoi.review_revision_parts.legacy_assignment_reads import LegacyAssignmentReadMixin
from headgaze_v01.application.aoi.review_revision_parts.legacy_mask_reads import LegacyMaskReadMixin
from headgaze_v01.application.aoi.review_revision_parts.common import CommonHelpersMixin

# Names below are re-exported so that ``from ...review_revision_service import X``
# keeps working; the implementations live in ``review_revision_parts``.
from headgaze_v01.application.aoi.review_revision_parts._types import (
    FixationReviewCommit,
    ReviewBatchExecution,
    ReviewRebuildResult,
    ReviewRevisionCancelled,
    ReviewRevisionConflict,
    ReviewRevisionValidationError,
    ReviewSessionSummary,
    _CompositeFrameObjectIndex,
)
from headgaze_v01.application.aoi.review_revision_parts._shared import (
    _COMPOSITE_FRAME_INDEX_KIND,
    _COMPOSITE_RUN_JSON_KIND,
    _FILE_SHA256_CACHE,
    _FILE_SHA256_LOCK,
    _MAX_FILE_SHA256_ENTRIES,
    _load_composite_frame_index,
    _load_json_document,
    _read_composite_run_manifest,
)


class ReviewRevisionService(
    SourceLineageMixin,
    LegacySourceDiscoveryMixin,
    EffectiveSnapshotMixin,
    DraftMutationMixin,
    ReferenceMixin,
    BatchExecutionMixin,
    ReviewSessionMixin,
    MaskMaterializationMixin,
    LegacyAssignmentReadMixin,
    LegacyMaskReadMixin,
    CommonHelpersMixin,
):
    """Build source snapshots and commit non-destructive Review revisions.

    P1 supports a recording-scoped UNASSIGN batch.  REBUILD execution is
    delegated to the V01 adapter so the same Cutie propagation backend used by
    the existing recompute path is reused without copying that pipeline here.
    """

    _DELTA_FILENAME = "review_delta.json"

    _UNASSIGNABLE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
    }

    _WITHDRAWABLE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
        # Older workers persisted these terminal attempt states directly.
        # They remain withdrawable because withdrawing an intent is safe and
        # does not touch the immutable mapping graph.
        ReviewDraftStatus.FAILED,
        ReviewDraftStatus.CANCELLED,
    }

    _RETRYABLE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
        ReviewDraftStatus.FAILED,
        ReviewDraftStatus.CANCELLED,
    }

    # An idempotency key deduplicates an intent while that intent is still
    # active.  A terminal record must not permanently prevent an operator
    # from reviewing the same AOI/fixation again, including from v0.
    _ACTIVE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
        ReviewDraftStatus.RUNNING,
    }

    # These are the only matching outcomes that Review may expose as an AOI
    # attribution.  ``MATCHED_LOW`` remains a reviewable, low-confidence
    # attribution; ambiguous and unmatched outcomes stay candidate metadata
    # and must never become active AOI overlays.
    _DISPLAYABLE_AOI_MATCH_STATUSES = frozenset({"MATCHED", "MATCHED_LOW"})

    def __init__(
        self,
        store: FilesystemStore,
        mapping_versions: MappingVersionService | None = None,
        analysis_source_service=None,
        aoi_library_service=None,
    ) -> None:
        self._store = store
        self._mapping_versions = mapping_versions or MappingVersionService(store)
        self._version_store = MappingVersionStore(store)
        self._analysis_source_service = analysis_source_service
        # The V01 adapter injects the project's canonical AOI library here.
        # Keeping the dependency optional preserves isolated source-artifact
        # tests and older callers; production fixation assignment drafts are
        # rejected when their target is absent from this library.
        self._aoi_library_service = aoi_library_service
        self._source_cache: dict[tuple[str, ...], ReviewSourceSnapshot] = {}
        self._effective_cache: dict[
            tuple[str, str, str, str], EffectiveMappingSnapshot
        ] = {}
        self._legacy_frame_mask_cache: dict[
            tuple[str, str, int], tuple[AoiMaskRevision, ...]
        ] = {}

    @staticmethod
    def _check_cancelled(cancellation: object | None) -> None:
        if ReviewRevisionService._cancel_requested(cancellation):
            raise ReviewRevisionCancelled("Review batch cancelled")

    # ------------------------------------------------------------------
    # Effective fixation artifacts (two-tier Review confirm flow)
    # ------------------------------------------------------------------

    # Only these batches can derive their child effective table from the shared
    # fixation applier.  REBUILD/legacy batches also rewrite masks, so their
    # versions stay delta-only and remain reproducible through delta replay.
    _FIXATION_DECISION_OPERATIONS = frozenset(
        {
            ReviewEditType.ASSIGN_FIXATION_AOI.value,
            ReviewEditType.UNASSIGN_FIXATION_AOI.value,
            ReviewEditType.MARK_NON_FIXATION.value,
            ReviewEditType.RESTORE_AUTO_DECISION.value,
        }
    )

    _EFFECTIVE_ARTIFACT_NAMES = (
        "effective_fixation_assignments.parquet",
        "fixation_aoi_effective.csv",
    )

    _EFFECTIVE_CSV_COLUMNS = (
        "fixation_id",
        "event_run_id",
        "frame_start",
        "frame_end",
        "effective_aoi_id",
        "effective_decision",
        "effective_reason",
        "decision_source",
        "automatic_aoi_id",
        "automatic_status",
        "automatic_confidence",
        "automatic_confidence_class",
        "automatic_reason",
        "evidence_frame_count",
        "decision_version_id",
    )

    @staticmethod
    def _mask_frames(mask_dir: Path) -> tuple[int, ...]:
        return tuple(ReviewRevisionService._mask_paths(mask_dir))

    @staticmethod
    def _read_source_entries(recording_dir: Path) -> tuple[ReviewSourceArtifact, ...]:
        manifest_path = recording_dir / "source_files.json"
        if manifest_path.is_file():
            try:
                manifest = SourceFilesManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
            except Exception as error:
                raise ReviewRevisionValidationError("source_files.json is unreadable") from error
            return tuple(
                ReviewSourceArtifact(
                    relative_path=f"source/{item.relative_path}",
                    sha256=item.sha256,
                    size_bytes=item.size_bytes,
                    file_kind=item.file_kind,
                )
                for item in sorted(manifest.root, key=lambda item: item.relative_path)
            )
        source_dir = recording_dir / "source"
        if not source_dir.is_dir():
            raise ReviewRevisionValidationError("recording source directory is missing")
        entries: list[ReviewSourceArtifact] = []
        for path in sorted(item for item in source_dir.rglob("*") if item.is_file()):
            entries.append(
                ReviewSourceArtifact(
                    relative_path=path.relative_to(recording_dir).as_posix(),
                    sha256=ReviewRevisionService._sha256_file(path),
                    size_bytes=path.stat().st_size,
                    file_kind="source",
                )
            )
        return tuple(entries)

    @staticmethod
    def _hash_source_entries(entries: Iterable[ReviewSourceArtifact]) -> str:
        canonical = [
            {
                "relative_path": item.relative_path,
                "sha256": item.sha256,
                "size_bytes": item.size_bytes,
                "file_kind": item.file_kind,
            }
            for item in sorted(entries, key=lambda item: item.relative_path)
        ]
        return ReviewRevisionService._canonical_hash(canonical)

    @staticmethod
    def _source_video_hash(
        recording_dir: Path,
        entries: Sequence[ReviewSourceArtifact],
    ) -> str:
        video_entry = next((item for item in entries if item.relative_path == "source/sceneview.mp4"), None)
        if video_entry is not None and video_entry.sha256:
            return video_entry.sha256
        video_path = recording_dir / "source" / "sceneview.mp4"
        if not video_path.is_file():
            raise ReviewRevisionValidationError("sceneview.mp4 is missing from the selected source")
        return ReviewRevisionService._sha256_file(video_path)
