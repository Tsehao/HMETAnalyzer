"""Review workspace DTOs for gaze samples and detected events."""

from __future__ import annotations

from dataclasses import dataclass

@dataclass(frozen=True)
class GazeSampleView:
    """Read-only view model for a single gaze sample."""

    sample_id: int | None
    timestamp_ms: float
    x_px: float
    y_px: float
    valid: bool
    confidence: float | None = None
    coordinate_space: str = "scene_camera_raw_pixel"
    action_frame_index: int | None = None
    event_id: str | None = None
    transfer_fixation_id: str | None = None
    is_synthetic: bool = False
    display_only: bool = False
    source_sample_ids: tuple[int, ...] = ()
    display_method: str | None = None
    exclude_from_statistics: bool = False
    # Coordinates, raw source validity, mapping quality, and evidence are
    # separate facts.  A finite candidate can be shown for manual review even
    # when mapping_valid/evidence_backed are false.
    candidate_available: bool = False
    mapping_valid: bool | None = None
    mapping_confidence: float | None = None
    confidence_level: str = "UNAVAILABLE"
    mapping_reason: str | None = None
    manual_review_required: bool = False
    evidence_backed: bool = False


@dataclass(frozen=True)
class EventItemView:
    """Read-only view model for a detected gaze event (fixation/saccade/blink)."""

    event_id: str
    event_type: str
    start_time_ms: float
    end_time_ms: float
    duration_ms: float
    start_frame: int | None = None
    end_frame: int | None = None
    source_onset_us: int | None = None
    source_offset_us: int | None = None
    source_duration_ms: float | None = None
    # Synced-source lane bounds use the selected external-video clock. Keep
    # zero-width projected events as points even when the original source
    # event had a positive duration, which is retained above for provenance.
    projected_interval: bool = False


@dataclass(frozen=True)
class MappingVersionView:
    version_id: str
    mapping_run_id: str
    parent_version_id: str | None
    branch_name: str
    version_number: int
    status: str
    created_at_utc: str
    created_by: str | None = None
    source: str = "legacy_mapping"
    approved_for_statistics: bool = False
    artifact_ref: str | None = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: str | None = None
    transfer_run_id: str | None = None
    alignment_id: str | None = None
    event_projection_id: str | None = None
    # V0 may be backfilled into the Review graph long after the AOI mapping
    # run finished. Preserve the run manifest timestamp separately so the UI
    # never presents the lazy graph-node creation time as the run time.
    mapping_run_created_at_utc: str | None = None
    mapping_run_node_id: str | None = None


@dataclass(frozen=True)
class MappingBranchView:
    branch_id: str
    mapping_run_id: str
    name: str
    base_version_id: str
    head_version_id: str
    created_at_utc: str
    created_by: str | None = None
    archived: bool = False


@dataclass(frozen=True)
class ReviewSessionView:
    review_session_id: str
    mapping_run_id: str
    version_id: str
    reviewer: str | None
    status: str
    started_at_utc: str
    completed_at_utc: str | None = None


@dataclass(frozen=True)
class ReviewIssueView:
    issue_id: str
    review_session_id: str
    aoi_id: str | None
    start_frame: int
    end_frame: int
    anchor_frame: int | None
    issue_type: str
    severity: str
    source: str
    confidence_min: float | None
    status: str
    note: str | None = None
    correction_request_id: str | None = None


@dataclass(frozen=True)
class ConfidenceIntervalView:
    start_frame: int
    end_frame: int
    aoi_id: str
    level: str
    min_confidence: float | None


@dataclass(frozen=True)
class MappingMaskView:
    """One immutable mapping mask to render for the current video frame."""

    aoi_id: str
    mask_rle: str
    mask_width: int
    mask_height: int
    label: str | None = None
    color_hex: str = "#3B82F6"
    # Canonical fixation artifacts carry state and confidence beside the RLE
    # instead of asking a renderer to infer them from a missing PNG.
    overlay_state: str = "AVAILABLE"
    propagation_confidence: float | None = None
    reason: str | None = None
    mask_source: str | None = None


@dataclass(frozen=True)
class MappingFrameStateView:
    """Frame-scoped propagation state, including frames without a mask.

    A state row is intentionally separate from :class:`MappingMaskView`:
    ``UNAVAILABLE`` is a real persisted result and must survive the trip to
    Review even though there is no RLE to render.
    """

    aoi_id: str
    overlay_state: str = "UNAVAILABLE"
    propagation_confidence: float | None = None
    reason: str | None = None
    mask_available: bool = False
    mask_source: str | None = None


