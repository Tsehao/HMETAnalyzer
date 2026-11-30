"""V01 Review Adapter implementing ReviewPort."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator
import json
from pathlib import Path
import threading
import uuid

import numpy as np

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import (
    GetEventTimelineWindowRequest,
    GetGazePageRequest,
    GetGazeWindowPageRequest,
    ListEventRunsRequest,
    ResolveAnalysisSourceRequest,
)
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import (
    AoiMaskRevision,
    AoiTrackState,
    CorrectionRequest,
    CorrectionStatus,
    EditedSeedMask,
    FrameRangeSelection,
    MaskSource,
    RecomputeProgress,
    ReviewDraftStatus,
    ReviewEditType,
    ReviewIssueStatus,
    ReviewRebuildResult,
    ReviewRevisionConflict,
    ReviewRevisionValidationError,
    TrackedFrameResult,
    TrackState,
)

from hmet_analyzer.application.dto.review import (
    ConfidenceIntervalView,
    CorrectionRequestView,
    EditedSeedMaskView,
    EventItemView,
    FixationReviewCommitRequest,
    FixationReviewCommitResult,
    GazeSampleView,
    AoiMappingSummaryView,
    MappingAssignmentView,
    MappingAnnotationView,
    MappingFrameDataView,
    MappingFrameStateView,
    MappingOverlayExportView,
    MappingRunStatisticsView,
    MappingBranchView,
    MappingMaskView,
    MappingVersionView,
    PublishedMappingView,
    PublishReviewSessionRequest,
    PublishReviewSessionResult,
    ReviewBatchResultView,
    ReviewBatchView,
    ReviewBatchProgressView,
    ReviewDraftView,
    ReviewFixationContextView,
    ReviewFixationView,
    ReviewReferenceView,
    ReviewIssueView,
    ReviewSessionSummaryView,
    ReviewSessionView,
    RecomputeProgressView,
    RecomputeResultView,
)
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.review_port import ReviewPort
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.infrastructure.v01.review_adapter_parts._shared import _read_run_manifest
from hmet_analyzer.infrastructure.v01.review_adapter_parts.gaze_access import GazeAccessMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.native_events import NativeEventsMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.mapping_runs import MappingRunsMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.mapping_versions import MappingVersionsMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.review_sessions import ReviewSessionsMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.frame_masks import FrameMasksMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.review_fixations import ReviewFixationsMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.review_drafts import ReviewDraftsMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.review_batches import ReviewBatchesMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.mapping_csv_v3 import MappingCsvV3Mixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.mapping_canonical import MappingCanonicalMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.mapping_summaries import MappingSummariesMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.mapping_frame_data import MappingFrameDataMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.overlay_export import OverlayExportMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.correction_requests import CorrectionRequestsMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.review_publish import ReviewPublishMixin
from hmet_analyzer.infrastructure.v01.review_adapter_parts.dto_views import DtoViewMixin


class V01ReviewAdapter(
    GazeAccessMixin,
    NativeEventsMixin,
    MappingRunsMixin,
    MappingVersionsMixin,
    ReviewSessionsMixin,
    FrameMasksMixin,
    ReviewFixationsMixin,
    ReviewDraftsMixin,
    ReviewBatchesMixin,
    MappingCsvV3Mixin,
    MappingCanonicalMixin,
    MappingSummariesMixin,
    MappingFrameDataMixin,
    OverlayExportMixin,
    CorrectionRequestsMixin,
    ReviewPublishMixin,
    DtoViewMixin,
    ReviewPort,
):
    """Adapts HeadGazeEngine data and event stores to ReviewPort."""

    MAX_GAZE_WINDOW_SAMPLES = 20_000

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine
        # Shared cache: revision snapshots are expensive to normalize and must
        # not be rebuilt for every video frame.
        self._native_events_cache_guard = threading.Lock()
        self._native_events_cache: dict[tuple[object, ...], tuple[EventItemView, ...]] = {}
        self._native_events_locks: dict[tuple[str, str], threading.Lock] = {}
        # Page bootstrap and the Event player can request the same first gaze
        # batch concurrently.  Cache the bounded, immutable DTO conversion by
        # source-file stat metadata and coalesce identical reads so a context
        # refresh performs one parquet scan instead of two.
        self._gaze_batch_cache_guard = threading.Lock()
        self._gaze_batch_cache: dict[
            tuple[object, ...], tuple[GazeSampleView, ...]
        ] = {}
        self._gaze_batch_locks: dict[tuple[str, str, int, int], threading.Lock] = {}
        # The adapter owns a separate revision service instance built by the
        # engine factory; fake engines without the factory get no service.
        create_revision_service = getattr(engine, "create_review_revision_service", None)
        self._review_revisions = (
            create_revision_service() if callable(create_revision_service) else None
        )

    @staticmethod
    def _review_draft_view(draft) -> ReviewDraftView:
        reference = getattr(draft, "reference", None)
        return ReviewDraftView(
            draft_id=draft.draft_id,
            operation=draft.operation.value,
            status=draft.status.value,
            project_id=draft.project_id,
            recording_id=draft.recording_id,
            mapping_run_id=draft.mapping_run_id,
            branch_id=draft.branch_id,
            parent_version_id=draft.parent_version_id,
            object_id=draft.object_id,
            fixation_id=getattr(draft, "fixation_id", None),
            source_aoi_id=draft.source_aoi_id,
            target_aoi_id=draft.target_aoi_id,
            fixation_ids=tuple(draft.fixation_ids),
            ranges=tuple(draft.selection.ranges),
            reason=draft.reason,
            operator=draft.operator,
            idempotency_key=draft.idempotency_key,
            error_message=draft.error_message,
            committed_version_id=draft.committed_version_id,
            reference=(
                V01ReviewAdapter._review_reference_view(reference)
                if reference is not None
                else None
            ),
            automatic_aoi_id=getattr(draft, "automatic_aoi_id", None),
            automatic_status=getattr(draft, "automatic_status", None),
        )

