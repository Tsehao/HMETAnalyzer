"""Controller for AOI Library management, SAM initialization, tracking execution, and review."""

from __future__ import annotations

import threading
import uuid
from typing import Callable, Mapping, Optional, Sequence
import numpy as np
from PySide6.QtCore import QObject, Signal


from hmet_analyzer.application.dto.aoi import (
    AoiCandidateView,
    AoiCompositePreflightView,
    AoiCompositeRunView,
    AoiDirtyState,
    AoiEditTarget,
    AoiEditorState,
    AoiMappingReadinessView,
    AoiNavigationDecision,
    AoiSemanticSaveRequest,
    AoiWeightedMappingV3PreflightView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.aoi_port import AOIPort
from hmet_analyzer.application.ports.analysis_source_port import AnalysisSourcePort
from hmet_analyzer.application.dto.common import ProgressView
from hmet_analyzer.application.dto.recording_batch import (
    RecordingBatchItemResultView,
    RecordingBatchItemStatus,
    RecordingBatchItemView,
    RecordingBatchJobKind,
    RecordingBatchPlan,
    RecordingBatchSummary,
)
from hmet_analyzer.app.controllers.recording_batch_controller import (
    RecordingBatchController,
)
from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner
from hmet_analyzer.app.theme.palette import AOI_DEFAULT
from hmet_analyzer.app.controllers.aoi_batch_progress import (
    _weighted_fixation_progress,
)
from PySide6.QtCore import QCoreApplication


class _ThreadCancellation:
    """Application-side token for the UI-owned SAM task."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def request_cancel(self) -> None:
        self._event.set()

    def is_cancel_requested(self) -> bool:
        return self._event.is_set()


class AoiController(QObject):
    """Manages AOI Library CRUD, video anchor setting, Cutie tracking, and review revisions."""

    aois_loaded = Signal(object)              # list[AoiDefinitionView]
    anchors_loaded = Signal(object)           # list[AoiAnchorView]
    tracking_completed = Signal(object)       # TrackingRunView
    review_loaded = Signal(object)            # AoiReviewView
    revisions_loaded = Signal(object)         # list[AoiMaskRevisionView]
    mask_segmented = Signal(str)              # mask_rle
    error_occurred = Signal(object)           # UserError
    state_changed = Signal(object)            # AoiEditorState
    candidate_changed = Signal(object)        # AoiCandidateView | None
    sam_prompt_activation_requested = Signal()
    dirty_changed = Signal(bool)
    save_started = Signal()
    save_finished = Signal(object)
    anchor_saved = Signal(str)
    resolution_changed = Signal(object)
    variant_changed = Signal(object)
    override_deleted = Signal(str)
    sam_progress_changed = Signal(int, str)  # percent, human-readable stage
    # Background SAM2 warm-up tri-state: "initializing" | "ready" | "failed".
    # Deliberately separate from ``sam_progress_changed`` so a preload can
    # never drive the segmentation progress dialog or the footer activity bar.
    sam_preload_state_changed = Signal(str, str)  # state, human-readable stage
    fixation_attribution_started = Signal(str)
    fixation_attribution_progress_changed = Signal(int, str)
    fixation_attribution_completed = Signal(object)
    fixation_attribution_failed = Signal(str, object)
    fixation_attribution_cancelled = Signal(str)
    fixation_attribution_preflight_started = Signal()
    fixation_attribution_preflight_completed = Signal(object)
    fixation_attribution_preflight_failed = Signal(object)
    fixation_attribution_batch_started = Signal(object)  # RecordingBatchPlan
    fixation_attribution_batch_item_completed = Signal(int, int, object)  # (index, total, RecordingBatchItemResultView)
    fixation_attribution_batch_finished = Signal(object)  # RecordingBatchSummary

    def __init__(
        self,
        port: AOIPort,
        task_runner: TaskRunner,
        parent: Optional[QObject] = None,
        *,
        cancellation_factory: Callable[[], CancellationPort] | None = None,
        source_port: AnalysisSourcePort | None = None,
        batch_controller: RecordingBatchController | None = None,
    ) -> None:
        super().__init__(parent)
        self._port = port
        self._task_runner = task_runner
        self._source_port = source_port
        self._cancellation_factory = cancellation_factory or _ThreadCancellation
        self._batch_controller = batch_controller
        self._active_project_id: Optional[str] = None
        self._active_recording_id: Optional[str] = None
        # The selected post-Sync source is an application context value, not a
        # widget detail.  Every source-sensitive AOI read/write below derives
        # its pin from this value unless the caller supplies an explicit
        # recording/source map (for a batch operation).
        self._active_analysis_source_id = "original_scene"
        self._active_aoi_id: Optional[str] = None
        self._active_variant_id: Optional[str] = None
        self._editor_state = AoiEditorState.IDLE
        self._edit_target = AoiEditTarget.NONE
        self._dirty_state = AoiDirtyState.CLEAN
        self._frame_idx: Optional[int] = None
        self._frame_generation: Optional[int] = None
        self._frame_time_us: int = 0
        self._cached_frame_rgb: Optional[np.ndarray] = None
        self._decoded_frame: Optional[object] = None
        self._prompt_points: list[tuple[float, float]] = []
        self._prompt_labels: list[int] = []
        self._candidate: Optional[AoiCandidateView] = None
        self._active_segmentation_handle: TaskHandle | None = None
        self._active_segmentation_task_id: str | None = None
        self._segmentation_pending = False
        # Background SAM2 preload owns its own handle so segmentation
        # cancellation can never cancel the warm-up and vice versa.
        self._active_preload_handle: TaskHandle | None = None
        self._active_preload_task_id: str | None = None
        self._preload_state: Optional[str] = None  # None | "ready" | "failed"
        self._active_fixation_handle: TaskHandle | None = None
        self._active_fixation_task_id: str | None = None
        self._mapping_v3_preflight_generation = 0
        self._mapping_v3_preflight_cache: tuple[
            str, str, tuple[str, ...], AoiWeightedMappingV3PreflightView
        ] | None = None
        self._composite_preflight_generation = 0
        self._composite_preflight_cache: tuple[
            str, str, str, tuple[str, ...], AoiCompositePreflightView
        ] | None = None
        self._closing = False

    def update_port(self, port: AOIPort) -> None:
        self._port = port
        # A swapped port may wrap a different SAM runtime; forget the
        # remembered preload result so the next page entry warms it again.
        self._preload_state = None

    def clear_context(self) -> None:
        """Detach project-owned AOI work after its project is removed."""
        self.cancel_fixation_attribution(notify=False)
        self._active_fixation_handle = None
        self._active_fixation_task_id = None
        self._mapping_v3_preflight_generation += 1
        self._mapping_v3_preflight_cache = None
        self._composite_preflight_generation += 1
        self._composite_preflight_cache = None
        self._segmentation_pending = False
        self._invalidate_active_segmentation()
        self._active_project_id = None
        self._active_recording_id = None
        self._active_analysis_source_id = "original_scene"
        self._active_aoi_id = None
        self._active_variant_id = None
        self._edit_target = AoiEditTarget.NONE
        self._frame_idx = None
        self._frame_generation = None
        self._frame_time_us = 0
        self._frame_rgb = None
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._candidate = None
        self._set_dirty(False)
        self.candidate_changed.emit(None)
        self._set_editor_state(AoiEditorState.IDLE)

    def shutdown(self) -> None:
        """Request cancellation of an in-flight SAM task before app exit."""
        self._closing = True
        # Do not publish another UI update while the widget tree is being
        # torn down.  The task runner still owns the worker and will wait for
        # its terminal signal during application shutdown.
        self._cancel_active_segmentation(notify=False)
        self._cancel_active_preload()
        self.cancel_fixation_attribution(notify=False)

    def _cancel_active_preload(self) -> None:
        """Request cancellation of the background SAM2 warm-up, if any."""
        handle = self._active_preload_handle
        if handle is None:
            return
        handle.cancel()

    def preload_sam_model(self) -> None:
        """Warm the SAM2 runtime in the background (AOI page entry).

        Deduplicated: a completed load or an in-flight warm-up makes this a
        no-op.  The tri-state progress is published through the dedicated
        ``sam_preload_state_changed`` channel only; the segmentation progress
        channel and its dialog are never touched.  Failure is additionally
        reported via ``error_occurred`` without touching the SAM editing
        state machine.  The preload handle is independent from the
        segmentation handle — neither cancels the other.
        """
        if self._closing:
            return
        if self._preload_state == "ready" or self._active_preload_handle is not None:
            return
        task_id = f"aoi_sam_preload_{uuid.uuid4().hex[:6]}"
        cancellation = self._cancellation_factory()
        self._active_preload_task_id = task_id
        # The dedicated preload channel has no contention with an active
        # segmentation; the real initialization state is always published.
        self.sam_preload_state_changed.emit("initializing", self.tr("Initializing the SAM2 model…"))

        def task():
            return self._port.preload_sam_model(cancellation)

        def on_done(_task_id, result):
            if _task_id != self._active_preload_task_id:
                return
            self._active_preload_handle = None
            self._active_preload_task_id = None
            state = str((result or {}).get("state", ""))
            self._preload_state = state if state in {"ready", "failed"} else "failed"
            if self._closing:
                return
            if self._preload_state == "ready":
                self.sam_preload_state_changed.emit("ready", self.tr("SAM2 ready"))
            else:
                self.sam_preload_state_changed.emit(
                    "failed", self.tr("SAM2 initialization failed: the model load returned an abnormal state")
                )

        def on_err(_task_id, err):
            if _task_id != self._active_preload_task_id:
                return
            self._active_preload_handle = None
            self._active_preload_task_id = None
            self._preload_state = "failed"
            if self._closing:
                return
            reason = str(getattr(err, "message", err) or self.tr("SAM2 model unavailable"))
            self.sam_preload_state_changed.emit("failed", self.tr("SAM2 initialization failed: {reason}").format(reason=reason))
            self.error_occurred.emit(err)

        def on_cancelled(_task_id):
            if _task_id != self._active_preload_task_id:
                return
            self._active_preload_handle = None
            self._active_preload_task_id = None
            self._preload_state = None

        self._active_preload_handle = self._task_runner.submit(
            task,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=on_done,
            on_failed=on_err,
            on_cancelled=on_cancelled,
        )

    def cancel_segmentation(self) -> None:
        """Cancel only the active SAM segmentation request."""
        self._segmentation_pending = False
        self._cancel_active_segmentation(notify=True)

    def _cancel_active_segmentation(self, *, notify: bool) -> None:
        """Request cancellation while keeping the UI feedback optional."""
        handle = self._active_segmentation_handle
        if handle is None:
            return
        handle.cancel()
        if notify and not self._closing:
            self.sam_progress_changed.emit(
                0, self.tr("Cancellation requested; waiting for SAM2 to stop…")
            )

    def _invalidate_active_segmentation(self) -> None:
        """Cancel and detach a stale segmentation callback from the current edit."""
        handle = self._active_segmentation_handle
        if handle is not None:
            handle.cancel()
        # A late terminal callback must not apply a result to a cleared or
        # replaced edit.  TaskRunner still owns the worker until it exits.
        self._active_segmentation_handle = None
        self._active_segmentation_task_id = None

    @property
    def port(self) -> AOIPort:
        return self._port

    @property
    def editor_state(self) -> AoiEditorState:
        return self._editor_state

    @property
    def edit_target(self) -> AoiEditTarget:
        return self._edit_target

    @property
    def is_dirty(self) -> bool:
        return self._dirty_state is AoiDirtyState.DIRTY

    @property
    def has_unsaved_aoi_edit(self) -> bool:
        return self.is_dirty

    @property
    def prompt_points(self) -> tuple[tuple[float, float], ...]:
        return tuple(self._prompt_points)

    @property
    def candidate(self) -> Optional[AoiCandidateView]:
        return self._candidate

    @property
    def analysis_source_id(self) -> str:
        """Return the source pinned to the active AOI recording context."""
        return self._active_analysis_source_id

    @property
    def active_recording_id(self) -> str | None:
        """Return the recording currently owned by the AOI controller."""
        return self._active_recording_id

    @property
    def active_project_id(self) -> str | None:
        """Return the project currently owned by the AOI controller."""
        return self._active_project_id

    def request_navigation(self, _destination: str) -> AoiNavigationDecision:
        """Return whether page navigation may proceed without discarding a candidate."""
        return (
            AoiNavigationDecision.REQUIRE_CONFIRMATION
            if self.is_dirty
            else AoiNavigationDecision.PROCEED
        )

    def discard_aoi_edit(self) -> None:
        self._segmentation_pending = False
        self._invalidate_active_segmentation()
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._candidate = None
        self._active_aoi_id = None
        self._active_variant_id = None
        self._edit_target = AoiEditTarget.NONE
        self._set_dirty(False)
        self.candidate_changed.emit(None)
        self._set_editor_state(
            AoiEditorState.PAUSED if self._frame_rgb is not None else AoiEditorState.IDLE
        )

    def set_context(
        self,
        project_id: str,
        recording_id: Optional[str] = None,
        analysis_source_id: str | None = None,
    ) -> None:
        context_changed = (
            project_id != self._active_project_id
            or recording_id != self._active_recording_id
        )
        requested_source = (
            str(analysis_source_id).strip()
            if analysis_source_id is not None
            else None
        )
        if requested_source == "":
            requested_source = "original_scene"
        source_changed = (
            requested_source is not None
            and requested_source != self._active_analysis_source_id
        )
        if context_changed:
            self.cancel_fixation_attribution(notify=False)
            self._mapping_v3_preflight_generation += 1
            self._mapping_v3_preflight_cache = None
            self._composite_preflight_generation += 1
            self._composite_preflight_cache = None
        elif source_changed:
            self._composite_preflight_generation += 1
            self._composite_preflight_cache = None
        if self.is_dirty and (context_changed or source_changed):
            self.error_occurred.emit(UserError(
                code="UNSAVED_AOI_EDIT",
                title=self.tr("AOI edit is not saved"),
                message=self.tr("Save or discard the current AOI edit before changing project, recording, or data source."),
                retryable=False,
            ))
            return
        self._active_project_id = project_id
        self._active_recording_id = recording_id
        if requested_source is not None:
            self._active_analysis_source_id = requested_source
        elif context_changed:
            # A new recording must never inherit the previous recording's
            # external source ID.  Bootstrap will subsequently set the
            # persisted selector value when it is available.
            self._active_analysis_source_id = "original_scene"
        self.load_library(project_id)
        if recording_id:
            self.load_recording_state(
                project_id,
                recording_id,
                analysis_source_id=self._active_analysis_source_id,
            )

    def set_review_context(
        self,
        project_id: str,
        recording_id: Optional[str] = None,
        analysis_source_id: str | None = None,
    ) -> None:
        """Update Review's AOI scope without reloading the Page6 workspace.

        Review switches are read-only context changes.  They must not start
        the AOI Define library/recording-state tasks or apply the Define-page
        dirty-edit guard; those tasks were the source of duplicate work and
        unexpected prompts when Review recordings were changed.
        """
        context_changed = (
            project_id != self._active_project_id
            or recording_id != self._active_recording_id
        )
        requested_source = (
            str(analysis_source_id).strip()
            if analysis_source_id is not None
            else None
        )
        if requested_source == "":
            requested_source = "original_scene"
        if context_changed:
            self.cancel_fixation_attribution(notify=False)
            self._active_aoi_id = None
            self._active_variant_id = None
        self._active_project_id = project_id
        self._active_recording_id = recording_id
        if requested_source is not None:
            self._active_analysis_source_id = requested_source
        elif context_changed:
            self._active_analysis_source_id = "original_scene"

    def set_analysis_source(
        self,
        analysis_source_id: str | None,
        *,
        reload_recording_state: bool = True,
    ) -> None:
        """Pin the active AOI context to one persisted analysis source.

        Source changes are coordinated by Bootstrap after the immutable
        selection write succeeds.  Reloading anchors here is intentional: a
        source switch must remove stale anchors from the previous pixel space
        before a frame callback arrives for the new video.
        """
        source_id = str(analysis_source_id or "original_scene").strip()
        if not source_id:
            source_id = "original_scene"
        changed = source_id != self._active_analysis_source_id
        self._active_analysis_source_id = source_id
        if (
            reload_recording_state
            and self._active_project_id
            and self._active_recording_id
            and (changed or source_id == "original_scene")
        ):
            self.load_recording_state(
                self._active_project_id,
                self._active_recording_id,
                analysis_source_id=source_id,
            )

    def _source_for_recording(
        self,
        recording_id: str | None,
        analysis_source_id: str | None = None,
    ) -> str:
        """Resolve a source pin without allowing another recording to inherit it."""
        if analysis_source_id is not None:
            return str(analysis_source_id or "original_scene").strip() or "original_scene"
        if recording_id and recording_id == self._active_recording_id:
            return self._active_analysis_source_id
        return "original_scene"

    @staticmethod
    def _variant_applies_to_recording(variant: object, recording_id: str) -> bool:
        """Return whether one active AOI Library variant covers a recording."""
        if not bool(getattr(variant, "active", True)):
            return False
        scope_mode = str(getattr(variant, "scope_mode", "ALL") or "ALL").upper()
        if scope_mode in ("ALL", "ALL_RECORDINGS"):
            return True
        recording_ids = {
            str(value).strip()
            for value in (getattr(variant, "recording_ids", ()) or ())
            if str(value).strip()
        }
        canonical = str(getattr(variant, "canonical_recording_id", "") or "").strip()
        if canonical:
            recording_ids.add(canonical)
        for ov in getattr(variant, "overrides", ()) or ():
            if getattr(ov, "active", True):
                ov_rec = str(getattr(ov, "recording_id", "") or "").strip()
                if ov_rec:
                    recording_ids.add(ov_rec)
        return recording_id in recording_ids

    def _aoi_applies_to_recording(self, aoi: object, recording_id: str) -> bool:
        """Return whether an AOI definition covers a given recording."""
        if not bool(getattr(aoi, "enabled", True)):
            return False
        variants = tuple(getattr(aoi, "variants", ()) or ())
        if not variants:
            refs = tuple(getattr(aoi, "references", ()) or ())
            if not refs:
                return True
            for ref in refs:
                meta = getattr(ref, "metadata", {}) or {}
                ref_rec = str(meta.get("recording_id", "")).strip() if isinstance(meta, dict) else ""
                if not ref_rec or ref_rec == recording_id:
                    return True
            return False
        for variant in variants:
            if self._variant_applies_to_recording(variant, recording_id):
                return True
        return False

    def applicable_aoi_ids_for_recording(
        self,
        project_id: str,
        recording_id: str,
    ) -> tuple[str, ...]:
        """Return all enabled AOI IDs in the project that apply to recording_id."""
        if not hasattr(self._port, "list_aois"):
            return ()
        try:
            all_aois = self._port.list_aois(project_id)
        except Exception:
            return ()
        applicable = []
        for aoi in all_aois or ():
            if not getattr(aoi, "enabled", True):
                continue
            aid = str(getattr(aoi, "aoi_id", "")).strip()
            if not aid:
                continue
            if self._aoi_applies_to_recording(aoi, recording_id):
                applicable.append(aid)
        return tuple(applicable)

    def _resolve_video_identity_key(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        definitions: Mapping[str, object] | None = None,
    ) -> str | None:
        source_id = str(source_id or "").strip()
        if not source_id or source_id == "original_scene":
            return "original_scene"

        if getattr(self, "_source_port", None) is not None:
            try:
                source = self._source_port.resolve_source(project_id, recording_id, source_id)
                if source and getattr(source, "video_identity_key", None):
                    return str(source.video_identity_key)
            except Exception as error:
                # A single-level miss is normal while the other level serves
                # the key; only a total resolution failure warns below.
                log_event(
                    "aoi.video_identity_key_resolve_level_failed",
                    "Source-port video identity resolution did not yield a key",
                    level="DEBUG",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=source_id,
                    resolve_level="source_port",
                )

        resolve_identity_key = getattr(self._port, "resolve_analysis_source_identity_key", None)
        if callable(resolve_identity_key):
            try:
                identity_key = resolve_identity_key(project_id, recording_id, source_id)
                if identity_key:
                    return str(identity_key)
            except Exception as error:
                log_event(
                    "aoi.video_identity_key_resolve_level_failed",
                    "Engine video identity resolution did not yield a key",
                    level="DEBUG",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=source_id,
                    resolve_level="analysis_source_service",
                )

        # Both runtime levels failed or returned no key. The definition-table
        # fallback can carry a stale identity key and mispair mappings, so
        # entering it must be attributable.
        log_event(
            "aoi.video_identity_key_fallback",
            "Video identity key unresolved from runtime ports; falling back to definition references",
            level="WARNING",
            project_id=project_id,
            recording_id=recording_id,
            source_id=source_id,
            fallback="definition_references",
        )
        if definitions:
            for item in definitions.values():
                for ref in tuple(getattr(item, "references", ()) or ()):
                    ref_source = str(getattr(ref, "analysis_source_id", "") or "").strip()
                    ref_key = getattr(ref, "video_identity_key", None)
                    if ref_source == source_id and ref_key:
                        return str(ref_key)
                for var in tuple(getattr(item, "variants", ()) or ()):
                    var_source = str(getattr(var, "analysis_source_id", "") or "").strip()
                    var_key = getattr(var, "video_identity_key", None)
                    if var_source == source_id and var_key:
                        return str(var_key)

        return None

    def _mapping_source_from_library(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
        *,
        raise_on_conflict: bool = True,
    ) -> str | None:
        """Resolve the one source namespace implied by the AOI definitions.

        AOI variants are source-specific namespaces.  This reads the
        definitions only; mapping runs use the recording's selected source
        (``_mapping_run_source_id``) and consult this helper only when no
        selection is known.  Library editing keeps the default
        ``raise_on_conflict=True``.  ``None`` means that the requested AOIs do
        not carry a source-pinned definition (for example a semantic-only
        legacy AOI).
        """
        requested = tuple(dict.fromkeys(str(value).strip() for value in aoi_ids if str(value).strip()))
        if not requested:
            return None
        definitions = {
            str(getattr(item, "aoi_id", "")).strip(): item
            for item in self._port.list_aois(project_id)
            if str(getattr(item, "aoi_id", "")).strip()
        }
        source_by_aoi: dict[str, set[str]] = {}
        for aoi_id in requested:
            definition = definitions.get(aoi_id)
            if definition is None:
                continue
            variants = tuple(getattr(definition, "variants", ()) or ())
            matches = [
                variant
                for variant in variants
                if self._variant_applies_to_recording(variant, recording_id)
            ]
            source_ids = {
                str(getattr(variant, "analysis_source_id", "original_scene") or "original_scene").strip()
                or "original_scene"
                for variant in matches
            }
            if not source_ids and not variants:
                # Older library DTOs may contain a canonical VIDEO_FRAME
                # reference but no explicit variant.  Keep that legacy data
                # source-pinned when its recording metadata identifies this
                # recording; the V01 adapter normally normalizes it earlier.
                for reference in tuple(getattr(definition, "references", ()) or ()):
                    metadata = getattr(reference, "metadata", {}) or {}
                    reference_recording = str(
                        metadata.get("recording_id", "")
                    ).strip() if isinstance(metadata, dict) else ""
                    if reference_recording and reference_recording != recording_id:
                        continue
                    source_ids.add(
                        str(
                            getattr(reference, "analysis_source_id", "original_scene")
                            or "original_scene"
                        ).strip()
                        or "original_scene"
                    )
            if source_ids:
                source_by_aoi[aoi_id] = source_ids

        unique_sources = {
            source_id
            for source_ids in source_by_aoi.values()
            for source_id in source_ids
        }
        if len(unique_sources) > 1:
            video_keys: set[str] = set()
            for sid in unique_sources:
                vkey = self._resolve_video_identity_key(
                    project_id, recording_id, sid, definitions
                )
                if vkey:
                    video_keys.add(vkey)
                else:
                    video_keys.add(f"__unknown_{sid}__")

            if len(video_keys) == 1 and not next(iter(video_keys)).startswith("__unknown_"):
                shared_key = next(iter(video_keys))
                active_vkey = self._resolve_video_identity_key(
                    project_id, recording_id, self._active_analysis_source_id, definitions
                )
                if (
                    self._active_analysis_source_id in unique_sources
                    or active_vkey == shared_key
                ):
                    return self._active_analysis_source_id
                return next(iter(unique_sources))

            if not raise_on_conflict:
                # Fallback only (no selection known): never fail a mapping run
                # on mixed definition sources; pick a deterministic namespace.
                if self._active_analysis_source_id in unique_sources:
                    return self._active_analysis_source_id
                if "original_scene" in unique_sources:
                    return "original_scene"
                return sorted(unique_sources)[0]

            details = "; ".join(
                f"{aoi_id}: {', '.join(sorted(source_ids))}"
                for aoi_id, source_ids in sorted(source_by_aoi.items())
            )
            raise UserError(
                code="AOI_MAPPING_SOURCE_CONFLICT",
                title=self.tr("AOI data sources inconsistent"),
                message=(
                    self.tr("The AOI library of this recording mixes several data sources, so different video coordinate systems cannot be combined in one mapping run. ({details}) Redefine these AOIs on the same data source first.").format(details=details)
                ),
                retryable=False,
            )
        return next(iter(unique_sources), None)

    def mapping_source_id(
        self,
        *,
        project_id: str | None = None,
        recording_id: str | None = None,
        aoi_ids: Sequence[str] | None = None,
    ) -> str:
        """Return the recording's selected analysis source for a mapping run."""
        resolved_project = str(project_id or self._active_project_id or "").strip()
        resolved_recording = str(recording_id or self._active_recording_id or "").strip()
        if not resolved_project or not resolved_recording:
            return "original_scene"
        return self._mapping_run_source_id(
            resolved_project,
            resolved_recording,
            tuple(aoi_ids or ()),
        )

    def _selected_mapping_source_id(self, project_id: str, recording_id: str) -> str | None:
        """Return the recording's SELECTED analysis source, or ``None`` if unknown.

        The active recording uses the application context value.  Any other
        recording (batch runs) is read from the analysis-source port's
        selection flag.
        """
        if not project_id or not recording_id:
            return None
        if project_id == self._active_project_id and recording_id == self._active_recording_id:
            return str(self._active_analysis_source_id or "original_scene").strip() or "original_scene"
        if self._source_port is None:
            return None
        try:
            views = tuple(self._source_port.list_sources(project_id, recording_id) or ())
        except Exception as error:
            log_event(
                "aoi.mapping_selected_source_unavailable",
                "Selected analysis source could not be read for mapping",
                level="WARNING",
                project_id=project_id,
                recording_id=recording_id,
                error=error,
            )
            return None
        for view in views:
            if bool(getattr(view, "selected", False)):
                return str(getattr(view, "source_id", "") or "").strip() or "original_scene"
        return None

    def _mapping_run_source_id(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
    ) -> str:
        """Source sent to a mapping run: the recording's selection (hybrid rule).

        Photo and semantic AOIs are resolved on this source by the backend;
        frame AOIs defined only on other sources are skipped there with an
        explicit reason.  The AOI definitions decide the source only when no
        selection is known.
        """
        selected = self._selected_mapping_source_id(project_id, recording_id)
        if selected:
            return selected
        return (
            self._mapping_source_from_library(
                project_id,
                recording_id,
                tuple(aoi_ids or ()),
                raise_on_conflict=False,
            )
            or "original_scene"
        )

    def _variant_creation_source(
        self,
        project_id: str,
        aoi_id: str,
        canonical_recording_id: str,
    ) -> str:
        """Resolve a new group's source from the AOI, never from the page."""
        source_id = self._mapping_source_from_library(
            project_id,
            canonical_recording_id,
            (aoi_id,),
        )
        if source_id:
            return source_id

        # The new group may intentionally add a recording that is not in the
        # existing explicit group.  In that case carry forward the AOI's one
        # known source namespace rather than creating an accidental native
        # variant.  Multiple namespaces remain an explicit conflict.
        definitions = {
            str(getattr(item, "aoi_id", "")).strip(): item
            for item in self._port.list_aois(project_id)
            if str(getattr(item, "aoi_id", "")).strip()
        }
        definition = definitions.get(aoi_id)
        if definition is None:
            return "original_scene"
        source_ids = {
            str(getattr(variant, "analysis_source_id", "original_scene") or "original_scene").strip()
            or "original_scene"
            for variant in tuple(getattr(definition, "variants", ()) or ())
            if bool(getattr(variant, "active", True))
        }
        if not source_ids:
            source_ids = {
                str(getattr(reference, "analysis_source_id", "original_scene") or "original_scene").strip()
                or "original_scene"
                for reference in tuple(getattr(definition, "references", ()) or ())
            }
        if len(source_ids) > 1:
            video_keys = set()
            for sid in source_ids:
                vkey = self._resolve_video_identity_key(
                    project_id, canonical_recording_id, sid, definitions
                )
                if vkey:
                    video_keys.add(vkey)
                else:
                    video_keys.add(f"__unknown_{sid}__")

            if len(video_keys) == 1 and not next(iter(video_keys)).startswith("__unknown_"):
                shared_key = next(iter(video_keys))
                active_vkey = self._resolve_video_identity_key(
                    project_id, canonical_recording_id, self._active_analysis_source_id, definitions
                )
                if (
                    self._active_analysis_source_id in source_ids
                    or active_vkey == shared_key
                ):
                    return self._active_analysis_source_id
                return next(iter(source_ids))

            raise UserError(
                code="AOI_MAPPING_SOURCE_CONFLICT",
                title=self.tr("AOI data sources inconsistent"),
                message=(
                    self.tr("AOI '{aoi_id}' has several data sources, so a new recording group cannot be created automatically. Keep a single data source in the AOI library first.").format(aoi_id=aoi_id)
                ),
                retryable=False,
            )
        return next(iter(source_ids), "original_scene")

    def cancel_fixation_attribution(self, *, notify: bool = True) -> None:
        handle = self._active_fixation_handle
        if handle is None:
            return
        handle.cancel()
        if notify and not self._closing:
            self.fixation_attribution_progress_changed.emit(0, "CANCELLING")

    @staticmethod
    def _mapping_resources_missing_error(view: object) -> UserError:
        """Build the AOI_MAPPING_RESOURCES_MISSING error from a readiness view.

        The missing entries must reach the operator verbatim: the message
        enumerates every ``role: detail`` pair, falling back to a generic line
        only when the view carries no structured entries.
        """
        missing = tuple(getattr(view, "missing", ()) or ())
        parts: list[str] = []
        for item in missing:
            if not isinstance(item, Mapping):
                continue
            role = str(item.get("role", "") or "").strip()
            detail = str(item.get("detail", "") or "").strip()
            parts.append(f"{role}: {detail}" if role else detail)
        summary = "；".join(part for part in parts if part)
        if not summary:
            summary = QCoreApplication.translate("AoiController", "The current recording lacks the declared resources needed to run V3 mapping.")
        return UserError(
            code="AOI_MAPPING_RESOURCES_MISSING",
            title=QCoreApplication.translate("AoiController", "Mapping resources incomplete"),
            message=summary,
            retryable=True,
        )

    def prepare_weighted_fixation_mapping_v3(
        self,
        *,
        aoi_ids: Sequence[str] | None,
        config: object | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ) -> None:
        """Check Page6's declared mapping resources on a worker without I/O.

        This is the light readiness gate only (declared resources plus file
        existence).  Heavy input validation stays inside the actual mapping
        run, which re-validates everything before dispatching.
        """
        self._mapping_v3_preflight_generation += 1
        generation = self._mapping_v3_preflight_generation
        self._mapping_v3_preflight_cache = None
        self.fixation_attribution_preflight_started.emit()
        project_id = str(self._active_project_id or "").strip()
        recording_id = str(self._active_recording_id or "").strip()
        clean_aoi_ids = tuple(dict.fromkeys(
            str(value).strip() for value in (aoi_ids or ()) if str(value).strip()
        ))
        readiness = getattr(self._port, "get_mapping_readiness", None)
        if not project_id or not recording_id:
            self.fixation_attribution_preflight_failed.emit(UserError(
                code="AOI_MAPPING_PREFLIGHT_SCOPE_INVALID",
                title=self.tr("No recording selected"),
                message=self.tr("Select a recording first, then check the YOLO V3 mapping inputs."),
                retryable=False,
            ))
            return
        if not clean_aoi_ids:
            self.fixation_attribution_preflight_failed.emit(UserError(
                code="AOI_MAPPING_SCOPE_EMPTY",
                title=self.tr("No AOI to map"),
                message=self.tr("The AOI library of this recording has no AOI that can take part in mapping."),
                retryable=False,
            ))
            return
        if not callable(readiness):
            self.fixation_attribution_preflight_failed.emit(UserError(
                code="AOI_MAPPING_PIPELINE_UNAVAILABLE",
                title=self.tr("AOI Mapping V3 unavailable"),
                message=self.tr("The current backend provides no mapping resource check."),
                retryable=False,
            ))
            return

        def task():
            return readiness(
                project_id=project_id,
                recording_id=recording_id,
                aoi_ids=clean_aoi_ids,
            )

        def on_done(_task_id: str, view: object) -> None:
            if (
                generation != self._mapping_v3_preflight_generation
                or project_id != self._active_project_id
                or recording_id != self._active_recording_id
            ):
                return
            if not isinstance(view, AoiMappingReadinessView) or not view.ready:
                if not isinstance(view, AoiMappingReadinessView):
                    self.fixation_attribution_preflight_failed.emit(UserError(
                        code="AOI_MAPPING_PREFLIGHT_FAILED",
                        title=self.tr("YOLO V3 input check failed"),
                        message=str(
                            getattr(view, "message", "")
                            or self.tr("The V3 input check returned no valid scope.")
                        ),
                        retryable=True,
                    ))
                else:
                    self.fixation_attribution_preflight_failed.emit(
                        self._mapping_resources_missing_error(view)
                    )
                return
            self._mapping_v3_preflight_cache = (
                project_id,
                recording_id,
                clean_aoi_ids,
                view,
            )
            self.fixation_attribution_preflight_completed.emit(view)

        def on_failed(_task_id: str, error: object) -> None:
            if generation != self._mapping_v3_preflight_generation:
                return
            self._mapping_v3_preflight_cache = None
            self.fixation_attribution_preflight_failed.emit(error)

        self._task_runner.submit(
            task,
            task_id=f"aoi_mapping_v3_preflight_{uuid.uuid4().hex[:8]}",
            on_succeeded=on_done,
            on_failed=on_failed,
        )

    def prepare_composite_mapping(
        self,
        *,
        aoi_ids: Sequence[str] | None,
        config: object | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ) -> None:
        """Check composite mapping inputs asynchronously and cache preflight verdict."""
        self._composite_preflight_generation += 1
        generation = self._composite_preflight_generation
        self._composite_preflight_cache = None
        self.fixation_attribution_preflight_started.emit()
        project_id = str(self._active_project_id or "").strip()
        recording_id = str(self._active_recording_id or "").strip()
        source_id = str(self._active_analysis_source_id or "original_scene").strip()
        clean_aoi_ids = tuple(dict.fromkeys(
            str(value).strip() for value in (aoi_ids or ()) if str(value).strip()
        ))
        prepare_fn = getattr(self._port, "prepare_composite_mapping", None)
        if not project_id or not recording_id:
            self.fixation_attribution_preflight_failed.emit(UserError(
                code="AOI_MAPPING_PREFLIGHT_SCOPE_INVALID",
                title=self.tr("No recording selected"),
                message=self.tr("Select a recording first, then check the composite mapping inputs."),
                retryable=False,
            ))
            return
        if not clean_aoi_ids:
            self.fixation_attribution_preflight_failed.emit(UserError(
                code="AOI_MAPPING_SCOPE_EMPTY",
                title=self.tr("No AOI to map"),
                message=self.tr("The AOI library of this recording has no AOI that can take part in mapping."),
                retryable=False,
            ))
            return
        if not callable(prepare_fn):
            self.fixation_attribution_preflight_failed.emit(UserError(
                code="AOI_MAPPING_PIPELINE_UNAVAILABLE",
                title=self.tr("Composite mapping unavailable"),
                message=self.tr("The current backend provides no composite mapping resource check."),
                retryable=False,
            ))
            return

        def task():
            return prepare_fn(
                project_id=project_id,
                recording_id=recording_id,
                analysis_source_id=source_id,
                config=config,
                aoi_ids=clean_aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
            )

        def on_done(_task_id: str, view: object) -> None:
            if (
                generation != self._composite_preflight_generation
                or project_id != self._active_project_id
                or recording_id != self._active_recording_id
                or source_id != self._active_analysis_source_id
            ):
                return
            if not isinstance(view, AoiCompositePreflightView) or not view.ready:
                msg = str(
                    getattr(view, "message", "")
                    or self.tr("The composite input check did not pass.")
                )
                self.fixation_attribution_preflight_failed.emit(UserError(
                    code="AOI_COMPOSITE_PREFLIGHT_FAILED",
                    title=self.tr("Composite mapping input check failed"),
                    message=msg,
                    retryable=True,
                ))
                return
            self._composite_preflight_cache = (
                project_id,
                recording_id,
                source_id,
                clean_aoi_ids,
                view,
            )
            self.fixation_attribution_preflight_completed.emit(view)

        def on_failed(_task_id: str, error: object) -> None:
            if generation != self._composite_preflight_generation:
                return
            self._composite_preflight_cache = None
            self.fixation_attribution_preflight_failed.emit(error)

        self._task_runner.submit(
            task,
            task_id=f"aoi_composite_preflight_{uuid.uuid4().hex[:8]}",
            on_succeeded=on_done,
            on_failed=on_failed,
        )

    def start_composite_mapping(
        self,
        *,
        frame_range: tuple[int, int] | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        config: object | None = None,
        aoi_ids: Sequence[str] | None = None,
        analysis_source_id: str | None = None,
        recording_id: str | None = None,
    ) -> None:
        """Run composite mapping after preflight verification.

        ``recording_id`` comes from the run control's selection; the active
        (left-list) recording is only a fallback for legacy callers.
        """
        project_id = str(self._active_project_id or "").strip()
        target_recording_id = str(
            recording_id or self._active_recording_id or ""
        ).strip()
        source_id = str(analysis_source_id or self._active_analysis_source_id or "original_scene").strip()
        clean_aoi_ids = tuple(dict.fromkeys(
            str(value).strip() for value in (aoi_ids or ()) if str(value).strip()
        ))
        cache = self._composite_preflight_cache
        if (
            cache is None
            or cache[0] != project_id
            or cache[1] != target_recording_id
            or cache[2] != source_id
            or cache[3] != clean_aoi_ids
        ):
            self.error_occurred.emit(UserError(
                code="AOI_MAPPING_PREFLIGHT_STALE",
                title=self.tr("Mapping inputs not checked yet"),
                message=self.tr("Wait for the mapping resource check to finish before running."),
                retryable=True,
            ))
            return
        prepared_view = cache[4]
        self._start_composite_mapping(
            frame_range=frame_range,
            fixation_ids=fixation_ids,
            config=config,
            aoi_ids=clean_aoi_ids,
            analysis_source_id=source_id,
            prepared_scope=prepared_view,
            recording_id=target_recording_id,
        )

    def _start_composite_mapping(
        self,
        *,
        frame_range: tuple[int, int] | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        config: object | None = None,
        aoi_ids: Sequence[str] | None = None,
        analysis_source_id: str | None = None,
        prepared_scope: AoiCompositePreflightView | None = None,
        recording_id: str | None = None,
    ) -> None:
        if self._active_fixation_handle is not None:
            self.error_occurred.emit(UserError(
                code="AOI_MAPPING_BUSY",
                title=self.tr("Mapping is running"),
                message=self.tr("An AOI mapping task is already running; wait for it to finish or cancel it."),
                retryable=False,
            ))
            return

        project_id = str(self._active_project_id or "").strip()
        target_recording_id = str(
            recording_id or self._active_recording_id or ""
        ).strip()
        source_id = str(analysis_source_id or self._active_analysis_source_id or "original_scene").strip()
        if not project_id or not target_recording_id:
            self.error_occurred.emit(UserError(
                code="AOI_MAPPING_SCOPE_INVALID",
                title=self.tr("No recording selected"),
                message=self.tr("Select a recording before running mapping."),
                retryable=False,
            ))
            return

        run_fn = getattr(self._port, "run_composite_mapping", None)
        if not callable(run_fn):
            self.error_occurred.emit(UserError(
                code="AOI_COMPOSITE_MAPPING_PIPELINE_UNAVAILABLE",
                title=self.tr("Composite mapping unavailable"),
                message=self.tr("The current backend provides no composite mapping run interface."),
                retryable=False,
            ))
            return

        task_id = f"aoi_composite_{uuid.uuid4().hex[:8]}"
        self._active_fixation_task_id = task_id
        cancellation = self._cancellation_factory()
        self._active_fixation_cancellation = cancellation

        self.fixation_attribution_started.emit(task_id)

        def on_done(completed_task_id: str, result: object) -> None:
            if completed_task_id != self._active_fixation_task_id:
                return
            self._active_fixation_handle = None
            self._active_fixation_task_id = None
            self._active_fixation_cancellation = None
            if not self._closing:
                if project_id == self._active_project_id:
                    self.fixation_attribution_completed.emit(result)

        def on_err(completed_task_id: str, error: object) -> None:
            if completed_task_id == self._active_fixation_task_id:
                self._active_fixation_handle = None
                self._active_fixation_task_id = None
                self._active_fixation_cancellation = None
            if not self._closing:
                if project_id == self._active_project_id:
                    self.error_occurred.emit(error)
                    self.fixation_attribution_failed.emit(completed_task_id, error)

        def on_cancelled(completed_task_id: str) -> None:
            if completed_task_id == self._active_fixation_task_id:
                self._active_fixation_handle = None
                self._active_fixation_task_id = None
                self._active_fixation_cancellation = None
            if not self._closing:
                self.fixation_attribution_cancelled.emit(completed_task_id)

        def comp_progress(completed: int, total: int, stage: str) -> None:
            percent = int(completed * 100 / max(total, 1)) if total > 0 else int(completed)
            percent = max(0, min(100, percent))
            self.fixation_attribution_progress_changed.emit(percent, stage)

        def comp_task():
            cfg = config
            if hasattr(cfg, "to_backend_config"):
                cfg = cfg.to_backend_config()
            return run_fn(
                project_id=project_id,
                recording_id=target_recording_id,
                analysis_source_id=source_id,
                config=cfg,
                progress=comp_progress,
                cancellation=cancellation,
                aoi_ids=aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
                prepared_scope=prepared_scope,
            )

        self._active_fixation_handle = self._task_runner.submit(
            comp_task,
            task_id=task_id,
            on_succeeded=on_done,
            on_failed=on_err,
            on_cancelled=on_cancelled,
        )

    def start_batch_composite_mapping(
        self,
        *,
        project_id: str,
        recording_ids: Sequence[str],
        config: object | None = None,
        aoi_ids: Sequence[str] | None = None,
        batch_controller: RecordingBatchController | None = None,
        on_item_completed: Callable[[int, int, Any], None] | None = None,
        on_finished: Callable[[Any], None] | None = None,
    ) -> Any:
        """Run composite mapping serially across multiple recordings with isolated scope per item."""
        clean_project_id = str(project_id or self._active_project_id or "").strip()
        clean_recording_ids = tuple(
            dict.fromkeys(
                str(rid).strip()
                for rid in (recording_ids or ())
                if str(rid).strip()
            )
        )
        if not clean_project_id or not clean_recording_ids:
            self.error_occurred.emit(
                UserError(
                    code="AOI_BATCH_SCOPE_EMPTY",
                    title=self.tr("No recording selected"),
                    message=self.tr("Select at least one recording to run mapping."),
                    retryable=False,
                )
            )
            return None

        clean_aoi_ids = tuple(
            dict.fromkeys(
                str(aid).strip()
                for aid in (aoi_ids or ())
                if str(aid).strip()
            )
        )
        batch_ctrl = batch_controller or getattr(self, "_batch_controller", None)
        if batch_ctrl is None:
            batch_ctrl = RecordingBatchController(
                self._task_runner,
                cancellation_factory=self._cancellation_factory,
            )
            self._batch_controller = batch_ctrl

        plan_id = f"batch_composite_{uuid.uuid4().hex[:8]}"
        items = tuple(
            RecordingBatchItemView(
                recording_id=rid,
                display_name=rid,
                eligible=True,
            )
            for rid in clean_recording_ids
        )
        plan = RecordingBatchPlan(
            batch_run_id=plan_id,
            project_id=clean_project_id,
            job_kind=RecordingBatchJobKind.AOI_MAPPING_V3,
            items=items,
            frozen_parameters={
                "aoi_ids": clean_aoi_ids,
                "config": config,
            },
        )

        # Fixation-weighted batch progress. Items run serially on a worker
        # thread; the GUI thread only reads ``percent`` / ``message``.
        # ``totals`` stays {} (equal weighting, today's behaviour) when any
        # recording's fixation count is unavailable.
        tracker_lock = threading.Lock()
        tracker = {
            "totals": None,
            "done_before": 0.0,
            "percent": None,
            "message": None,
        }
        recording_order = {
            rid: idx for idx, rid in enumerate(clean_recording_ids, start=1)
        }

        def _resolve_item_scope(rid: str):
            item_aoi_ids = self.applicable_aoi_ids_for_recording(clean_project_id, rid)
            if clean_aoi_ids:
                filtered = tuple(aid for aid in clean_aoi_ids if aid in item_aoi_ids)
                if filtered:
                    item_aoi_ids = filtered
            elif not item_aoi_ids and hasattr(self._port, "list_aois"):
                try:
                    all_aois = self._port.list_aois(clean_project_id, rid)
                    item_aoi_ids = tuple(
                        str(getattr(a, "aoi_id", "")).strip()
                        for a in (all_aois or ())
                        if str(getattr(a, "aoi_id", "")).strip()
                    )
                except Exception:
                    item_aoi_ids = ()

            try:
                source_id = self._mapping_run_source_id(
                    clean_project_id, rid, item_aoi_ids
                )
            except Exception:
                source_id = "original_scene"
            return item_aoi_ids, source_id

        def _count_batch_fixations() -> dict:
            counter = getattr(self._port, "count_mapping_fixations", None)
            counts = {}
            for rid in clean_recording_ids:
                try:
                    if not callable(counter):
                        counts[rid] = None
                        continue
                    _, count_source_id = _resolve_item_scope(rid)
                    counts[rid] = int(
                        counter(
                            clean_project_id,
                            rid,
                            analysis_source_id=count_source_id,
                        )
                    )
                except Exception:
                    counts[rid] = None
            values = list(counts.values())
            if any(v is None for v in values) or sum(v for v in values if v is not None) <= 0:
                return {}
            return {rid: int(v) for rid, v in counts.items()}

        def _ensure_fixation_totals() -> None:
            with tracker_lock:
                if tracker["totals"] is not None:
                    return
            counted = _count_batch_fixations()
            with tracker_lock:
                if tracker["totals"] is None:
                    tracker["totals"] = counted

        def _mark_item_finished(rid: str) -> None:
            with tracker_lock:
                totals = tracker["totals"]
                if not totals:
                    return
                tracker["done_before"] += float(totals.get(rid, 0))
                done = float(tracker["done_before"])
                global_total = sum(totals.values())
                if done >= global_total:
                    tracker["percent"] = 100.0
                else:
                    tracker["percent"] = min(99.9, done * 100.0 / global_total)
                tracker["message"] = (
                    self.tr("Fixations processed {done}/{global_total} · recording {value}/{clean_recording_ids} · done").format(done=int(done), global_total=global_total, value=recording_order.get(rid, 0), clean_recording_ids=len(clean_recording_ids))
                )

        def _item_runner(
            item: RecordingBatchItemView,
            progress_sink: Callable[[ProgressView], None],
            cancellation: CancellationPort | None,
        ) -> RecordingBatchItemResultView:
            rid = item.recording_id
            _ensure_fixation_totals()
            item_aoi_ids, source_id = _resolve_item_scope(rid)

            if not item_aoi_ids:
                _mark_item_finished(rid)
                return RecordingBatchItemResultView(
                    recording_id=rid,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.FAILED,
                    error_code="AOI_MAPPING_SCOPE_EMPTY",
                    error_message=self.tr("This recording has no AOI that can take part in mapping"),
                )

            def _comp_batch_progress(completed: int, total: int, stage: str) -> None:
                pct = int(completed * 100 / max(total, 1)) if total > 0 else int(completed)
                pct = max(0, min(100, pct))
                fraction = max(0.0, min(1.0, completed / max(total, 1)))
                sink_percent = float(pct)
                with tracker_lock:
                    totals = tracker["totals"]
                    if totals:
                        sink_percent = fraction * 100.0
                        global_total = sum(totals.values())
                        global_done, percent = _weighted_fixation_progress(
                            tracker["done_before"],
                            fraction,
                            totals.get(rid, 0),
                            global_total,
                        )
                        tracker["percent"] = min(99.9, max(0.0, percent))
                        tracker["message"] = (
                            self.tr("Fixations processed {global_done}/{global_total} · recording {value}/{clean_recording_ids} · {stage}").format(global_done=int(global_done), global_total=global_total, value=recording_order.get(rid, 0), clean_recording_ids=len(clean_recording_ids), stage=stage)
                        )
                progress_sink(
                    ProgressView(
                        task_id=plan.batch_run_id,
                        stage=self.tr("Recording {display_name} · {stage}").format(display_name=item.display_name, stage=stage),
                        completed=pct,
                        total=100,
                        percent=sink_percent,
                        message=self.tr("Recording {display_name} · {stage}").format(display_name=item.display_name, stage=stage),
                    )
                )

            try:
                comp_config = config
                if hasattr(comp_config, "to_backend_config"):
                    comp_config = comp_config.to_backend_config()
                result = self._port.run_composite_mapping(
                    project_id=clean_project_id,
                    recording_id=rid,
                    analysis_source_id=source_id,
                    config=comp_config,
                    progress=_comp_batch_progress,
                    cancellation=cancellation,
                    aoi_ids=item_aoi_ids,
                    fixation_ids=None,
                    frame_range=None,
                    prepared_scope=None,
                )
                return RecordingBatchItemResultView(
                    recording_id=rid,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.COMPLETED,
                    run_id=str(getattr(result, "run_id", "") or ""),
                    receipt=result,
                )
            except Exception as exc:
                code = str(getattr(exc, "code", "AOI_MAPPING_FAILED") or "AOI_MAPPING_FAILED")
                msg = str(getattr(exc, "message", str(exc)) or str(exc))
                return RecordingBatchItemResultView(
                    recording_id=rid,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.FAILED,
                    error_code=code,
                    error_message=msg,
                )
            finally:
                _mark_item_finished(rid)

        def _on_item_completed_main(
            idx: int, total: int, item_result: RecordingBatchItemResultView
        ) -> None:
            self.fixation_attribution_batch_item_completed.emit(
                idx, total, item_result
            )
            if getattr(item_result, "receipt", None) is not None:
                self.fixation_attribution_completed.emit(item_result.receipt)
            if on_item_completed is not None:
                on_item_completed(idx, total, item_result)

        def _on_finished_main(summary: RecordingBatchSummary) -> None:
            self.fixation_attribution_batch_finished.emit(summary)
            if on_finished is not None:
                on_finished(summary)

        def _on_batch_progress(view: ProgressView) -> None:
            with tracker_lock:
                weighted_percent = tracker["percent"]
                weighted_message = tracker["message"]
            if weighted_percent is not None:
                self.fixation_attribution_progress_changed.emit(
                    max(0, min(100, int(weighted_percent))),
                    str(weighted_message or ""),
                )
                return
            # ``completed`` counts finished *items* (stays 0 while the only
            # item runs); the percent field carries the live sub-progress.
            # Prefer ``message``, which carries "(1/1) recording · stage".
            self.fixation_attribution_progress_changed.emit(
                max(0, min(100, int(float(getattr(view, "percent", 0) or 0)))),
                str(
                    getattr(view, "message", "")
                    or getattr(view, "stage", "")
                    or ""
                ),
            )

        batch_ctrl.batch_progress.connect(_on_batch_progress)
        self.fixation_attribution_batch_started.emit(plan)
        self.fixation_attribution_started.emit(plan_id)
        return batch_ctrl.submit_batch(
            plan,
            item_runner=_item_runner,
            on_item_completed_main_thread=_on_item_completed_main,
            on_finished_main_thread=_on_finished_main,
        )

    @staticmethod
    def _convert_decoded_frame_to_rgb(decoded_frame: object) -> Optional[np.ndarray]:
        try:
            width_px = int(getattr(decoded_frame, "width_px", 0) or 0)
            height_px = int(getattr(decoded_frame, "height_px", 0) or 0)
            bytes_per_line = int(getattr(decoded_frame, "bytes_per_line", 0) or 0)
            bgra_bytes = getattr(decoded_frame, "bgra_bytes", None)
            if (
                width_px <= 0
                or height_px <= 0
                or bytes_per_line < width_px * 4
                or bytes_per_line % 4 != 0
                or bgra_bytes is None
            ):
                return None
            raw = np.frombuffer(bgra_bytes, dtype=np.uint8)
            bgra = raw.reshape((height_px, bytes_per_line // 4, 4))
            return bgra[:, :width_px, :3][:, :, ::-1].copy()
        except (TypeError, ValueError, BufferError):
            return None

    @property
    def _frame_rgb(self) -> Optional[np.ndarray]:
        if self._cached_frame_rgb is None and self._decoded_frame is not None:
            self._cached_frame_rgb = self._convert_decoded_frame_to_rgb(
                self._decoded_frame
            )
        return self._cached_frame_rgb

    @_frame_rgb.setter
    def _frame_rgb(self, value: Optional[np.ndarray]) -> None:
        self._cached_frame_rgb = None if value is None else np.asarray(value)
        if value is None:
            self._decoded_frame = None

    def set_frame_context(
        self,
        *,
        frame_idx: int,
        frame_time_us: int,
        image_rgb: Optional[np.ndarray] = None,
        paused: bool,
        frame_generation: Optional[int] = None,
        decoded_frame: Optional[object] = None,
    ) -> None:
        """Set the current decoded frame without allowing widget-side parsing."""
        if self.is_dirty and self._frame_idx != frame_idx:
            raise UserError(
                code="UNSAVED_AOI_EDIT",
                title=self.tr("AOI edit is not saved"),
                message=self.tr("Save or discard the current AOI edit before changing frame."),
                retryable=False,
            )
        self._frame_idx = frame_idx
        self._frame_generation = frame_generation
        self._frame_time_us = frame_time_us
        if image_rgb is not None:
            self._cached_frame_rgb = np.asarray(image_rgb)
            self._decoded_frame = decoded_frame
        else:
            self._cached_frame_rgb = None
            self._decoded_frame = decoded_frame
        if self._editor_state not in {
            AoiEditorState.SAM_EDITING,
            AoiEditorState.SEGMENTING,
            AoiEditorState.SAVING,
        }:
            self._set_editor_state(AoiEditorState.PAUSED if paused else AoiEditorState.PLAYING)

    def set_playback_state(self, paused: bool) -> None:
        """Mirror the AOI frame controller without replacing the cached frame."""
        if self._editor_state in {
            AoiEditorState.SAM_EDITING,
            AoiEditorState.SEGMENTING,
            AoiEditorState.SAVING,
        }:
            return
        self._set_editor_state(AoiEditorState.PAUSED if paused else AoiEditorState.PLAYING)

    def begin_new_aoi(self) -> None:
        self._require_clean_navigation()
        if self._editor_state is not AoiEditorState.PAUSED or self._frame_rgb is None:
            raise UserError(
                code="AOI_FRAME_NOT_PAUSED",
                title=self.tr("Pause the video first"),
                message=self.tr("A new AOI can only start from a paused video frame."),
                retryable=False,
            )
        self._active_aoi_id = None
        self._active_variant_id = None
        self._edit_target = AoiEditTarget.NEW_AOI
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._segmentation_pending = False
        self._candidate = None
        self._set_dirty(False)
        self._set_editor_state(AoiEditorState.SAM_EDITING)
        self.candidate_changed.emit(None)
        # A new AOI starts in prompt mode.  Existing override/group/anchor
        # flows retain their explicit activation behavior.
        self.sam_prompt_activation_requested.emit()

    def begin_override(self, aoi_id: str, variant_id: str) -> None:
        self._require_clean_navigation()
        if self._editor_state is not AoiEditorState.PAUSED or self._frame_rgb is None:
            raise UserError(
                code="AOI_FRAME_NOT_PAUSED",
                title=self.tr("Pause the video first"),
                message=self.tr("An AOI override can only start from a paused video frame."),
                retryable=False,
            )
        self._active_aoi_id = aoi_id
        self._active_variant_id = variant_id
        self._edit_target = AoiEditTarget.RECORDING_OVERRIDE
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._segmentation_pending = False
        self._candidate = None
        self._set_dirty(False)
        self._set_editor_state(AoiEditorState.SAM_EDITING)
        self.candidate_changed.emit(None)

    def begin_tracking_anchor(self, aoi_id: str) -> None:
        """Start a recording-local anchor edit for an existing AOI."""
        self._require_clean_navigation()
        if self._editor_state is not AoiEditorState.PAUSED or self._frame_rgb is None:
            raise UserError(
                code="AOI_FRAME_NOT_PAUSED",
                title=self.tr("Pause the video first"),
                message=self.tr("A tracking anchor can only be defined from a paused video frame."),
                retryable=False,
            )
        if not str(aoi_id).strip():
            raise UserError(
                code="AOI_ANCHOR_INVALID",
                title=self.tr("AOI is required"),
                message=self.tr("Select an AOI before defining a tracking anchor."),
                retryable=False,
            )
        self._active_aoi_id = str(aoi_id)
        self._active_variant_id = None
        self._edit_target = AoiEditTarget.LOCAL_ANCHOR
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._segmentation_pending = False
        self._candidate = None
        self._set_dirty(False)
        self._set_editor_state(AoiEditorState.SAM_EDITING)
        self.candidate_changed.emit(None)

    def begin_review_reference(self, aoi_id: str) -> None:
        """Start a Review-scoped SAM2 reference edit on the paused frame.

        Review references are intentionally kept separate from AOI Library
        writes.  The existing SAM2 port and frame canvas are reused, while
        the caller later persists the accepted candidate through ReviewPort.
        """
        self._require_clean_navigation()
        if self._editor_state is not AoiEditorState.PAUSED or self._frame_rgb is None:
            raise UserError(
                code="AOI_FRAME_NOT_PAUSED",
                title=self.tr("Pause the video first"),
                message=self.tr("A Review reference can only be defined from a paused video frame."),
                retryable=False,
            )
        normalized_aoi_id = str(aoi_id or "").strip()
        if not normalized_aoi_id:
            raise UserError(
                code="REVIEW_REFERENCE_INVALID",
                title=self.tr("AOI is required"),
                message=self.tr("Select an AOI before starting Review reference selection."),
                retryable=False,
            )
        self._active_aoi_id = normalized_aoi_id
        self._active_variant_id = None
        self._edit_target = AoiEditTarget.REVIEW_REFERENCE
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._segmentation_pending = False
        self._candidate = None
        self._set_dirty(False)
        self._set_editor_state(AoiEditorState.SAM_EDITING)
        self.candidate_changed.emit(None)
        self.sam_prompt_activation_requested.emit()

    def finish_review_reference(self, *, keep_candidate: bool = True) -> None:
        """Leave Review SAM2 editing without writing the AOI Library.

        ``keep_candidate`` is used after an accepted Review reference is
        persisted so the mask remains visible as a preview while the user
        chooses the rebuild ranges.  Cancelling should use
        :meth:`discard_aoi_edit` instead, which clears the preview.
        """
        if self._edit_target is not AoiEditTarget.REVIEW_REFERENCE:
            return
        self._segmentation_pending = False
        self._invalidate_active_segmentation()
        self._prompt_points.clear()
        self._prompt_labels.clear()
        if not keep_candidate:
            self._candidate = None
        self._edit_target = AoiEditTarget.NONE
        self._set_dirty(False)
        self._set_editor_state(
            AoiEditorState.PAUSED if self._frame_rgb is not None else AoiEditorState.IDLE
        )
        self.candidate_changed.emit(self._candidate)

    def auto_initialize_anchors(
        self,
        recording_ids: Sequence[str],
        aoi_ids: Sequence[str],
        *,
        analysis_source_ids_by_recording: Mapping[str, str] | None = None,
        analysis_source_id: str | None = None,
        on_finished: Callable[[tuple[tuple[str, str], ...]], None] | None = None,
    ) -> None:
        """Persist safe local anchors from references made on the same recording.

        A group reference from another recording is intentionally excluded.  The
        reference must carry the current recording id, frame index, real mask,
        and non-fallback provenance before it can be materialized as a local
        tracking seed.
        """
        project_id = self._active_project_id
        recordings = tuple(str(value) for value in recording_ids if str(value))
        aois = tuple(str(value) for value in aoi_ids if str(value))
        if not project_id or not recordings or not aois:
            if on_finished is not None:
                on_finished(())
            return
        source_ids_by_recording = {
            recording_id: self._source_for_recording(
                recording_id,
                (
                    (analysis_source_ids_by_recording or {}).get(
                        recording_id,
                        "original_scene",
                    )
                    if analysis_source_ids_by_recording is not None
                    else analysis_source_id
                ),
            )
            for recording_id in recordings
        }
        task_id = f"aoi_auto_anchor_{uuid.uuid4().hex[:6]}"

        def task() -> tuple[tuple[str, str], ...]:
            definitions = {
                str(item.aoi_id): item for item in self._port.list_aois(project_id)
            }
            saved: list[tuple[str, str]] = []
            for recording_id in recordings:
                # Capture source identity before dispatching the worker so a
                # later recording/source switch cannot change this batch's
                # provenance midway through anchor materialization.
                source_id = source_ids_by_recording[recording_id]
                try:
                    existing_anchors = self._port.list_anchors(
                        project_id,
                        recording_id,
                        source_id,
                    )
                except TypeError as error:
                    # Keep legacy test/dummy ports usable for the original
                    # source.  An external operation must fail closed rather
                    # than read an unfiltered mixed-source anchor list.
                    if source_id != "original_scene":
                        raise
                    if "analysis_source_id" not in str(error) and "positional" not in str(error):
                        raise
                    existing_anchors = self._port.list_anchors(project_id, recording_id)
                existing = {
                    str(item.aoi_id)
                    for item in existing_anchors
                }
                for aoi_id in aois:
                    if aoi_id in existing:
                        continue
                    definition = definitions.get(aoi_id)
                    if definition is None:
                        continue
                    try:
                        resolved = self._port.resolve_reference(
                            project_id,
                            aoi_id,
                            recording_id,
                            source_id,
                        )
                    except TypeError as error:
                        if source_id != "original_scene":
                            raise
                        if "analysis_source_id" not in str(error) and "positional" not in str(error):
                            raise
                        resolved = self._port.resolve_reference(
                            project_id, aoi_id, recording_id
                        )
                    except (UserError, ValueError):
                        continue
                    if resolved is None:
                        continue
                    reference = next(
                        (
                            item
                            for item in definition.references
                            if item.reference_id == getattr(resolved, "reference_id", None)
                        ),
                        None,
                    )
                    if reference is None or not reference.mask_rle:
                        continue
                    metadata = dict(reference.metadata or {})
                    if bool(metadata.get("is_fallback", False)):
                        continue
                    frame_idx = getattr(resolved, "frame_idx", None)
                    if not isinstance(frame_idx, int) or isinstance(frame_idx, bool):
                        frame_idx = metadata.get("frame_idx", 0)
                    if not isinstance(frame_idx, int) or isinstance(frame_idx, bool):
                        frame_idx = 0
                    try:
                        self._port.set_anchor(
                            project_id,
                            recording_id,
                            aoi_id,
                            frame_idx,
                            reference.mask_rle,
                            frame_time_us=(
                                metadata.get("frame_time_us")
                                if isinstance(metadata.get("frame_time_us"), int)
                                and not isinstance(metadata.get("frame_time_us"), bool)
                                else None
                            ),
                            analysis_source_id=source_id,
                        )
                    except TypeError as error:
                        if "frame_time_us" in str(error):
                            try:
                                self._port.set_anchor(
                                    project_id,
                                    recording_id,
                                    aoi_id,
                                    frame_idx,
                                    reference.mask_rle,
                                    analysis_source_id=source_id,
                                )
                                existing.add(aoi_id)
                                saved.append((recording_id, aoi_id))
                                continue
                            except TypeError as source_error:
                                if source_id != "original_scene":
                                    raise source_error
                                if "analysis_source_id" not in str(source_error):
                                    raise
                                self._port.set_anchor(
                                    project_id,
                                    recording_id,
                                    aoi_id,
                                    frame_idx,
                                    reference.mask_rle,
                                )
                                existing.add(aoi_id)
                                saved.append((recording_id, aoi_id))
                                continue
                        if source_id != "original_scene":
                            raise
                        if "analysis_source_id" not in str(error):
                            raise
                        self._port.set_anchor(
                            project_id,
                            recording_id,
                            aoi_id,
                            frame_idx,
                            reference.mask_rle,
                        )
                    existing.add(aoi_id)
                    saved.append((recording_id, aoi_id))
            return tuple(saved)

        def on_done(_task_id: str, saved: tuple[tuple[str, str], ...]) -> None:
            if on_finished is not None:
                on_finished(saved)

        def on_err(_task_id: str, error: object) -> None:
            if isinstance(error, UserError):
                self.error_occurred.emit(error)
            if on_finished is not None:
                on_finished(())

        self._task_runner.submit(
            task,
            task_id=task_id,
            on_succeeded=on_done,
            on_failed=on_err,
        )

    def begin_group_reference(self, aoi_id: str, variant_id: str) -> None:
        self._require_clean_navigation()
        if self._editor_state is not AoiEditorState.PAUSED or self._frame_rgb is None:
            raise UserError(
                code="AOI_FRAME_NOT_PAUSED",
                title=self.tr("Pause the video first"),
                message=self.tr("A group reference can only start from a paused video frame."),
                retryable=False,
            )
        self._active_aoi_id = aoi_id
        self._active_variant_id = variant_id
        self._edit_target = AoiEditTarget.GROUP_REFERENCE
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._segmentation_pending = False
        self._candidate = None
        self._set_dirty(False)
        self._set_editor_state(AoiEditorState.SAM_EDITING)
        self.candidate_changed.emit(None)

    def add_positive_point(self, x_px: float, y_px: float) -> None:
        if self._editor_state not in {
            AoiEditorState.SAM_EDITING,
            AoiEditorState.SEGMENTING,
        } or self._frame_rgb is None:
            return
        self._prompt_points.append((float(x_px), float(y_px)))
        self._prompt_labels.append(1)
        self._set_dirty(True)
        self._submit_segmentation()

    def undo_last_point(self) -> None:
        if not self._prompt_points or self._editor_state not in {
            AoiEditorState.SAM_EDITING,
            AoiEditorState.SEGMENTING,
        }:
            return
        self._prompt_points.pop()
        self._prompt_labels.pop()
        if not self._prompt_points:
            self._segmentation_pending = False
            self._invalidate_active_segmentation()
            self._candidate = None
            self.candidate_changed.emit(None)
            self._set_editor_state(AoiEditorState.SAM_EDITING)
            self._set_dirty(True)
            return
        if self._active_segmentation_handle is not None:
            self._segmentation_pending = True
            self._cancel_active_segmentation(notify=False)
            return
        self._submit_segmentation()

    def clear_points(self) -> None:
        if self._editor_state not in {
            AoiEditorState.SAM_EDITING,
            AoiEditorState.SEGMENTING,
        }:
            return
        self._segmentation_pending = False
        self._invalidate_active_segmentation()
        self._prompt_points.clear()
        self._prompt_labels.clear()
        self._candidate = None
        self._set_dirty(True)
        self.candidate_changed.emit(None)
        self._set_editor_state(AoiEditorState.SAM_EDITING)

    def save_aoi_edit(
        self,
        *,
        name: str,
        description: str,
        color_hex: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        analysis_source_id: str | None = None,
    ) -> None:
        if self._frame_rgb is None or self._frame_idx is None:
            return
        if not self._active_project_id or not self._active_recording_id:
            return
        if self._editor_state is AoiEditorState.SEGMENTING:
            self.error_occurred.emit(UserError(
                code="AOI_SAVE_IN_PROGRESS",
                title=self.tr("SAM2 is still segmenting"),
                message=self.tr("Wait for the current SAM2 segmentation to finish before saving the AOI."),
                retryable=True,
            ))
            return
        if not name.strip():
            self.error_occurred.emit(UserError(
                code="AOI_SAVE_FAILED",
                title=self.tr("AOI name is required"),
                message=self.tr("Enter a name before saving this AOI."),
                retryable=False,
            ))
            return
        semantic_only = (
            self._candidate is None
            and self._edit_target is AoiEditTarget.NEW_AOI
            and not self._prompt_points
        )
        if self._candidate is None and not semantic_only:
            self.error_occurred.emit(UserError(
                code="AOI_SAVE_FAILED",
                title=self.tr("SAM mask is required"),
                message=self.tr("A SAM prompt was supplied; complete the segmentation before saving the AOI."),
                retryable=False,
            ))
            return
        if (
            not semantic_only
            and scope_mode == "EXPLICIT"
            and self._active_recording_id not in tuple(recording_ids)
        ):
            self.error_occurred.emit(UserError(
                code="AOI_SAVE_FAILED",
                title=self.tr("Current recording is not selected"),
                message=self.tr("The current recording must be included in an explicit Recording group."),
                retryable=False,
            ))
            return
        self._set_editor_state(AoiEditorState.SAVING)
        self.save_started.emit()
        task_id = f"aoi_save_{uuid.uuid4().hex[:6]}"
        candidate = self._candidate
        semantic_label = name.strip() if semantic_only else None
        project_id = self._active_project_id
        recording_id = self._active_recording_id
        source_id = self._source_for_recording(recording_id, analysis_source_id)
        frame_rgb = self._frame_rgb.copy()

        def task():
            return self._port.save_aoi_edit(
                project_id=project_id,
                current_recording_id=recording_id,
                edit_target=self._edit_target.value,
                aoi_id=self._active_aoi_id,
                variant_id=self._active_variant_id,
                name=name,
                description=description,
                color_hex=color_hex,
                scope_mode=scope_mode,
                recording_ids=tuple(recording_ids),
                canonical_recording_id=recording_id,
                frame_idx=self._frame_idx,
                frame_time_us=self._frame_time_us,
                image_rgb=frame_rgb,
                candidate=candidate,
                semantic_label=semantic_label,
                analysis_source_id=source_id,
            )

        def on_done(_task_id, result):
            self._active_aoi_id = getattr(result, "aoi_id", self._active_aoi_id)
            self._set_dirty(False)
            self._set_editor_state(AoiEditorState.PAUSED)
            self._edit_target = AoiEditTarget.NONE
            self._prompt_points.clear()
            self._prompt_labels.clear()
            self._candidate = None
            self.candidate_changed.emit(None)
            self.save_finished.emit(result)
            self.load_library(project_id)

        def on_err(_task_id, err):
            self._set_editor_state(AoiEditorState.SAM_EDITING)
            self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def _submit_segmentation(self) -> None:
        if self._frame_rgb is None or not self._prompt_points:
            return
        if self._active_segmentation_handle is not None:
            self._segmentation_pending = True
            self._cancel_active_segmentation(notify=False)
            return
        self._segmentation_pending = False
        self._set_editor_state(AoiEditorState.SEGMENTING)
        self.sam_progress_changed.emit(5, self.tr("Preparing the paused frame…"))
        image_rgb = self._frame_rgb.copy()
        points = tuple(self._prompt_points)
        labels = tuple(self._prompt_labels)
        frame_idx = self._frame_idx
        frame_generation = self._frame_generation
        task_id = f"aoi_segment_{uuid.uuid4().hex[:6]}"
        cancellation = self._cancellation_factory()
        self._active_segmentation_task_id = task_id

        def task():
            if cancellation.is_cancel_requested():
                return None
            self.sam_progress_changed.emit(25, self.tr("Loading SAM2 model…"))
            if cancellation.is_cancel_requested():
                return None
            self.sam_progress_changed.emit(60, self.tr("Running SAM2 inference…"))
            # The current port exposes one synchronous inference call, so 60%
            # denotes the active inference phase rather than model internals.
            if cancellation.is_cancel_requested():
                return None
            result = self._port.segment_frame(image_rgb, points, labels)
            if cancellation.is_cancel_requested():
                return None
            self.sam_progress_changed.emit(90, self.tr("Decoding the segmentation mask…"))
            return result

        def on_done(_task_id, result):
            if _task_id != self._active_segmentation_task_id:
                return
            self._active_segmentation_handle = None
            self._active_segmentation_task_id = None
            if self._closing:
                return
            if self._segmentation_pending:
                self._segmentation_pending = False
                self._submit_segmentation()
                return
            if result is None:
                self._set_editor_state(AoiEditorState.SAM_EDITING)
                return
            # A background SAM result must never overwrite a newer visible
            # frame.  The dirty-edit guard normally prevents this transition,
            # but the identity check also protects against queued callbacks.
            # Re-run the operator's prompt on the visible frame so the editor
            # never stays locked in SEGMENTING after dropping a stale result.
            if frame_idx != self._frame_idx or frame_generation != self._frame_generation:
                self._set_editor_state(AoiEditorState.SAM_EDITING)
                self._submit_segmentation()
                return
            self.sam_progress_changed.emit(100, self.tr("SAM2 segmentation complete."))
            self._candidate = AoiCandidateView(
                frame_idx=frame_idx or 0,
                mask_rle=result.mask_rle,
                points=points,
                point_labels=labels,
                area=result.area,
                bbox=result.bbox,
                centroid=result.centroid,
                mask_width=result.mask_width,
                mask_height=result.mask_height,
                model_name=result.model_name,
                model_version=result.model_version,
                checkpoint=result.checkpoint,
                backend=getattr(result, "backend", None),
                is_fallback=bool(getattr(result, "is_fallback", False)),
                frame_generation=frame_generation,
            )
            self._set_editor_state(AoiEditorState.SAM_EDITING)
            self.candidate_changed.emit(self._candidate)
            self.mask_segmented.emit(result.mask_rle)

        def on_err(_task_id, err):
            if _task_id == self._active_segmentation_task_id:
                self._active_segmentation_handle = None
                self._active_segmentation_task_id = None
            if self._closing:
                return
            if self._segmentation_pending:
                self._segmentation_pending = False
                self._submit_segmentation()
                return
            self._set_editor_state(AoiEditorState.SAM_EDITING)
            self.error_occurred.emit(err)

        def on_cancelled(_task_id):
            if _task_id != self._active_segmentation_task_id:
                return
            self._active_segmentation_handle = None
            self._active_segmentation_task_id = None
            if self._closing:
                return
            if self._segmentation_pending:
                self._segmentation_pending = False
                self._submit_segmentation()
                return
            self._set_editor_state(AoiEditorState.SAM_EDITING)

        self._active_segmentation_handle = self._task_runner.submit(
            task,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=on_done,
            on_failed=on_err,
            on_cancelled=on_cancelled,
        )

    def _set_editor_state(self, state: AoiEditorState) -> None:
        self._editor_state = state
        self.state_changed.emit(state)

    def _set_dirty(self, dirty: bool) -> None:
        next_state = AoiDirtyState.DIRTY if dirty else AoiDirtyState.CLEAN
        if self._dirty_state is next_state:
            return
        self._dirty_state = next_state
        self.dirty_changed.emit(dirty)

    def _require_clean_navigation(self) -> None:
        if self.is_dirty:
            raise UserError(
                code="UNSAVED_AOI_EDIT",
                title=self.tr("AOI edit is not saved"),
                message=self.tr("Save or discard the current AOI edit before starting another AOI edit."),
                retryable=False,
            )

    def load_resolution(
        self,
        aoi_id: str,
        recording_id: Optional[str] = None,
        analysis_source_id: str | None = None,
    ) -> None:
        project_id = self._active_project_id
        target_recording_id = recording_id or self._active_recording_id
        if not project_id or not target_recording_id:
            return
        source_id = self._source_for_recording(
            target_recording_id,
            analysis_source_id,
        )
        task_id = f"aoi_resolve_{uuid.uuid4().hex[:6]}"

        def task():
            try:
                return self._port.resolve_reference(
                    project_id,
                    aoi_id,
                    target_recording_id,
                    source_id,
                )
            except TypeError as error:
                # Only old original-scene test/dummy ports may omit the
                # source argument.  An external source must never fall back
                # to the unpinned resolver.
                if source_id != "original_scene":
                    raise
                if "analysis_source_id" not in str(error) and "positional" not in str(error):
                    raise
                return self._port.resolve_reference(
                    project_id,
                    aoi_id,
                    target_recording_id,
                )

        def on_done(_task_id, result):
            self.resolution_changed.emit(result)

        def on_err(_task_id, error):
            if isinstance(error, UserError):
                self.error_occurred.emit(error)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def update_variant_scope(
        self,
        aoi_id: str,
        variant_id: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        analysis_source_id: str | None = None,
    ) -> None:
        if not self._active_project_id:
            return
        project_id = self._active_project_id
        task_id = f"aoi_scope_{uuid.uuid4().hex[:6]}"

        def task():
            if analysis_source_id is None:
                return self._port.update_variant_scope(
                    project_id, aoi_id, variant_id, scope_mode, tuple(recording_ids)
                )
            try:
                return self._port.update_variant_scope(
                    project_id,
                    aoi_id,
                    variant_id,
                    scope_mode,
                    tuple(recording_ids),
                    analysis_source_id=analysis_source_id,
                )
            except TypeError as error:
                # Keep lightweight legacy/fake ports usable in page tests;
                # the real V01 adapter accepts the source pin above.
                if "analysis_source_id" not in str(error):
                    raise
                return self._port.update_variant_scope(
                    project_id, aoi_id, variant_id, scope_mode, tuple(recording_ids)
                )

        def on_done(_task_id, result):
            self.variant_changed.emit(result)
            self.load_library(project_id)

        def on_err(_task_id, error):
            if isinstance(error, UserError):
                self.error_occurred.emit(error)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def create_variant(
        self,
        aoi_id: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str | None = None,
    ) -> None:
        if not self._active_project_id:
            return
        project_id = self._active_project_id
        try:
            source_id = self._variant_creation_source(
                project_id,
                aoi_id,
                str(canonical_recording_id or "").strip(),
            )
        except UserError as error:
            # A new group is applied to the AOI's existing source namespace;
            # a page-level source selector must not silently create a second
            # namespace for the same AOI.
            self.error_occurred.emit(error)
            return
        task_id = f"aoi_group_create_{uuid.uuid4().hex[:6]}"

        def task():
            try:
                return self._port.create_variant(
                    project_id,
                    aoi_id,
                    scope_mode,
                    tuple(recording_ids),
                    canonical_recording_id,
                    source_id,
                )
            except TypeError as error:
                if source_id != "original_scene":
                    raise
                if "analysis_source_id" not in str(error) and "positional" not in str(error):
                    raise
                return self._port.create_variant(
                    project_id,
                    aoi_id,
                    scope_mode,
                    tuple(recording_ids),
                    canonical_recording_id,
                )

        def on_done(_task_id, result):
            self.variant_changed.emit(result)
            self.load_library(project_id)

        def on_err(_task_id, error):
            if isinstance(error, UserError):
                self.error_occurred.emit(error)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def delete_override(self, aoi_id: str, variant_id: str, recording_id: str) -> None:
        if not self._active_project_id:
            return
        project_id = self._active_project_id
        task_id = f"aoi_override_delete_{uuid.uuid4().hex[:6]}"

        def task():
            return self._port.delete_override(project_id, aoi_id, variant_id, recording_id)

        def on_done(_task_id, _result):
            self.override_deleted.emit(recording_id)
            self.load_library(project_id)
            if self._active_recording_id:
                self.load_resolution(aoi_id, self._active_recording_id)

        def on_err(_task_id, error):
            if isinstance(error, UserError):
                self.error_occurred.emit(error)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def load_library(self, project_id: str) -> None:
        task_id = f"aoi_load_lib_{uuid.uuid4().hex[:6]}"

        def task():
            return self._port.list_aois(project_id)

        def on_done(_t_id, aois):
            self.aois_loaded.emit(aois)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def save_semantic_aoi(self, request: AoiSemanticSaveRequest) -> None:
        """Asynchronously save a semantic AOI definition."""
        p_id = str(request.project_id or self._active_project_id or "").strip()
        if not p_id:
            return
        task_id = f"aoi_semantic_save_{uuid.uuid4().hex[:6]}"

        def task():
            saved_view = self._port.save_semantic_aoi(request)
            aois = self._port.list_aois(p_id)
            return saved_view, aois

        def on_done(_t_id: str, result: tuple) -> None:
            saved_view, aois = result
            if p_id == self._active_project_id:
                self.aois_loaded.emit(aois)

        def on_err(_t_id: str, err: object) -> None:
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def create_aoi(self, name: str, description: str = "", color_hex: str = AOI_DEFAULT) -> None:
        if not self._active_project_id:
            return
        p_id = self._active_project_id
        task_id = f"aoi_create_{uuid.uuid4().hex[:6]}"

        def task():
            self._port.create_aoi(p_id, name, description, color_hex)
            return self._port.list_aois(p_id)

        def on_done(_t_id, aois):
            self.aois_loaded.emit(aois)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def delete_aoi(self, aoi_id: str) -> None:
        if not self._active_project_id:
            return
        p_id = self._active_project_id
        task_id = f"aoi_delete_{uuid.uuid4().hex[:6]}"

        def task():
            self._port.delete_aoi(p_id, aoi_id)
            return self._port.list_aois(p_id)

        def on_done(_t_id, aois):
            self.aois_loaded.emit(aois)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def update_aoi(
        self,
        aoi_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        color_hex: Optional[str] = None,
    ) -> None:
        if not self._active_project_id:
            return
        p_id = self._active_project_id
        task_id = f"aoi_update_{uuid.uuid4().hex[:6]}"

        def task():
            self._port.update_aoi(p_id, aoi_id, name=name, description=description, color_hex=color_hex)
            return self._port.list_aois(p_id)

        def on_done(_t_id, aois):
            self.aois_loaded.emit(aois)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def add_reference(
        self,
        aoi_id: str,
        source_type: str,
        image_bytes: bytes,
        mask_rle: Optional[str] = None,
        *,
        metadata: Optional[dict] = None,
        analysis_source_id: str | None = None,
        source_recording_id: Optional[str] = None,
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
    ) -> None:
        if not self._active_project_id:
            return
        p_id = self._active_project_id
        source_id = self._source_for_recording(
            source_recording_id or self._active_recording_id,
            analysis_source_id,
        )
        task_id = f"aoi_add_ref_{uuid.uuid4().hex[:6]}"

        def task():
            kwargs = {
                "metadata": metadata,
                "analysis_source_id": source_id,
                "source_recording_id": source_recording_id or self._active_recording_id,
                "source_video_sha256": source_video_sha256,
                "transfer_run_id": transfer_run_id,
                "alignment_id": alignment_id,
                "event_projection_id": event_projection_id,
            }
            try:
                self._port.add_reference(
                    p_id,
                    aoi_id,
                    source_type,
                    image_bytes,
                    mask_rle,
                    **kwargs,
                )
            except TypeError as error:
                if source_id != "original_scene":
                    raise
                if not any(
                    marker in str(error)
                    for marker in ("analysis_source_id", "metadata", "positional")
                ):
                    raise
                self._port.add_reference(
                    p_id,
                    aoi_id,
                    source_type,
                    image_bytes,
                    mask_rle,
                )
            return self._port.list_aois(p_id)

        def on_done(_t_id, aois):
            self.aois_loaded.emit(aois)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def load_recording_state(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str | None = None,
    ) -> None:
        source_id = self._source_for_recording(recording_id, analysis_source_id)
        task_id = f"aoi_load_rec_{uuid.uuid4().hex[:6]}"

        def task():
            try:
                anchors = self._port.list_anchors(
                    project_id,
                    recording_id,
                    source_id,
                )
            except TypeError as error:
                if source_id != "original_scene":
                    raise
                if "analysis_source_id" not in str(error) and "positional" not in str(error):
                    raise
                anchors = self._port.list_anchors(project_id, recording_id)
            review = self._port.get_review(project_id, recording_id)
            return anchors, review

        def on_done(_t_id, res):
            anchors, review = res
            self.anchors_loaded.emit(anchors)
            self.review_loaded.emit(review)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def set_anchor(
        self,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        *,
        analysis_source_id: str | None = None,
    ) -> None:
        if not self._active_project_id or not self._active_recording_id:
            return
        source_id = self._source_for_recording(
            self._active_recording_id,
            analysis_source_id,
        )
        p_id = self._active_project_id
        r_id = self._active_recording_id
        task_id = f"aoi_set_anchor_{uuid.uuid4().hex[:6]}"

        def task():
            kwargs = {
                "analysis_source_id": source_id,
                "frame_time_us": int(self._frame_time_us),
            }
            try:
                self._port.set_anchor(p_id, r_id, aoi_id, frame_idx, mask_rle, **kwargs)
            except TypeError as error:
                if "frame_time_us" in str(error):
                    # One release of the port contract did not expose the
                    # optional timestamp.  Retry with the same source pin;
                    # never drop an external source ID during compatibility.
                    kwargs.pop("frame_time_us", None)
                    try:
                        self._port.set_anchor(p_id, r_id, aoi_id, frame_idx, mask_rle, **kwargs)
                    except TypeError as source_error:
                        if source_id != "original_scene" or "analysis_source_id" not in str(source_error):
                            raise
                        self._port.set_anchor(p_id, r_id, aoi_id, frame_idx, mask_rle)
                elif source_id != "original_scene" or "analysis_source_id" not in str(error):
                    raise
                else:
                    kwargs.pop("frame_time_us", None)
                    self._port.set_anchor(p_id, r_id, aoi_id, frame_idx, mask_rle)
            try:
                return self._port.list_anchors(p_id, r_id, source_id)
            except TypeError as error:
                if source_id != "original_scene":
                    raise
                if "positional" not in str(error) and "analysis_source_id" not in str(error):
                    raise
                return self._port.list_anchors(p_id, r_id)

        def on_done(_t_id, anchors):
            self._set_dirty(False)
            self._set_editor_state(
                AoiEditorState.PAUSED if self._frame_rgb is not None else AoiEditorState.IDLE
            )
            self._edit_target = AoiEditTarget.NONE
            self._prompt_points.clear()
            self._prompt_labels.clear()
            self._candidate = None
            self.anchors_loaded.emit(anchors)
            self.candidate_changed.emit(None)
            self.anchor_saved.emit(str(aoi_id))

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def start_tracking(
        self,
        aoi_ids: Sequence[str],
        analysis_source_id: str | None = None,
    ) -> None:
        if not self._active_project_id or not self._active_recording_id:
            return
        p_id = self._active_project_id
        r_id = self._active_recording_id
        source_id = self._source_for_recording(r_id, analysis_source_id)
        task_id = f"aoi_track_{uuid.uuid4().hex[:6]}"

        def task():
            try:
                run = self._port.run_tracking(
                    p_id,
                    r_id,
                    aoi_ids,
                    analysis_source_id=source_id,
                )
            except TypeError as error:
                if source_id != "original_scene" or "analysis_source_id" not in str(error):
                    raise
                run = self._port.run_tracking(p_id, r_id, aoi_ids)
            review = self._port.get_review(p_id, r_id)
            return run, review

        def on_done(_t_id, res):
            run, review = res
            self.tracking_completed.emit(run)
            self.review_loaded.emit(review)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)

    def verify_recording(self) -> None:
        if not self._active_project_id or not self._active_recording_id:
            return
        p_id = self._active_project_id
        r_id = self._active_recording_id
        task_id = f"aoi_verify_{uuid.uuid4().hex[:6]}"

        def task():
            return self._port.verify_recording(p_id, r_id)

        def on_done(_t_id, review):
            self.review_loaded.emit(review)

        def on_err(_t_id, err):
            if isinstance(err, UserError):
                self.error_occurred.emit(err)

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)