@dataclass(frozen=True)
class MappingAnnotationView:
    """Semantic/AOI annotation anchored to the active fixation."""

    fixation_index: int
    frame_start: int
    frame_end: int
    # None when the mapping run stores no fixation position (Review then
    # anchors the result card at the live gaze point).
    x_px: float | None
    y_px: float | None
    semantic_label: str | None = None
    observed_label: str | None = None
    semantic_status: str | None = None
    semantic_confidence: float | None = None
    aoi_id: str | None = None
    aoi_name: str | None = None
    aoi_status: str | None = None
    fixation_id: str | None = None
    match_confidence: float | None = None
    match_reason: str | None = None


@dataclass(frozen=True)
class MappingAssignmentView:
    """Object-to-AOI assignment for one fixation frame."""

    object_id: str
    frame_index: int
    aoi_id: str | None = None
    assignment_status: str = "AUTO"
    fixation_id: str | None = None
    event_run_id: str | None = None
    candidate_aoi_ids: tuple[str, ...] = ()
    semantic_label: str | None = None
    source: str = "legacy_mapping"


@dataclass(frozen=True)
class ReviewHintView:
    """Distance of a fixation from its match cutoff (kind ``NONE``: nothing to check)."""

    kind: str = "NONE"
    gap: float | None = None
    score: float | None = None
    aoi_id: str | None = None


@dataclass(frozen=True)
class ReviewFixationView:
    """Complete fixation membership for the Review frame selector."""

    fixation_id: str
    event_run_id: str
    start_frame: int
    end_frame: int
    onset_us: int | None = None
    offset_us: int | None = None
    x_px: float | None = None
    y_px: float | None = None
    object_ids: tuple[str, ...] = ()
    assignments: tuple[MappingAssignmentView, ...] = ()
    automatic_aoi_id: str | None = None
    automatic_status: str | None = None
    automatic_confidence: float | None = None
    # V3's confidence category (HIGH/MEDIUM/LOW) kept separately from the
    # numeric match score.  ``None`` means "no confidence data": it is never
    # derived from the score, because the category also encodes support
    # frames, margin and geometric evidence.
    automatic_confidence_class: str | None = None
    automatic_reason: str | None = None
    # None: the run has no saved cutoffs or evidence to judge the distance.
    review_hint: ReviewHintView | None = None
    effective_decision: str = "AUTO"
    effective_aoi_id: str | None = None
    effective_reason: str | None = None
    decision_source: str = "AUTO_V3"
    decision_version_id: str | None = None


@dataclass(frozen=True)
class AoiMappingSummaryView:
    """Aggregated mapping result used by the Review AOI operation panel."""

    aoi_id: str
    aoi_name: str
    matched_count: int = 0
    ambiguous_count: int = 0
    unmatched_count: int = 0
    semantic_ok_count: int = 0
    frame_start: int | None = None
    frame_end: int | None = None


@dataclass(frozen=True)
class MappingRunStatisticsView:
    """Run-wide fixation result counts, separate from any selected AOI."""

    fixation_count: int = 0
    matched_count: int = 0
    ambiguous_count: int = 0
    unmatched_count: int = 0


@dataclass(frozen=True)
class MappingFrameDataView:
    """All persisted mapping data needed to paint one Review video frame."""

    project_id: str
    recording_id: str
    mapping_run_id: str
    frame_index: int
    masks: tuple[MappingMaskView, ...] = ()
    annotations: tuple[MappingAnnotationView, ...] = ()
    aoi_summaries: tuple[AoiMappingSummaryView, ...] = ()
    # Keep this new field after the historical positional fields so old
    # presentation fixtures remain source-compatible.
    frame_states: tuple[MappingFrameStateView, ...] = ()
    # Versioned Review loads use the same mapping_run_id as their parent
    # lineage.  Carry the immutable version identity as well so a late frame
    # response from the previous version can never repaint the new one.
    version_id: str | None = None
    # Mapping overlays are source-scoped just like the immutable Review
    # version.  Keep the pin on the frame payload so a late response for a
    # different scene/external video cannot repaint the currently selected
    # pixel space.  Defaults preserve compatibility with original-scene
    # fixtures and legacy Review callers.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: str | None = None
    transfer_run_id: str | None = None
    alignment_id: str | None = None
    event_projection_id: str | None = None
    source_manifest_sha256: str | None = None
    # V3 status counts describe the whole run. Keep them separate from the
    # AOI-local summary rows so selecting an AOI cannot imply global counts.
    # Older and legacy mapping sources may omit this field.
    run_statistics: MappingRunStatisticsView | None = None


@dataclass(frozen=True)
class MappingOverlayExportView:
    """Metadata returned by an optional, derived overlay-video export."""

    output_path: str
    source_video_sha256: str
    mapping_run_id: str
    frame_count: int
    masked_frame_count: int
    mask_enabled: bool


