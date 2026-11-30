"""Review batch create, interrupted-batch recovery and execution.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Sequence
from headgaze_v01.application.aoi.models import (
    EffectiveMappingSnapshot,
    ReviewBatch,
    ReviewBatchStatus,
    ReviewDraftStatus,
    ReviewEditDraft,
    ReviewEditType,
    ReviewSourceSnapshot,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.application.aoi.review_revision_parts._types import (
    ReviewBatchExecution,
    ReviewRebuildResult,
    ReviewRevisionCancelled,
    ReviewRevisionConflict,
    ReviewRevisionValidationError,
)


class BatchExecutionMixin:
    """Review batch create, interrupted-batch recovery and execution."""

    def recover_interrupted_batches(
        self,
        project_id: str,
        *,
        recording_id: str | None = None,
    ) -> tuple[ReviewBatch, ...]:
        """Recover Review batches left running by a process restart.

        A batch is marked ``running`` before model work begins.  If the
        process exits after the child version is committed but before the
        batch index is updated, blindly returning the drafts to ``pending``
        would run inference a second time.  Recovery first looks for the
        deterministic per-recording commit idempotency key in the mapping
        graph, marks those items complete, and only returns the remaining
        items to the pending queue.

        The recording manifest is the eligibility boundary.  This keeps
        recovery read-only with respect to ghost/reserved directories and
        avoids recreating review indexes for paths that are not real project
        recordings.
        """
        valid_recordings = set(self._recording_ids_for_project(project_id))
        if not valid_recordings:
            return ()

        recovered: list[ReviewBatch] = []
        for batch in self._version_store.list_review_batches(project_id):
            if batch.status is not ReviewBatchStatus.RUNNING:
                continue
            batch_recordings = tuple(
                recording
                for recording in sorted(batch.recording_parent_versions)
                if recording in valid_recordings
            )
            # A malformed/legacy project-level index must not be partially
            # recovered: doing so could mark the valid subset complete while
            # silently ignoring a recording that is not a real project
            # recording.  Leave the batch untouched for an explicit repair.
            if len(batch_recordings) != len(batch.recording_parent_versions):
                continue
            if recording_id is not None and str(recording_id) not in batch_recordings:
                continue
            if not batch_recordings:
                continue

            committed_version_ids = dict(batch.committed_version_ids)
            item_statuses = dict(batch.item_statuses)
            errors = dict(batch.errors)
            changed = False
            committed_recordings: set[str] = set()

            for current_recording_id in batch_recordings:
                parent_version_id = batch.recording_parent_versions[current_recording_id]
                commit_key = self._review_commit_idempotency_key(batch, current_recording_id)
                version = next(
                    (
                        candidate
                        for candidate in self._version_store.list_versions(
                            project_id,
                            current_recording_id,
                        )
                        if candidate.idempotency_key == commit_key
                        and candidate.parent_version_id == parent_version_id
                    ),
                    None,
                )
                existing_version_id = committed_version_ids.get(current_recording_id)
                if version is None and existing_version_id:
                    existing = self._mapping_versions.get_version(
                        project_id,
                        current_recording_id,
                        existing_version_id,
                    )
                    if (
                        existing is not None
                        and existing.idempotency_key == commit_key
                        and existing.parent_version_id == parent_version_id
                    ):
                        version = existing
                if version is not None:
                    committed_recordings.add(current_recording_id)
                    if committed_version_ids.get(current_recording_id) != version.version_id:
                        committed_version_ids[current_recording_id] = version.version_id
                        changed = True
                    for draft in self.list_drafts(project_id, current_recording_id):
                        if draft.draft_id not in batch.draft_ids:
                            continue
                        if (
                            draft.status is not ReviewDraftStatus.COMPLETED
                            or draft.committed_version_id != version.version_id
                        ):
                            self._version_store.save_review_draft(
                                project_id,
                                current_recording_id,
                                draft.model_copy(
                                    update={
                                        "status": ReviewDraftStatus.COMPLETED,
                                        "committed_version_id": version.version_id,
                                        "error_message": None,
                                        "updated_at_utc": self._now(),
                                    }
                                ),
                            )
                            changed = True
                        item_statuses[draft.draft_id] = ReviewDraftStatus.COMPLETED.value
                else:
                    interruption_message = (
                        "Review batch was interrupted by a process restart; retry is available."
                    )
                    errors[current_recording_id] = interruption_message
                    for draft in self.list_drafts(project_id, current_recording_id):
                        if draft.draft_id not in batch.draft_ids:
                            continue
                        if draft.status is ReviewDraftStatus.RUNNING:
                            self._version_store.save_review_draft(
                                project_id,
                                current_recording_id,
                                draft.model_copy(
                                    update={
                                        "status": ReviewDraftStatus.PENDING,
                                        "error_message": interruption_message,
                                        "updated_at_utc": self._now(),
                                    }
                                ),
                            )
                            changed = True
                            item_statuses[draft.draft_id] = ReviewDraftStatus.PENDING.value
                        elif draft.status in self._UNASSIGNABLE_DRAFT_STATUSES:
                            item_statuses[draft.draft_id] = draft.status.value

            if committed_recordings == set(batch_recordings):
                recovered_status = ReviewBatchStatus.COMPLETED
            else:
                recovered_status = ReviewBatchStatus.INTERRUPTED
            if batch.status is not recovered_status:
                changed = True
            updated = batch.model_copy(
                update={
                    "status": recovered_status,
                    "updated_at_utc": self._now(),
                    "item_statuses": item_statuses,
                    "committed_version_ids": committed_version_ids,
                    "errors": errors,
                }
            )
            if changed:
                # Use a manifest-backed recording as the compatibility index
                # target; never persist a recovery update beneath a ghost path.
                primary_recording_id = batch_recordings[0]
                recovered.append(
                    self._version_store.save_review_batch(
                        project_id,
                        primary_recording_id,
                        updated,
                    )
                )
        return tuple(recovered)

    # ------------------------------------------------------------------
    # Batch persistence and P1 execution
    # ------------------------------------------------------------------
    def create_batch(
        self,
        project_id: str,
        draft_ids: Sequence[str],
        *,
        publish_for_statistics: bool = True,
        idempotency_key: str | None = None,
    ) -> ReviewBatch:
        unique_ids = tuple(dict.fromkeys(str(item).strip() for item in draft_ids if str(item).strip()))
        if not unique_ids:
            raise ReviewRevisionValidationError("review batch requires at least one draft")
        drafts: list[ReviewEditDraft] = []
        for draft_id in unique_ids:
            matches = [
                draft
                for recording_id in self._recording_ids_for_project(project_id)
                for draft in self.list_drafts(project_id, recording_id)
                if draft.draft_id == draft_id
            ]
            if len(matches) != 1:
                raise ReviewRevisionValidationError(f"review draft '{draft_id}' was not found in the project")
            drafts.append(matches[0])
        recording_ids = {draft.recording_id for draft in drafts}
        # Keep the batch boundary defensive even if a legacy/corrupted draft
        # bypassed the normal Pydantic construction path.  A REBUILD without
        # its immutable accepted reference is not executable and must never be
        # frozen into a batch that could later run as if it were a valid edit.
        invalid_rebuilds = [
            draft.draft_id
            for draft in drafts
            if str(
                getattr(draft.operation, "value", draft.operation) or ""
            ).strip().upper() == ReviewEditType.REBUILD.value
            and (draft.reference is None or not str(draft.target_aoi_id or "").strip())
        ]
        if invalid_rebuilds:
            raise ReviewRevisionValidationError(
                "REBUILD draft(s) require an accepted reference and target AOI: "
                + ", ".join(invalid_rebuilds)
            )
        if any(draft.status not in self._UNASSIGNABLE_DRAFT_STATUSES for draft in drafts):
            raise ReviewRevisionConflict("batch contains a draft that is not pending")
        parent_version_ids_by_recording: dict[str, set[str]] = {}
        for draft in drafts:
            parent_version_ids_by_recording.setdefault(draft.recording_id, set()).add(
                draft.parent_version_id
            )
        conflicting_recordings = sorted(
            recording_id
            for recording_id, parent_ids in parent_version_ids_by_recording.items()
            if len(parent_ids) > 1
        )
        if conflicting_recordings:
            raise ReviewRevisionConflict(
                "review batch cannot combine drafts from different parent versions for "
                + ", ".join(conflicting_recordings)
            )
        parent_versions = {
            recording_id: next(iter(parent_ids))
            for recording_id, parent_ids in parent_version_ids_by_recording.items()
        }
        primary_recording_id = sorted(recording_ids)[0]
        key = str(idempotency_key or "").strip()
        if key:
            existing = self._version_store.find_review_batch_by_idempotency_key(
                project_id,
                primary_recording_id,
                key,
            )
            if existing is not None:
                return existing
        batch = ReviewBatch(
            batch_id=f"REVIEW_BATCH_{new_ulid()}",
            project_id=project_id,
            draft_ids=unique_ids,
            recording_parent_versions=parent_versions,
            publish_for_statistics=publish_for_statistics,
            idempotency_key=key,
            item_statuses={draft.draft_id: draft.status.value for draft in drafts},
        )
        # The project index is authoritative for a cross-recording batch;
        # save_review_batch also keeps the primary recording compatibility
        # index populated for older callers.
        return self._version_store.save_review_batch(project_id, primary_recording_id, batch)

    def execute_batch(
        self,
        project_id: str,
        batch_id: str,
        *,
        source: ReviewSourceSnapshot,
        created_by: str | None = None,
        rebuild_executor: Callable[
            [ReviewSourceSnapshot, EffectiveMappingSnapshot, Sequence[ReviewEditDraft]],
            ReviewRebuildResult,
        ] | None = None,
        progress: Callable[[float, int, int, int, ReviewEditDraft], None] | None = None,
        cancellation: object | None = None,
    ) -> ReviewBatchExecution:
        """Execute one recording-scoped batch into an immutable child version.

        ``rebuild_executor`` is deliberately an application boundary: it can
        run model inference, but it cannot commit or mutate the version graph.
        """

        recording_id = source.recording_id
        batch = self._find_batch(project_id, recording_id, batch_id)
        if batch.status is ReviewBatchStatus.COMPLETED:
            version_id = batch.committed_version_ids.get(recording_id)
            return ReviewBatchExecution(
                batch=batch,
                versions=tuple(
                    (
                        self._mapping_versions.get_version(
                            project_id,
                            recording_id,
                            version_id,
                        ),
                    )
                    if version_id
                    else ()
                ),
            )
        if batch.project_id != project_id:
            raise ReviewRevisionValidationError("batch belongs to a different project")
        if recording_id not in batch.recording_parent_versions:
            raise ReviewRevisionValidationError("batch/source recording mismatch")
        # A cross-recording batch is executed once per recording.  A retry for
        # an already committed item is idempotent and must not rerun Cutie or
        # create a second child version.
        committed_version_id = batch.committed_version_ids.get(recording_id)
        if committed_version_id:
            return ReviewBatchExecution(
                batch=batch,
                versions=(
                    self._mapping_versions.get_version(
                        project_id,
                        recording_id,
                        committed_version_id,
                    ),
                ),
            )
        parent_version_id = batch.recording_parent_versions[recording_id]
        current_drafts = {
            draft.draft_id: draft
            for draft in self.list_drafts(project_id, recording_id)
        }
        drafts = [
            current_drafts[draft_id]
            for draft_id in batch.draft_ids
            if draft_id in current_drafts
        ]
        if not drafts:
            raise ReviewRevisionValidationError("batch drafts do not match the source recording")
        branch_ids = {draft.branch_id for draft in drafts}
        if len(branch_ids) != 1:
            raise ReviewRevisionValidationError("P1 batch drafts must target one branch")
        if any(draft.parent_version_id != parent_version_id for draft in drafts):
            raise ReviewRevisionConflict("batch drafts do not share the frozen parent version")
        self._validate_parent(source, next(iter(branch_ids)), parent_version_id)
        if any(
            draft.operation is ReviewEditType.REBUILD
            for draft in drafts
        ) and rebuild_executor is None:
            raise ReviewRevisionValidationError(
                "REBUILD batch requires an available Review propagation executor"
            )
        if any(draft.status not in self._UNASSIGNABLE_DRAFT_STATUSES for draft in drafts):
            raise ReviewRevisionConflict("batch contains a draft that is not executable")

        self._check_cancelled(cancellation)

        running = batch.model_copy(
            update={
                "status": ReviewBatchStatus.RUNNING,
                "updated_at_utc": self._now(),
                "item_statuses": {
                    **batch.item_statuses,
                    **{draft.draft_id: ReviewDraftStatus.RUNNING.value for draft in drafts},
                },
            }
        )
        self._version_store.save_review_batch(project_id, recording_id, running)
        for draft in drafts:
            self._version_store.save_review_draft(
                project_id,
                recording_id,
                draft.model_copy(update={"status": ReviewDraftStatus.RUNNING, "updated_at_utc": self._now()}),
            )

        staging_path = self._store.staging_job_path(
            project_id,
            f"aoi_review_{batch.batch_id}_{recording_id}",
        )
        try:
            if any(draft.operation is ReviewEditType.REBUILD for draft in drafts):
                parent = self.get_effective_snapshot(source, version_id=parent_version_id)
                rebuild_result = rebuild_executor(source, parent, drafts)
                if not isinstance(rebuild_result, ReviewRebuildResult):
                    raise TypeError(
                        "Review rebuild executor must return ReviewRebuildResult"
                    )
                self._write_review_stage(
                    source,
                    parent_version_id,
                    drafts,
                    staging_path,
                    batch,
                    masks=rebuild_result.masks,
                    track_states=rebuild_result.track_states,
                )
            else:
                if progress is not None:
                    for draft in drafts:
                        progress(
                            1.0,
                            draft.selection.ranges[-1][1],
                            draft.selection.ranges[0][0],
                            draft.selection.ranges[-1][1],
                            draft,
                        )
                self._write_unassign_stage(
                    source,
                    parent_version_id,
                    drafts,
                    staging_path,
                    batch,
                )
            # Cancellation is honoured up to the commit boundary.  Once the
            # version service returns, the child and branch head are durable
            # and must never be relabelled as cancelled.
            self._check_cancelled(cancellation)
            version = self._mapping_versions.commit_recomputed_version(
                project_id,
                recording_id,
                drafts[0].branch_id,
                parent_version_id,
                staging_path,
                created_by=created_by,
                idempotency_key=self._review_commit_idempotency_key(batch, recording_id),
                source_bundle_hash=source.source_bundle_hash,
                operation_manifest_ref=self._DELTA_FILENAME,
                analysis_source_id=source.analysis_source_id,
                analysis_source_kind=source.analysis_source_kind,
                source_video_sha256=source.video_sha256,
                transfer_run_id=source.transfer_run_id or None,
                alignment_id=source.alignment_id or None,
                event_projection_id=source.event_projection_id or None,
            )
            # Once commit_recomputed_version returns, the child artifact and
            # branch head are durable. A cancellation arriving at that point
            # must not relabel a successfully committed version as cancelled.
        except Exception as error:
            if isinstance(error, ReviewRevisionCancelled) or self._cancel_requested(cancellation):
                cancelled_batch = running.model_copy(
                    update={
                        "status": ReviewBatchStatus.CANCELLED,
                        "updated_at_utc": self._now(),
                        "errors": {**running.errors, recording_id: str(error)},
                        "item_statuses": {
                            **running.item_statuses,
                            **{
                                draft.draft_id: ReviewDraftStatus.CANCELLED.value
                                for draft in drafts
                            },
                        },
                    }
                )
                self._version_store.save_review_batch(project_id, recording_id, cancelled_batch)
                for draft in drafts:
                    self._version_store.save_review_draft(
                        project_id,
                        recording_id,
                        draft.model_copy(
                            update={
                                # Keep the draft executable for a later retry;
                                # the batch/item status still records that this
                                # attempt was cancelled and error_message keeps
                                # the diagnostic visible to the UI.
                                "status": ReviewDraftStatus.PENDING,
                                "updated_at_utc": self._now(),
                                "error_message": str(error),
                            }
                        ),
                    )
                raise
            item_statuses = {
                **running.item_statuses,
                **{draft.draft_id: ReviewDraftStatus.FAILED.value for draft in drafts},
            }
            completed_recordings = set(running.committed_version_ids)
            batch_status = (
                ReviewBatchStatus.PARTIAL
                if completed_recordings
                else ReviewBatchStatus.FAILED
            )
            failed_batch = running.model_copy(
                update={
                    "status": batch_status,
                    "updated_at_utc": self._now(),
                    "errors": {**running.errors, recording_id: str(error)},
                    "item_statuses": item_statuses,
                }
            )
            self._version_store.save_review_batch(project_id, recording_id, failed_batch)
            for draft in drafts:
                self._version_store.save_review_draft(
                    project_id,
                    recording_id,
                    draft.model_copy(
                        update={
                            # Failed model/IO work does not mutate the mapping
                            # graph. Leave the intent pending so a later retry
                            # can create a fresh batch.
                            "status": ReviewDraftStatus.PENDING,
                            "updated_at_utc": self._now(),
                            "error_message": str(error),
                        }
                    ),
                )
            raise

        if batch.publish_for_statistics:
            version = self._mapping_versions.approve_version(project_id, recording_id, version.version_id)
        completed_drafts = []
        for draft in drafts:
            completed_drafts.append(
                self._version_store.save_review_draft(
                    project_id,
                    recording_id,
                    draft.model_copy(
                        update={
                            "status": ReviewDraftStatus.COMPLETED,
                            "updated_at_utc": self._now(),
                            "committed_version_id": version.version_id,
                        }
                    ),
                )
            )
        item_statuses = {
            **running.item_statuses,
            **{draft.draft_id: ReviewDraftStatus.COMPLETED.value for draft in completed_drafts},
        }
        committed_version_ids = {
            **running.committed_version_ids,
            recording_id: version.version_id,
        }
        all_items_completed = all(
            item_statuses.get(draft_id) == ReviewDraftStatus.COMPLETED.value
            for draft_id in batch.draft_ids
        )
        completed = running.model_copy(
            update={
                "status": (
                    ReviewBatchStatus.COMPLETED
                    if all_items_completed
                    else ReviewBatchStatus.PARTIAL
                ),
                "updated_at_utc": self._now(),
                "committed_version_ids": committed_version_ids,
                "item_statuses": item_statuses,
            }
        )
        completed = self._version_store.save_review_batch(project_id, recording_id, completed)
        self.invalidate_effective_cache(project_id, recording_id, version_id=version.version_id)
        return ReviewBatchExecution(batch=completed, versions=(version,))

    def _execute_staged_fixation_decisions(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        head_version_id: str,
        operator: str | None,
    ) -> str:
        """Execute every staged fixation decision and return the final head.

        The whole staged review becomes exactly one immutable child version
        per ``(parent_version_id, branch_id)`` group (normally one group).
        Each group reuses the ordinary batch pipeline — frozen parent, CAS
        head check, immutable delta, effective artifacts — so the published
        child stays auditable like any other Review version.  Object-level
        drafts are not touched here; they still block the publish.
        """
        staged = self._staged_fixation_decision_drafts(source)
        if not staged:
            return head_version_id
        groups: dict[tuple[str, str], list[ReviewEditDraft]] = {}
        for draft in staged:
            groups.setdefault(
                (draft.parent_version_id, draft.branch_id), []
            ).append(draft)
        for (parent_version_id, draft_branch_id), drafts in sorted(
            groups.items()
        ):
            draft_ids = tuple(draft.draft_id for draft in drafts)
            batch = self.create_batch(
                source.project_id,
                draft_ids,
                publish_for_statistics=False,
                idempotency_key=(
                    f"review-fixation-publish:{source.recording_id}:"
                    f"{parent_version_id}:{draft_branch_id}:"
                    f"{','.join(sorted(draft_ids))}"
                ),
            )
            self.execute_batch(
                source.project_id,
                batch.batch_id,
                source=source,
                created_by=operator,
            )
        branch = self._mapping_versions.get_branch(
            source.project_id, source.recording_id, branch_id
        )
        return branch.head_version_id

    @staticmethod
    def _cancel_requested(cancellation: object | None) -> bool:
        if cancellation is None:
            return False
        checker = getattr(cancellation, "is_cancel_requested", None)
        if callable(checker):
            return bool(checker())
        legacy_checker = getattr(cancellation, "is_cancelled", None)
        return bool(legacy_checker()) if callable(legacy_checker) else False