@dataclass(frozen=True)
class ReviewFixationContextView:
    """Frozen Page7 context for an action performed on a paused frame.

    The page receives this DTO from the review port instead of deriving a
    fixation from the currently visible gaze window.  ``object_ids`` is kept
    separate from ``selected_object_id`` so the UI can refuse an ambiguous
    edit rather than silently changing more than one mapped object.
    """

    project_id: str
    recording_id: str
    mapping_run_id: str
    version_id: str
    event_run_id: str
    base_fixation_run_id: str
    source_snapshot_hash: str
    video_sha256: str
    frame_index: int
    fixation_id: str | None = None
    fixation_start_frame: int | None = None
    fixation_end_frame: int | None = None
    object_ids: tuple[str, ...] = ()
    selected_object_id: str | None = None
    selected_aoi_id: str | None = None
    candidate_aoi_ids: tuple[str, ...] = ()
    paused: bool = True
    generation: int = 0
    automatic_aoi_id: str | None = None
    automatic_status: str | None = None
    automatic_confidence: float | None = None
    automatic_reason: str | None = None
    effective_decision: str = "AUTO"
    effective_aoi_id: str | None = None
    effective_reason: str | None = None
    decision_source: str = "AUTO_V3"
    decision_version_id: str | None = None


@dataclass(frozen=True)
class ReviewDraftView:
    """Application view of one persisted, non-destructive Review draft."""

    draft_id: str
    operation: str
    status: str
    project_id: str
    recording_id: str
    mapping_run_id: str
    branch_id: str
    parent_version_id: str
    object_id: str
    source_aoi_id: str | None
    target_aoi_id: str | None
    fixation_ids: tuple[str, ...]
    ranges: tuple[tuple[int, int], ...]
    reason: str = ""
    operator: str | None = None
    idempotency_key: str = ""
    error_message: str | None = None
    committed_version_id: str | None = None
    reference: ReviewReferenceView | None = None
    automatic_aoi_id: str | None = None
    automatic_status: str | None = None
    # Appended for positional compatibility with the legacy UNASSIGN/REBUILD
    # draft view; fixation decisions still address this stable identity.
    fixation_id: str | None = None


@dataclass(frozen=True)
class ReviewBatchView:
    """Application view of a frozen set of Review drafts."""

    batch_id: str
    project_id: str
    draft_ids: tuple[str, ...]
    recording_parent_versions: tuple[tuple[str, str], ...]
    publish_for_statistics: bool
    status: str
    job_id: str | None = None
    idempotency_key: str = ""
    item_statuses: tuple[tuple[str, str], ...] = ()
    committed_version_ids: tuple[tuple[str, str], ...] = ()
    errors: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ReviewVersionHistoryView:
    """Immutable version lineage exposed by the Page7 history selector."""

    project_id: str
    recording_id: str
    mapping_run_id: str
    versions: tuple[MappingVersionView, ...] = ()
    branches: tuple[MappingBranchView, ...] = ()
    current_version_id: str | None = None
    published_version_id: str | None = None


@dataclass(frozen=True)
class ReviewBatchResultView:
    """Result returned after a recording-scoped Review batch commit."""

    batch: ReviewBatchView
    versions: tuple[MappingVersionView, ...] = ()


@dataclass(frozen=True)
class FixationReviewCommitRequest:
    """One frozen single-fixation revision handed to the commit facade.

    The page freezes this identity at confirm time; bootstrap resolves the
    source/run/version fields from the active Review context, never from the
    widget's own mutable selection.
    """

    project_id: str
    recording_id: str
    analysis_source_id: str
    mapping_run_id: str
    fixation_id: str
    parent_version_id: str
    operation: str
    target_aoi_id: str | None = None
    event_source_kind: str = ""
    event_source_id: str = ""
    event_run_id: str | None = None
    event_projection_id: str | None = None
    expected_branch_head_id: str | None = None
    idempotency_key: str = ""
    operator: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class FixationReviewCommitResult:
    """Outcome of one single-fixation revision commit (never a publish).

    L1 is draft-only: a staged confirmation carries an empty ``version_id``
    (the version graph is untouched) and ``commit_status="STAGED"``; the
    recording-level publish later produces the single shared version.
    ``version_id`` is only non-empty for legacy results that already produced
    a child version.
    """

    request_id: str
    fixation_id: str
    version_id: str = ""
    parent_version_id: str = ""
    effective_aoi_id: str | None = None
    effective_decision: str = "AUTO"
    decision_source: str = "AUTO_V3"
    review_session_id: str | None = None
    # COMMITTED | STAGED | DUPLICATE | CONFLICT | FAILED
    commit_status: str = "STAGED"
    message: str = ""


@dataclass(frozen=True)
class PublishedMappingView:
    """Application view of the recording-level published mapping record.

    Consumers (Epoch, default mapping load, exports) resolve their mapping run
    and version through this record instead of guessing the latest run.
    """

    mapping_run_id: str
    version_id: str
    parent_version_id: str | None = None
    review_session_id: str | None = None
    published_at_utc: str | None = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    total_fixation_count: int = 0
    confirmed_fixation_count: int = 0
    effective_fixation_count: int = 0


@dataclass(frozen=True)
class ReviewSessionSummaryView:
    """Recording-scoped Review progress used by the operation settlement area."""

    mapping_run_id: str
    analysis_source_id: str = "original_scene"
    head_version_id: str | None = None
    published_version_id: str | None = None
    review_session_id: str | None = None
    published_at_utc: str | None = None
    total_fixations: int = 0
    confirmed_fixations: int = 0
    unreviewed_fixations: int = 0
    pending_draft_count: int = 0
    can_publish: bool = False
    blocking_reason: str | None = None
    staged_fixation_count: int = 0


@dataclass(frozen=True)
class PublishReviewSessionRequest:
    """Request that turns the unpublished Review head into the mapping record."""

    project_id: str
    recording_id: str
    analysis_source_id: str
    mapping_run_id: str
    head_version_id: str | None = None
    review_session_id: str | None = None
    accept_auto_for_unreviewed: bool = False
    operator: str | None = None
    idempotency_key: str = ""


@dataclass(frozen=True)
class PublishReviewSessionResult:
    """Outcome of the recording-level publish step."""

    request_id: str
    published_version_id: str
    parent_version_id: str | None = None
    review_session_id: str | None = None
    pointer_path: str = ""
    published_at_utc: str | None = None
    total_fixation_count: int = 0
    confirmed_fixation_count: int = 0
    # PUBLISHED | DUPLICATE | CONFLICT | BLOCKED | FAILED
    status: str = "PUBLISHED"
    message: str = ""


@dataclass(frozen=True)
class ReviewBatchProgressView:
    """Progress emitted while one recording item is being rebuilt."""

    batch_id: str
    recording_id: str
    draft_id: str
    current_frame: int
    range_start: int
    range_end: int
    overall_fraction: float
    status: str = "running"
    message: str = ""


@dataclass(frozen=True)
class ReviewSummaryView:
    """Aggregated review state shown in the Quality Summary column."""

    total_issues: int
    reviewed: int
    need_revision: int
    follow_up: int
    remaining: int
    current_branch: str
    current_version_label: str
    review_status: str
    blocking_open: int = 0
    pending_corrections: int = 0


@dataclass(frozen=True)
class EditedSeedMaskView:
    seed_id: str
    frame_index: int
    aoi_id: str
    mask_rle: str
    mask_width: int
    mask_height: int
    source_method: str
    accepted: bool = False


@dataclass(frozen=True)
class ReviewReferenceView:
    """Accepted, Review-scoped SAM2 reference with immutable provenance."""

    reference_id: str
    target_aoi_id: str
    source_project_id: str
    source_recording_id: str
    source_frame_index: int
    source_video_sha256: str
    frame_width: int
    frame_height: int
    mask_rle: str
    mask_sha256: str
    source_method: str = "SAM2"
    model_name: str = "SAM2"
    model_version: str = ""
    checkpoint: str = ""
    prompt_points: tuple[tuple[float, float], ...] = ()
    point_labels: tuple[int, ...] = ()
    scope_recording_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReviewContextView:
    project_id: str
    recording_id: str
    mapping_run_id: str
    selected_version: MappingVersionView
    versions: tuple[MappingVersionView, ...]
    branches: tuple[MappingBranchView, ...]
    session: ReviewSessionView
    issues: tuple[ReviewIssueView, ...]
    confidence_intervals: tuple[ConfidenceIntervalView, ...]
    correction_requests: tuple[CorrectionRequestView, ...] = ()
    selected_branch: MappingBranchView | None = None
    summary: ReviewSummaryView | None = None


@dataclass(frozen=True)
class OverlayConfigView:
    show_gaze: bool = True
    show_mapping_mask: bool = True
    show_aoi_labels: bool = True
    show_events: bool = True
    selected_aoi_only: bool = False
    mask_opacity: float = 0.45


@dataclass(frozen=True)
class CorrectionRequestView:
    correction_id: str
    mapping_run_id: str
    branch_id: str
    base_version_id: str
    issue_id: str | None
    aoi_id: str
    start_frame: int
    anchor_frame: int
    end_frame: int
    method: str
    seed_mask_reference: str
    status: str
    error_message: str | None = None
    new_version_id: str | None = None


@dataclass(frozen=True)
class RecomputeProgressView:
    job_id: str
    current_correction: int
    total_corrections: int
    aoi_id: str
    current_frame: int
    range_start: int
    range_end: int
    overall_fraction: float
    status: str
    message: str


@dataclass(frozen=True)
class RecomputeResultView:
    job_id: str
    branch_id: str
    base_version_id: str
    correction_ids: tuple[str, ...]
    child_version_id: str
