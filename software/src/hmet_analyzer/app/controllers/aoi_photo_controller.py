"""Controller for the Add Photo AOI multi-photo editing session.

Owns one ``PhotoEditSession`` and drives SAM segmentation through the
existing ``AOIPort.segment_frame`` entry.  Every background task binds the
quadruple ``(draft_id, reference_draft_id, image_sha256, revision)`` and a
prompt snapshot; late results that no longer match the live session are
dropped instead of overwriting a newer edit state (快速切图无 mask 串图).

Photo saves use an immutable, idempotent request snapshot and run through the
existing task runner so decoding, segmentation, and Library persistence do
not block the UI thread.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from PySide6.QtCore import QObject, QTimer, Signal
import numpy as np

from hmet_analyzer.application.aoi_photo_models import (
    PhotoCandidate,
    PhotoEditSession,
    PhotoMatchMode,
    PhotoPoint,
    PhotoReferenceDraft,
    PhotoReferenceState,
    PhotoSessionState,
    load_checkpoint,
    list_checkpoints,
    default_match_mode,
    match_mode_rules,
    PHOTO_YOLO_AVAILABLE,
    new_draft_id,
    new_reference_draft_id,
    save_checkpoint,
    save_checkpoint_payload,
    delete_checkpoint,
)
from hmet_analyzer.application.aoi_photo_service import (
    PhotoDecodeError,
    decode_photo_file,
    file_sha256,
    validate_confirmed_mask,
)
from headgaze_v01.api.aoi_assets import decode_rle_mask
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.dto.aoi import (
    AoiPhotoReferenceInput,
    AoiPhotoSaveRequest,
)
from hmet_analyzer.application.ports.aoi_port import AOIPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.app.workers.task_runner import TaskRunner
from hmet_analyzer.app.theme.palette import AOI_DEFAULT
from PySide6.QtCore import QCoreApplication


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_signature(path: str) -> tuple[int, int, int]:
    stat = os.stat(path)
    return int(stat.st_size), int(stat.st_mtime_ns), int(stat.st_ctime_ns)


class AoiPhotoController(QObject):
    """Session owner for the photo AOI editor; SAM runs on the TaskRunner."""

    #: draft_id, session_state (PhotoSessionState value)
    session_state_changed = Signal(str, str)
    #: reference_draft_id, state (PhotoReferenceState value), error text
    photo_state_changed = Signal(str, str, str)
    #: reference_draft_id, candidate payload dict | None, points list
    candidate_changed = Signal(str, object, object)
    #: decoded photo list (list[PhotoReferenceDraft]) and decode failures
    photos_loaded = Signal(object, object)
    #: matching recoverable draft: path, AOI name, photo count
    draft_recovery_available = Signal(str, str, int)
    draft_recovery_scan_completed = Signal(object)
    #: restore completed with draft id
    draft_restored = Signal(str)
    #: atomic checkpoint completed: draft id, path
    checkpoint_saved = Signal(str, str, str)
    #: checkpoint draft id — explicit discard completed after all queued writes.
    checkpoint_discarded = Signal(str)
    #: confirmed_count, total_count
    confirm_progress_changed = Signal(int, int)
    #: reference_draft_id, warning text (multi-fragment etc.)
    mask_warning = Signal(str, str)
    #: mask confirmed — reference_draft_id, mask payload dict
    photo_confirmed = Signal(str, object)
    #: match mode (PhotoMatchMode value), primary_reference_id
    match_mode_changed = Signal(str, str)
    error_occurred = Signal(object)  # UserError
    #: draft id, committed AOI definition, stable operation id
    photo_aoi_saved = Signal(str, object, str)
    #: draft id and cleanup message; emitted separately after a committed save
    checkpoint_cleanup_failed = Signal(str, str)

    def __init__(
        self,
        port: AOIPort,
        task_runner: TaskRunner,
        parent: Optional[QObject] = None,
        *,
        cancellation_factory: Optional[Callable[[], CancellationPort]] = None,
        draft_directory: Optional[Callable[[], str]] = None,
    ) -> None:
        super().__init__(parent)
        self._port = port
        self._task_runner = task_runner
        self._cancellation_factory = cancellation_factory or _EventCancellation
        self._draft_directory = draft_directory
        self._session: Optional[PhotoEditSession] = None
        self._session_generation = 0
        self._save_task_id: Optional[str] = None
        self._save_draft_id: Optional[str] = None
        self._committed_drafts: set[str] = set()
        self._decode_task_id: Optional[str] = None
        self._decode_cancellation: Optional[CancellationPort] = None
        self._restore_task_id: Optional[str] = None
        self._recovery_task_id: Optional[str] = None
        # Per-photo in-flight SAM task bookkeeping.
        self._segmentation: dict[str, dict[str, Any]] = {}
        self._segmentation_pending: set[str] = set()
        self._validation_tasks: dict[str, dict[str, Any]] = {}
        self._checkpoint_writes: dict[str, str] = {}
        # Keep the last immutable snapshot and destination while an earlier
        # atomic write is running. The session may be closed before this is
        # flushed (explicit “keep draft and close”).
        self._checkpoint_pending: dict[str, tuple[dict[str, Any], Path, str]] = {}
        # A later debounced snapshot may replace a pending payload, but an
        # explicit close must still learn when the newest queued snapshot has
        # finished. Keep that completion token separately from the latest
        # payload token.
        self._checkpoint_waiters: dict[str, set[str]] = {}
        self._checkpoint_deletions: dict[str, Path] = {}
        self._checkpoint_timer = QTimer(self)
        self._checkpoint_timer.setSingleShot(True)
        self._checkpoint_timer.setInterval(250)
        self._checkpoint_timer.timeout.connect(self._write_pending_checkpoint)

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------

    @property
    def session(self) -> Optional[PhotoEditSession]:
        return self._session

    def start_session(
        self,
        *,
        project_id: str,
        analysis_source_id: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        name: str,
        description: str = "",
        color_hex: str = AOI_DEFAULT,
        photo_paths: Sequence[str] = (),
    ) -> str:
        """Create a session and decode the photos in the background."""
        if self._save_task_id is not None:
            raise UserError(
                code="PHOTO_SAVE_IN_PROGRESS",
                title=self.tr("Photo AOI is being saved"),
                message=self.tr("Wait for the current AOI library save to finish before starting another photo session."),
                retryable=True,
            )
        if self._session is not None and self._draft_directory is not None:
            self.request_draft_checkpoint()
        if self._session is not None or not self._all_tasks_idle():
            self.close_session()
        self._session_generation += 1
        session = PhotoEditSession(
            draft_id=new_draft_id(),
            project_id=project_id,
            analysis_source_id=analysis_source_id,
            scope_mode=scope_mode,
            recording_ids=tuple(str(item) for item in recording_ids),
            canonical_recording_id=str(canonical_recording_id),
            name=name,
            description=description,
            color_hex=color_hex,
            created_utc=_utc_now(),
            updated_utc=_utc_now(),
        )
        self._session = session
        self._set_session_state(PhotoSessionState.EDITING if photo_paths else PhotoSessionState.DEFINING)
        if photo_paths:
            self._submit_decode(tuple(str(item) for item in photo_paths))
        return session.draft_id

    def close_session(self) -> None:
        """Cancel all in-flight work; the draft checkpoint stays on disk."""
        # The Library transaction is atomic but cannot be rolled back by the
        # UI. Keep its immutable snapshot and session alive until its terminal
        # callback tells us whether it committed.
        if self._save_task_id is not None:
            return
        self._checkpoint_timer.stop()
        self._session_generation += 1
        if self._decode_cancellation is not None:
            self._decode_cancellation.request_cancel()
        self._decode_task_id = None
        self._decode_cancellation = None
        self._restore_task_id = None
        self._recovery_task_id = None
        for entry in list(self._segmentation.values()):
            handle = entry.get("handle")
            if handle is not None:
                handle.cancel()
        for entry in list(self._validation_tasks.values()):
            handle = entry.get("handle")
            if handle is not None:
                handle.cancel()
        self._segmentation.clear()
        self._segmentation_pending.clear()
        self._validation_tasks.clear()
        self._session = None

    def request_draft_checkpoint(self, *, require_completion: bool = False) -> Optional[str]:
        """Capture the current metadata snapshot and write it off the UI thread."""
        session = self._session
        if (
            session is None
            or self._draft_directory is None
            or session.draft_id in self._committed_drafts
            or self._save_task_id is not None
        ):
            return None
        session.updated_utc = _utc_now()
        payload = session.to_json()
        try:
            target = Path(self._draft_directory())
        except Exception as error:
            self.error_occurred.emit(UserError(
                code="PHOTO_CHECKPOINT_FAILED",
                title=self.tr("Saving the photo draft failed"),
                message=str(error),
                retryable=True,
            ))
            return None
        self._checkpoint_timer.stop()
        request_token = uuid.uuid4().hex
        if require_completion:
            self._checkpoint_waiters.setdefault(session.draft_id, set()).add(request_token)
        self._submit_checkpoint(session.draft_id, payload, target, request_token)
        return request_token

    def schedule_draft_checkpoint(self) -> None:
        """Debounce a background checkpoint after a meaningful draft edit."""
        if (
            self._session is not None
            and self._session.draft_id not in self._committed_drafts
            and self._save_task_id is None
            and self._draft_directory is not None
        ):
            self._checkpoint_timer.start()

    def _write_pending_checkpoint(self) -> None:
        self.request_draft_checkpoint()

    def _submit_checkpoint(
        self, draft_id: str, payload: dict[str, Any], target: Path, request_token: str
    ) -> None:
        if draft_id in self._checkpoint_writes:
            self._checkpoint_pending[draft_id] = (payload, target, request_token)
            return
        task_id = f"photo_checkpoint_{draft_id}_{uuid.uuid4().hex[:6]}"
        self._checkpoint_writes[draft_id] = task_id

        def on_done(_task_id, path):
            if self._checkpoint_writes.get(draft_id) != _task_id:
                return
            self._checkpoint_writes.pop(draft_id, None)
            if draft_id not in self._checkpoint_pending and draft_id not in self._checkpoint_deletions:
                self.checkpoint_saved.emit(draft_id, str(path), request_token)
                waiter_tokens = self._checkpoint_waiters.pop(draft_id, set())
                for waiter_token in waiter_tokens - {request_token}:
                    self.checkpoint_saved.emit(draft_id, str(path), waiter_token)
            self._finish_checkpoint_round(draft_id)

        def on_err(_task_id, error):
            if self._checkpoint_writes.get(draft_id) != _task_id:
                return
            self._checkpoint_writes.pop(draft_id, None)
            if draft_id not in self._checkpoint_pending and draft_id not in self._checkpoint_deletions:
                self._checkpoint_waiters.pop(draft_id, None)
                self.error_occurred.emit(UserError(
                    code="PHOTO_CHECKPOINT_FAILED",
                    title=self.tr("Saving the photo draft failed"),
                    message=str(error),
                    retryable=True,
                ))
            self._finish_checkpoint_round(draft_id)

        self._task_runner.submit(
            lambda: save_checkpoint_payload(payload, target),
            task_id=task_id,
            on_succeeded=on_done,
            on_failed=on_err,
        )

    def _finish_checkpoint_round(self, draft_id: str) -> None:
        deletion = self._checkpoint_deletions.pop(draft_id, None)
        if deletion is not None:
            self._checkpoint_pending.pop(draft_id, None)
            self._checkpoint_waiters.pop(draft_id, None)
            self._submit_checkpoint_delete(draft_id, deletion)
            return
        pending = self._checkpoint_pending.pop(draft_id, None)
        if pending is not None:
            payload, target, request_token = pending
            self._submit_checkpoint(draft_id, payload, target, request_token)

    def discard_draft_checkpoint(self) -> Optional[str]:
        """Delete only this session's draft after earlier queued writes finish."""
        session = self._session
        if session is None or self._draft_directory is None or self._save_task_id is not None:
            return None
        self._checkpoint_timer.stop()
        draft_id = session.draft_id
        try:
            path = Path(self._draft_directory()) / f"{draft_id}.json"
        except Exception as error:
            if draft_id in self._committed_drafts:
                self.checkpoint_cleanup_failed.emit(draft_id, str(error))
                return None
            self.error_occurred.emit(UserError(
                code="PHOTO_CHECKPOINT_DELETE_FAILED",
                title=self.tr("Deleting the photo draft failed"),
                message=str(error),
                retryable=True,
            ))
            return None
        self._checkpoint_pending.pop(draft_id, None)
        self._checkpoint_waiters.pop(draft_id, None)
        self._checkpoint_deletions[draft_id] = path
        if draft_id not in self._checkpoint_writes:
            self._finish_checkpoint_round(draft_id)
        return draft_id

    def _submit_checkpoint_delete(self, draft_id: str, path: Path) -> None:
        task_id = f"photo_checkpoint_delete_{draft_id}_{uuid.uuid4().hex[:6]}"
        self._checkpoint_writes[draft_id] = task_id

        def on_done(_task_id, _result):
            if self._checkpoint_writes.get(draft_id) != _task_id:
                return
            self._checkpoint_writes.pop(draft_id, None)
            self.checkpoint_discarded.emit(draft_id)

        def on_err(_task_id, error):
            if self._checkpoint_writes.get(draft_id) != _task_id:
                return
            self._checkpoint_writes.pop(draft_id, None)
            if draft_id in self._committed_drafts:
                self.checkpoint_cleanup_failed.emit(draft_id, str(error))
                return
            self.error_occurred.emit(UserError(
                code="PHOTO_CHECKPOINT_DELETE_FAILED",
                title=self.tr("Deleting the photo draft failed"),
                message=str(error),
                retryable=True,
            ))

        self._task_runner.submit(
            lambda: delete_checkpoint(path),
            task_id=task_id,
            on_succeeded=on_done,
            on_failed=on_err,
        )

    def find_recovery_draft(
        self,
        *,
        project_id: str,
        analysis_source_id: str,
        canonical_recording_id: str,
        available_recording_ids: Sequence[str] = (),
    ) -> Optional[str]:
        """Search checkpoints asynchronously for a strict context match."""
        if self._draft_directory is None:
            return None
        task_id = f"photo_recovery_scan_{uuid.uuid4().hex[:6]}"
        self._recovery_task_id = task_id
        expected_available = {str(item) for item in available_recording_ids}
        directory = Path(self._draft_directory())

        def task():
            matches = []
            for path in list_checkpoints(directory):
                try:
                    session = load_checkpoint(path)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                if (
                    session.project_id != str(project_id)
                    or session.analysis_source_id != str(analysis_source_id)
                    or session.canonical_recording_id != str(canonical_recording_id)
                    or (
                        expected_available
                        and not set(session.recording_ids).issubset(expected_available)
                    )
                    or not session.photos
                ):
                    continue
                matches.append((path.stat().st_mtime_ns, path, session.name, len(session.photos)))
            if not matches:
                return None
            _mtime, path, name, photo_count = max(matches, key=lambda item: item[0])
            return str(path), name, photo_count

        def on_done(_task_id, result):
            if _task_id != self._recovery_task_id:
                return
            self._recovery_task_id = None
            self.draft_recovery_scan_completed.emit(result)
            if result is not None:
                self.draft_recovery_available.emit(*result)

        def on_err(_task_id, error):
            if _task_id == self._recovery_task_id:
                self._recovery_task_id = None
                self.draft_recovery_scan_completed.emit(None)
                self.error_occurred.emit(UserError(
                    code="PHOTO_RECOVERY_SCAN_FAILED",
                    title=self.tr("Checking the photo draft failed"),
                    message=str(error),
                    retryable=True,
                ))

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)
        return task_id

    def restore_draft(
        self, checkpoint_path: str, *, expected_context: Optional[dict[str, Any]] = None
    ) -> Optional[str]:
        """Restore a draft only when project/source/recording context matches."""
        if self._save_task_id is not None:
            return None
        if self._session is not None or not self._all_tasks_idle():
            self.close_session()
        self._session_generation += 1
        generation = self._session_generation
        task_id = f"photo_restore_{uuid.uuid4().hex[:6]}"
        self._restore_task_id = task_id

        expected = dict(expected_context or {})

        def task():
            session = load_checkpoint(checkpoint_path)
            self._validate_restore_context(session, expected)
            failures: list[tuple[str, str]] = []
            for photo in session.photos:
                photo.image = None
                try:
                    before = _file_signature(photo.source_path)
                    sha = file_sha256(photo.source_path)
                    if sha != photo.source_sha256:
                        raise PhotoDecodeError(photo.original_file_name, self.tr("The source file content changed. Edit this photo again."))
                    image = decode_photo_file(photo.source_path)
                    after = _file_signature(photo.source_path)
                    sha_after = file_sha256(photo.source_path)
                    if before != after or sha_after != sha:
                        raise PhotoDecodeError(photo.original_file_name, self.tr("The source file changed while it was being read. Import this photo again."))
                    height, width = image.shape[:2]
                    if width != photo.width_px or height != photo.height_px:
                        raise PhotoDecodeError(
                            photo.original_file_name,
                            self.tr("The normalized image size does not match the draft record. Import this photo again."),
                        )
                    photo.image = image
                except PhotoDecodeError as error:
                    photo.state = PhotoReferenceState.FAILED
                    photo.error = error.reason
                    photo.candidate = None
                    photo.confirmed_mask_rle = None
                    photo.confirmed_points = ()
                    photo.confirmed_model = ""
                    photo.points = []
                    failures.append((photo.original_file_name, photo.error))
                    continue
                except OSError:
                    photo.state = PhotoReferenceState.FAILED
                    photo.error = self.tr("The source file does not exist or was deleted. Import this photo again.")
                    photo.candidate = None
                    photo.confirmed_mask_rle = None
                    photo.confirmed_points = ()
                    photo.confirmed_model = ""
                    photo.points = []
                    failures.append((photo.original_file_name, photo.error))
                    continue
                # A segmentation candidate cannot survive process restart.
                # Verify any previously confirmed mask against decoded source
                # dimensions and its actual pixels before trusting checkpoint
                # metadata.
                was_confirmed = photo.state is PhotoReferenceState.CONFIRMED
                photo.candidate = None
                if photo.confirmed_mask_rle:
                    try:
                        mask = decode_rle_mask(
                            photo.confirmed_mask_rle, photo.width_px, photo.height_px
                        )
                        actual_area = int(mask.sum())
                        restored_candidate = PhotoCandidate(
                            mask_rle=photo.confirmed_mask_rle,
                            mask_width=photo.width_px,
                            mask_height=photo.height_px,
                            area=actual_area,
                            model_name="checkpoint",
                        )
                        validation = validate_confirmed_mask(
                            restored_candidate, photo.width_px, photo.height_px
                        )
                        if not validation.ok:
                            raise ValueError(validation.error)
                    except (TypeError, ValueError) as error:
                        photo.confirmed_mask_rle = None
                        photo.confirmed_points = ()
                        photo.confirmed_model = ""
                        photo.state = PhotoReferenceState.FAILED
                        photo.recovered_confirmed_mask_invalid = True
                        photo.error = self.tr("The confirmed mask draft is corrupt; re-segmentation is required: {error}").format(error=error)
                        failures.append((photo.original_file_name, photo.error))
                        continue
                if was_confirmed and photo.confirmed_mask_rle:
                    photo.state = PhotoReferenceState.CONFIRMED
                    photo.recovered_confirmed_mask_invalid = False
                elif photo.points:
                    photo.state = PhotoReferenceState.DIRTY
                else:
                    photo.state = (
                        PhotoReferenceState.CONFIRMED
                        if photo.confirmed_mask_rle
                        else PhotoReferenceState.UNEDITED
                    )
                photo.error = None
            return session, failures

        def on_done(_task_id, result):
            if _task_id != self._restore_task_id or generation != self._session_generation:
                return
            self._restore_task_id = None
            session, failures = result
            self._session = session
            session.state = (
                PhotoSessionState.ALL_CONFIRMED
                if session.all_confirmed()
                else PhotoSessionState.EDITING
            )
            self._set_session_state(session.state)
            self.photos_loaded.emit(list(session.photos), list(failures))
            self.draft_restored.emit(session.draft_id)
            self._refresh_confirm_progress()
            self.schedule_draft_checkpoint()

        def on_err(_task_id, error):
            if _task_id != self._restore_task_id or generation != self._session_generation:
                return
            self._restore_task_id = None
            self.error_occurred.emit(UserError(
                code="PHOTO_DRAFT_RESTORE_FAILED",
                title=self.tr("Restoring the photo draft failed"),
                message=str(error),
                retryable=True,
            ))

        self._task_runner.submit(task, task_id=task_id, on_succeeded=on_done, on_failed=on_err)
        return task_id

    @staticmethod
    def _validate_restore_context(session: PhotoEditSession, expected: dict[str, Any]) -> None:
        for field in ("project_id", "analysis_source_id", "canonical_recording_id"):
            if field in expected and str(getattr(session, field)) != str(expected[field]):
                raise ValueError(QCoreApplication.translate("AoiPhotoController", "The {field} of the photo draft does not match the current project context.").format(field=field))
        if "recording_ids" in expected:
            if tuple(str(value) for value in session.recording_ids) != tuple(
                str(value) for value in expected["recording_ids"]
            ):
                raise ValueError(QCoreApplication.translate("AoiPhotoController", "The recording scope of the photo draft does not match the current selection."))
        if "available_recording_ids" in expected:
            available = {str(value) for value in expected["available_recording_ids"]}
            if not set(session.recording_ids).issubset(available):
                raise ValueError(QCoreApplication.translate("AoiPhotoController", "The photo draft contains recordings that are not available in the current project."))

    def update_session_metadata(
        self,
        *,
        scope_mode: str,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        name: str,
        description: str,
        color_hex: str,
    ) -> None:
        session = self._session
        if session is None or not self._session_is_editable(session):
            return
        next_values = (
            str(scope_mode),
            tuple(str(item) for item in recording_ids),
            str(canonical_recording_id),
            str(name),
            str(description),
            str(color_hex),
        )
        current_values = (
            session.scope_mode,
            session.recording_ids,
            session.canonical_recording_id,
            session.name,
            session.description,
            session.color_hex,
        )
        if next_values == current_values:
            return
        (
            session.scope_mode,
            session.recording_ids,
            session.canonical_recording_id,
            session.name,
            session.description,
            session.color_hex,
        ) = next_values
        session.updated_utc = _utc_now()
        self.schedule_draft_checkpoint()

    # ------------------------------------------------------------------
    # Photo decode
    # ------------------------------------------------------------------

    def _submit_decode(self, paths: Sequence[str]) -> None:
        if self._decode_task_id is not None:
            self._decode_cancellation.request_cancel() if self._decode_cancellation else None
        task_id = f"photo_decode_{uuid.uuid4().hex[:6]}"
        generation = self._session_generation
        cancellation = self._cancellation_factory()
        self._decode_task_id = task_id
        self._decode_cancellation = cancellation

        def task():
            photos: list[PhotoReferenceDraft] = []
            failures: list[tuple[str, str]] = []
            seen_sha: dict[str, str] = {}
            for path in paths:
                if cancellation.is_cancel_requested():
                    return None
                name = path.replace("\\", "/").rsplit("/", 1)[-1]
                try:
                    before = _file_signature(path)
                    sha = file_sha256(path)
                    if cancellation.is_cancel_requested():
                        return None
                except OSError:
                    failures.append((name, self.tr("The source file does not exist or was deleted.")))
                    continue
                if sha in seen_sha:
                    failures.append((name, self.tr("Duplicate of {value}; skipped.").format(value=seen_sha[sha])))
                    continue
                try:
                    image = decode_photo_file(path)
                    if cancellation.is_cancel_requested():
                        return None
                    after = _file_signature(path)
                    sha_after = file_sha256(path)
                    if before != after or sha_after != sha:
                        raise PhotoDecodeError(name, self.tr("The source file changed while it was being read. Import this photo again."))
                except PhotoDecodeError as error:
                    failures.append((name, error.reason))
                    continue
                except OSError:
                    failures.append((name, self.tr("The source file was deleted or replaced while it was being read. Import it again.")))
                    continue
                seen_sha[sha] = name
                height, width = image.shape[:2]
                photos.append(
                    PhotoReferenceDraft(
                        reference_draft_id=new_reference_draft_id(),
                        original_file_name=name,
                        source_path=str(path),
                        source_sha256=sha,
                        width_px=int(width),
                        height_px=int(height),
                        image=image,
                    )
                )
            return photos, failures

        def on_done(_task_id, result):
            if (
                _task_id != self._decode_task_id
                or generation != self._session_generation
                or result is None
            ):
                return
            self._decode_task_id = None
            self._decode_cancellation = None
            session = self._session
            if session is None:
                return
            photos, failures = result
            session.photos = photos
            session.active_reference_id = photos[0].reference_draft_id if photos else None
            if photos and session.state is PhotoSessionState.DEFINING:
                self._set_session_state(PhotoSessionState.EDITING)
            self.photos_loaded.emit(list(photos), list(failures))
            self._refresh_confirm_progress()
            self.schedule_draft_checkpoint()

        def on_err(_task_id, err):
            if _task_id != self._decode_task_id or generation != self._session_generation:
                return
            self._decode_task_id = None
            self._decode_cancellation = None
            self.error_occurred.emit(UserError(
                code="PHOTO_DECODE_FAILED",
                title=self.tr("Reading the reference image failed"),
                message=str(err),
                retryable=True,
            ))

        self._task_runner.submit(
            task, task_id=task_id, cancellation=cancellation,
            on_succeeded=on_done, on_failed=on_err,
        )

    # ------------------------------------------------------------------
    # Editing operations
    # ------------------------------------------------------------------

    def select_reference(self, reference_id: str) -> None:
        session = self._require_editable_session()
        if session is None:
            return
        photo = session.photo(reference_id)
        if photo is None:
            return
        session.active_reference_id = reference_id
        self._emit_photo_state(photo)
        self.schedule_draft_checkpoint()

    def add_positive_point(self, reference_id: str, x_px: float, y_px: float) -> None:
        self.add_point(reference_id, x_px, y_px, label=1)

    def add_negative_point(self, reference_id: str, x_px: float, y_px: float) -> None:
        self.add_point(reference_id, x_px, y_px, label=0)

    def add_point(self, reference_id: str, x_px: float, y_px: float, *, label: int) -> None:
        if int(label) not in (0, 1):
            raise ValueError(self.tr("Photo prompt labels must be 0 (negative) or 1 (positive)."))
        session = self._require_editable_session()
        if session is None:
            return
        photo = session.photo(reference_id)
        if photo is None or photo.image is None:
            return
        if not (0 <= float(x_px) < photo.width_px and 0 <= float(y_px) < photo.height_px):
            return
        self._cancel_validation(reference_id)
        photo.points.append(PhotoPoint(x_px=float(x_px), y_px=float(y_px), label=int(label)))
        photo.revision += 1
        photo.candidate = None
        photo.state = PhotoReferenceState.DIRTY
        photo.error = None
        if session.state is PhotoSessionState.ALL_CONFIRMED:
            self._set_session_state(PhotoSessionState.EDITING)
        self._emit_photo_state(photo)
        self._refresh_confirm_progress()
        self._submit_segmentation(photo)
        self.schedule_draft_checkpoint()

    def reset_points(self, reference_id: str) -> None:
        """Clear prompt points + candidate; the last confirmed mask survives."""
        session = self._require_editable_session()
        if session is None:
            return
        photo = session.photo(reference_id)
        if photo is None:
            return
        self._cancel_validation(reference_id)
        if photo.state is PhotoReferenceState.FAILED and photo.recovered_confirmed_mask_invalid:
            photo.revision += 1
            photo.points = []
            photo.candidate = None
            photo.confirmed_mask_rle = None
            photo.confirmed_points = ()
            photo.confirmed_model = ""
            self._invalidate_segmentation(reference_id)
            self._emit_photo_state(photo)
            self._refresh_confirm_progress()
            self.schedule_draft_checkpoint()
            return
        if photo.image is None:
            photo.state = PhotoReferenceState.FAILED
            photo.error = photo.error or self.tr("The source image is unavailable. Import this photo again.")
            self._emit_photo_state(photo)
            return
        photo.points = []
        photo.candidate = None
        photo.revision += 1
        photo.error = None
        photo.state = (
            PhotoReferenceState.DIRTY
            if photo.confirmed_mask_rle is not None
            else PhotoReferenceState.UNEDITED
        )
        if session.state is PhotoSessionState.ALL_CONFIRMED:
            self._set_session_state(PhotoSessionState.EDITING)
        self._invalidate_segmentation(reference_id)
        self._emit_photo_state(photo)
        self._refresh_confirm_progress()
        self.schedule_draft_checkpoint()

    def cancel_edits(self, reference_id: str) -> None:
        """Discard unconfirmed edits; restore the last confirmed version."""
        session = self._require_editable_session()
        if session is None:
            return
        photo = session.photo(reference_id)
        if photo is None:
            return
        self._cancel_validation(reference_id)
        # A malformed confirmed mask rejected during recovery is not a valid
        # last-confirmed version.  Keep the photo visibly failed so cancelling
        # edits cannot silently turn a corrupted checkpoint into a ready photo.
        if photo.state is PhotoReferenceState.FAILED and photo.recovered_confirmed_mask_invalid:
            photo.revision += 1
            photo.points = []
            photo.candidate = None
            photo.confirmed_mask_rle = None
            photo.confirmed_points = ()
            photo.confirmed_model = ""
            self._invalidate_segmentation(reference_id)
            self._emit_photo_state(photo)
            self._refresh_confirm_progress()
            self.schedule_draft_checkpoint()
            return
        if photo.image is None:
            photo.revision += 1
            photo.points = []
            photo.candidate = None
            photo.confirmed_mask_rle = None
            photo.confirmed_points = ()
            photo.confirmed_model = ""
            photo.state = PhotoReferenceState.FAILED
            photo.error = photo.error or self.tr("The source image is unavailable, so the confirmed mask cannot be restored. Import this photo again.")
            self._invalidate_segmentation(reference_id)
            self._emit_photo_state(photo)
            self._refresh_confirm_progress()
            self.schedule_draft_checkpoint()
            return
        photo.revision += 1
        photo.error = None
        self._invalidate_segmentation(reference_id)
        if photo.confirmed_mask_rle is not None:
            photo.points = [PhotoPoint(x, y, label) for x, y, label in photo.confirmed_points]
            photo.candidate = None
            photo.state = PhotoReferenceState.CONFIRMED
        else:
            photo.points = []
            photo.candidate = None
            photo.state = PhotoReferenceState.UNEDITED
        self._emit_photo_state(photo)
        self._refresh_confirm_progress()
        self.schedule_draft_checkpoint()

    def confirm_reference(self, reference_id: str) -> bool:
        """Validate + persist the candidate as this photo's confirmed mask."""
        session = self._require_editable_session()
        if session is None:
            return False
        photo = session.photo(reference_id)
        if photo is None:
            return False
        if photo.image is None:
            photo.state = PhotoReferenceState.FAILED
            photo.error = self.tr("The source image is not loaded, so it cannot be confirmed.")
            self._emit_photo_state(photo)
            return False
        candidate = photo.candidate
        if (
            candidate is None
            or photo.state is not PhotoReferenceState.CANDIDATE
            or candidate.created_revision != photo.revision
            or reference_id in self._validation_tasks
        ):
            return False
        generation = self._session_generation
        draft_id = session.draft_id
        revision = photo.revision
        task_id = f"photo_validate_{uuid.uuid4().hex[:6]}"
        photo.state = PhotoReferenceState.VALIDATING
        photo.error = None
        self._emit_photo_state(photo)
        entry: dict[str, Any] = {"task_id": task_id, "handle": None}
        self._validation_tasks[reference_id] = entry

        def task():
            return validate_confirmed_mask(candidate, photo.width_px, photo.height_px)

        def _is_current(_task_id: str) -> bool:
            current = self._validation_tasks.get(reference_id)
            return (
                current is entry
                and current.get("task_id") == _task_id
                and generation == self._session_generation
                and self._session is not None
                and self._session.draft_id == draft_id
            )

        def on_done(_task_id, validation):
            if not _is_current(_task_id):
                return
            self._validation_tasks.pop(reference_id, None)
            current_session = self._session
            current_photo = current_session.photo(reference_id) if current_session else None
            if (
                current_photo is None
                or current_photo.revision != revision
                or current_photo.candidate is not candidate
                or current_photo.state is not PhotoReferenceState.VALIDATING
            ):
                return
            if not validation.ok:
                current_photo.state = PhotoReferenceState.CANDIDATE
                current_photo.error = validation.error
                self.mask_warning.emit(reference_id, validation.error)
                self._emit_photo_state(current_photo)
                return
            current_photo.confirmed_mask_rle = candidate.mask_rle
            current_photo.confirmed_points = tuple(
                (point.x_px, point.y_px, int(point.label))
                for point in current_photo.points
            )
            current_photo.confirmed_model = f"{candidate.model_name} {candidate.model_version}".strip()
            current_photo.recovered_confirmed_mask_invalid = False
            current_photo.candidate = None
            current_photo.state = PhotoReferenceState.CONFIRMED
            current_photo.error = None
            if validation.warning:
                self.mask_warning.emit(reference_id, validation.warning)
            self._emit_photo_state(current_photo)
            self.photo_confirmed.emit(reference_id, candidate.to_json())
            self._refresh_confirm_progress()
            self.schedule_draft_checkpoint()

        def on_err(_task_id, error):
            if not _is_current(_task_id):
                return
            self._validation_tasks.pop(reference_id, None)
            current_photo = self._session.photo(reference_id) if self._session else None
            if current_photo is None or current_photo.revision != revision:
                return
            current_photo.state = PhotoReferenceState.CANDIDATE
            current_photo.error = str(getattr(error, "message", error))
            self._emit_photo_state(current_photo)
            self.error_occurred.emit(UserError(
                code="PHOTO_MASK_VALIDATION_FAILED",
                title=self.tr("Confirming the image failed"),
                message=current_photo.error or self.tr("Mask validation failed. Try again."),
                retryable=True,
            ))

        def on_cancelled(_task_id):
            if not _is_current(_task_id):
                return
            self._validation_tasks.pop(reference_id, None)
            current_photo = self._session.photo(reference_id) if self._session else None
            if current_photo is not None and current_photo.revision == revision:
                current_photo.state = PhotoReferenceState.CANDIDATE
                self._emit_photo_state(current_photo)

        entry["handle"] = self._task_runner.submit(
            task,
            task_id=task_id,
            on_succeeded=on_done,
            on_failed=on_err,
            on_cancelled=on_cancelled,
        )
        self.schedule_draft_checkpoint()
        return True

    def set_match_mode(
        self, mode: PhotoMatchMode, primary_reference_id: Optional[str] = None
    ) -> None:
        session = self._require_editable_session()
        if session is None:
            return
        confirmed = [item for item in session.photos if item.state == PhotoReferenceState.CONFIRMED]
        rules = match_mode_rules(len(confirmed))
        previous_mode = session.match_mode
        previous_primary = session.primary_reference_id
        if mode is PhotoMatchMode.YOLO_MODEL and not rules["allow_yolo_training"]:
            self.error_occurred.emit(UserError(
                code="PHOTO_MATCH_MODE_INVALID",
                title=self.tr("Cannot select YOLO mode"),
                message=(
                    self.tr("With only one confirmed image the existing single-reference matching is kept; single-image training is not added in this round.")
                    if PHOTO_YOLO_AVAILABLE
                    else self.tr("Training a YOLO model from photos is not available yet. Choose existing matching and a main photo.")
                ),
                retryable=False,
            ))
            return
        if mode is PhotoMatchMode.EXISTING_REFERENCE and rules["existing_requires_primary"]:
            valid_ids = {item.reference_draft_id for item in confirmed}
            if primary_reference_id not in valid_ids:
                self.error_occurred.emit(UserError(
                    code="PHOTO_MATCH_MODE_INVALID",
                    title=self.tr("Select a single effective image"),
                    message=self.tr("When several reference images use existing matching, exactly one effective image must be selected."),
                    retryable=False,
                ))
                return
            next_primary = primary_reference_id
        else:
            next_primary = None
        if previous_mode is mode and previous_primary == next_primary:
            return
        session.primary_reference_id = next_primary
        session.match_mode = mode
        self.match_mode_changed.emit(mode.value, session.primary_reference_id or "")
        self.schedule_draft_checkpoint()

    def save_to_library(self) -> Optional[str]:
        """Persist every confirmed photo in one background Library operation.

        The operation identity is derived from the draft and its immutable
        content snapshot. Repeating an unchanged failed save therefore uses
        the same idempotency key; changing metadata, source, or mask creates a
        new key.
        """
        if self._save_task_id is not None:
            return self._save_task_id
        session = self._session
        if session is None:
            self._emit_save_error(self.tr("There is no photo AOI session to save."))
            return None
        if session.state is PhotoSessionState.SAVED or session.draft_id in self._committed_drafts:
            return None
        try:
            request = self._build_photo_save_request(session)
        except (TypeError, ValueError) as error:
            self._emit_save_error(str(error))
            return None

        generation = self._session_generation
        draft_id = session.draft_id
        task_id = f"photo_save_{uuid.uuid4().hex}"
        self._save_task_id = task_id
        self._save_draft_id = draft_id
        self._checkpoint_timer.stop()
        self._set_session_state(PhotoSessionState.SAVING)

        def is_current(_task_id: str) -> bool:
            current = self._session
            return (
                _task_id == self._save_task_id
                and draft_id == self._save_draft_id
                and generation == self._session_generation
                and current is not None
                and current.draft_id == draft_id
            )

        def on_done(_task_id: str, result: Any) -> None:
            if not is_current(_task_id):
                return
            self._save_task_id = None
            self._save_draft_id = None
            self._committed_drafts.add(draft_id)
            self._checkpoint_timer.stop()
            self._checkpoint_pending.pop(draft_id, None)
            self._checkpoint_waiters.pop(draft_id, None)
            self._set_session_state(PhotoSessionState.SAVED)
            # Queue deletion only after the Library transaction committed.
            # A concurrent checkpoint write is serialized before the delete.
            self.discard_draft_checkpoint()
            self.photo_aoi_saved.emit(draft_id, result, request.operation_id)

        def on_err(_task_id: str, error: Any) -> None:
            if not is_current(_task_id):
                return
            self._save_task_id = None
            self._save_draft_id = None
            current = self._session
            if current is not None and current.draft_id == draft_id:
                self._set_session_state(PhotoSessionState.ALL_CONFIRMED)
            self._emit_save_error(str(getattr(error, "message", error)))

        def task():
            # Copy full RGB buffers on the worker thread. The editor has
            # already locked the session, and the captured views are
            # read-only, so the copy is an immutable save-time snapshot.
            frozen_photos = []
            for photo in request.photos:
                image_rgb = np.array(photo.image_rgb, copy=True, order="C")
                image_rgb.flags.writeable = False
                frozen_photos.append(AoiPhotoReferenceInput(
                    reference_draft_id=photo.reference_draft_id,
                    source_path=photo.source_path,
                    raw_source_sha256=photo.raw_source_sha256,
                    image_rgb=image_rgb,
                    mask_rle=photo.mask_rle,
                    original_file_name=photo.original_file_name,
                ))
            frozen_request = AoiPhotoSaveRequest(
                project_id=request.project_id,
                operation_id=request.operation_id,
                name=request.name,
                description=request.description,
                color_hex=request.color_hex,
                scope_mode=request.scope_mode,
                recording_ids=request.recording_ids,
                canonical_recording_id=request.canonical_recording_id,
                analysis_source_id=request.analysis_source_id,
                matching_mode=request.matching_mode,
                canonical_reference_draft_id=request.canonical_reference_draft_id,
                photos=tuple(frozen_photos),
            )
            return self._port.save_photo_aoi(frozen_request)

        try:
            self._task_runner.submit(
                task,
                task_id=task_id,
                on_succeeded=on_done,
                on_failed=on_err,
                operation_id=request.operation_id,
            )
        except Exception as error:
            if is_current(task_id):
                self._save_task_id = None
                self._save_draft_id = None
                self._set_session_state(PhotoSessionState.ALL_CONFIRMED)
            self._emit_save_error(str(error))
            return None
        return task_id

    def _build_photo_save_request(self, session: PhotoEditSession) -> AoiPhotoSaveRequest:
        if not session.all_confirmed():
            raise ValueError(self.tr("Confirm a valid mask for each photo first."))
        if not session.name.strip():
            raise ValueError(self.tr("Enter a photo AOI name before saving."))

        confirmed = list(session.photos)
        if not confirmed:
            raise ValueError(self.tr("Add at least one confirmed photo."))
        matching_mode = session.match_mode or default_match_mode(len(confirmed))
        primary_id = session.primary_reference_id
        if session.match_mode is None and primary_id is None:
            primary_id = confirmed[0].reference_draft_id
        rules = match_mode_rules(len(confirmed))
        if matching_mode is PhotoMatchMode.YOLO_MODEL and not rules["allow_yolo_training"]:
            raise ValueError(
                self.tr("YOLO mode needs at least two confirmed photos.")
                if PHOTO_YOLO_AVAILABLE
                else self.tr("Training a YOLO model from photos is not available yet. Choose existing matching and a main photo.")
            )
        if (
            matching_mode is PhotoMatchMode.EXISTING_REFERENCE
            and rules["existing_requires_primary"]
            and primary_id not in {
                item.reference_draft_id for item in confirmed
            }
        ):
            raise ValueError(self.tr("Select one confirmed photo as the standard reference."))

        canonical_id = (
            primary_id
            if matching_mode is PhotoMatchMode.EXISTING_REFERENCE
            and rules["existing_requires_primary"]
            else confirmed[0].reference_draft_id
        )
        photos: list[AoiPhotoReferenceInput] = []
        identity_photos: list[dict[str, Any]] = []
        for photo in confirmed:
            if photo.image is None or not photo.confirmed_mask_rle:
                raise ValueError(self.tr("The confirmed image or mask of {original_file_name} is missing.").format(original_file_name=photo.original_file_name))
            # The decoded source image is session-owned and is never edited;
            # mark it read-only now, then make the isolated save copy above
            # on the TaskRunner thread.
            photo.image.flags.writeable = False
            photos.append(AoiPhotoReferenceInput(
                reference_draft_id=photo.reference_draft_id,
                source_path=photo.source_path,
                raw_source_sha256=photo.source_sha256,
                image_rgb=photo.image,
                mask_rle=str(photo.confirmed_mask_rle),
                original_file_name=photo.original_file_name,
            ))
            identity_photos.append({
                "reference_draft_id": photo.reference_draft_id,
                "source_path": photo.source_path,
                "raw_source_sha256": photo.source_sha256,
                "width_px": int(photo.width_px),
                "height_px": int(photo.height_px),
                "mask_rle": photo.confirmed_mask_rle,
                "original_file_name": photo.original_file_name,
            })

        snapshot = {
            "draft_id": session.draft_id,
            "project_id": session.project_id,
            "analysis_source_id": session.analysis_source_id,
            "scope_mode": session.scope_mode,
            "recording_ids": list(session.recording_ids),
            "canonical_recording_id": session.canonical_recording_id,
            "name": session.name.strip(),
            "description": session.description,
            "color_hex": session.color_hex,
            "matching_mode": matching_mode.value,
            "canonical_reference_draft_id": canonical_id,
            "photos": identity_photos,
        }
        operation_digest = hashlib.sha256(
            json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        operation_id = f"photo-save:{session.draft_id}:{operation_digest}"
        return AoiPhotoSaveRequest(
            project_id=session.project_id,
            operation_id=operation_id,
            name=session.name.strip(),
            description=session.description,
            color_hex=session.color_hex,
            scope_mode=session.scope_mode,
            recording_ids=tuple(session.recording_ids),
            canonical_recording_id=session.canonical_recording_id,
            analysis_source_id=session.analysis_source_id,
            matching_mode=matching_mode.value,
            canonical_reference_draft_id=canonical_id,
            photos=tuple(photos),
        )

    def _emit_save_error(self, message: str) -> None:
        self.error_occurred.emit(UserError(
            code="PHOTO_AOI_SAVE_FAILED",
            title=self.tr("Saving the photo AOI failed"),
            message=message or self.tr("Saving to the AOI library failed. The confirmed masks are kept in the draft."),
            retryable=True,
        ))

    def match_rules(self) -> dict[str, Any]:
        session = self._require_session()
        return match_mode_rules(session.confirmed_count())

    # ------------------------------------------------------------------
    # SAM segmentation tasks
    # ------------------------------------------------------------------

    def _submit_segmentation(self, photo: PhotoReferenceDraft) -> None:
        if not photo.points or photo.image is None:
            return
        reference_id = photo.reference_draft_id
        if reference_id in self._segmentation:
            # Deduplicate like the frame controller: cancel and resubmit.
            self._segmentation_pending.add(reference_id)
            handle = self._segmentation[reference_id].get("handle")
            if handle is not None:
                handle.cancel()
            return
        self._segmentation_pending.discard(reference_id)
        draft_id = self._session.draft_id if self._session else ""
        generation = self._session_generation
        image_sha = photo.source_sha256
        revision = photo.revision
        prompt = tuple((p.x_px, p.y_px) for p in photo.points)
        labels = tuple(int(p.label) for p in photo.points)
        image_rgb = photo.image
        task_id = f"photo_segment_{uuid.uuid4().hex[:6]}"
        cancellation = self._cancellation_factory()
        photo.state = PhotoReferenceState.SEGMENTING
        photo.error = None
        self._emit_photo_state(photo)
        entry = {"task_id": task_id, "handle": None, "generation": generation}
        self._segmentation[reference_id] = entry

        def task():
            if cancellation.is_cancel_requested():
                return None
            result = self._port.segment_frame(image_rgb, prompt, labels)
            if cancellation.is_cancel_requested():
                return None
            return result

        def on_done(_task_id, result):
            if not self._finish_segmentation(reference_id, _task_id, entry):
                return
            if self._pending_check(reference_id, generation):
                return
            if result is None:
                session = self._session
                photo_now = session.photo(reference_id) if session else None
                if photo_now is not None and photo_now.revision == revision:
                    photo_now.state = PhotoReferenceState.DIRTY
                    self._emit_photo_state(photo_now)
                return
            session = self._session
            photo_now = session.photo(reference_id) if session else None
            # Quadruple binding + prompt snapshot: a late result for a newer
            # edit round, another photo, or a replaced source is dropped.
            if (
                session is None
                or generation != self._session_generation
                or session.draft_id != draft_id
                or photo_now is None
                or photo_now.source_sha256 != image_sha
                or photo_now.revision != revision
                or tuple((p.x_px, p.y_px) for p in photo_now.points) != prompt
            ):
                return
            photo_now.candidate = PhotoCandidate(
                mask_rle=result.mask_rle,
                mask_width=result.mask_width,
                mask_height=result.mask_height,
                area=result.area,
                bbox=result.bbox,
                centroid=result.centroid,
                model_name=result.model_name,
                model_version=result.model_version,
                checkpoint=result.checkpoint,
                backend=getattr(result, "backend", ""),
                created_revision=revision,
            )
            photo_now.state = PhotoReferenceState.CANDIDATE
            self._emit_photo_state(photo_now)
            self.candidate_changed.emit(
                reference_id, photo_now.candidate.to_json(), list(photo_now.points)
            )
            self.schedule_draft_checkpoint()

        def on_err(_task_id, err):
            if not self._finish_segmentation(reference_id, _task_id, entry):
                return
            if self._pending_check(reference_id, generation):
                return
            session = self._session
            photo_now = session.photo(reference_id) if session else None
            if (
                session is None
                or generation != self._session_generation
                or session.draft_id != draft_id
                or photo_now is None
                or photo_now.revision != revision
            ):
                return
            photo_now.state = PhotoReferenceState.FAILED
            photo_now.error = str(getattr(err, "message", err))
            self._emit_photo_state(photo_now)
            self.error_occurred.emit(UserError(
                code="PHOTO_SEGMENTATION_FAILED",
                title=self.tr("SAM2 segmentation failed"),
                message=photo_now.error or self.tr("Segmentation failed. Try again."),
                retryable=True,
            ))

        def on_cancelled(_task_id):
            if not self._finish_segmentation(reference_id, _task_id, entry):
                return
            if not self._pending_check(reference_id, generation):
                session = self._session
                photo_now = session.photo(reference_id) if session else None
                if (
                    generation == self._session_generation
                    and photo_now is not None
                    and photo_now.revision == revision
                    and photo_now.state is PhotoReferenceState.SEGMENTING
                ):
                    photo_now.state = PhotoReferenceState.DIRTY
                    self._emit_photo_state(photo_now)

        entry["handle"] = self._task_runner.submit(
            task,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=on_done,
            on_failed=on_err,
            on_cancelled=on_cancelled,
        )

    def _finish_segmentation(self, reference_id: str, task_id: str, entry: dict[str, Any]) -> bool:
        current = self._segmentation.get(reference_id)
        if current is not entry or current.get("task_id") != task_id:
            return False
        self._segmentation.pop(reference_id, None)
        return True

    def _pending_check(self, reference_id: str, generation: int) -> bool:
        """If a newer prompt superseded this task, resubmit and drop ours."""
        if reference_id not in self._segmentation_pending:
            return False
        self._segmentation_pending.discard(reference_id)
        if generation != self._session_generation:
            return True
        session = self._session
        photo = session.photo(reference_id) if session else None
        if photo is not None and photo.points:
            self._submit_segmentation(photo)
        return True

    def _cancel_segmentation(self, reference_id: str, notify: bool = True) -> None:
        entry = self._segmentation.pop(reference_id, None)
        handle = entry.get("handle") if entry else None
        if handle is not None:
            handle.cancel()

    def _invalidate_segmentation(self, reference_id: str) -> None:
        self._segmentation_pending.discard(reference_id)
        self._cancel_segmentation(reference_id)
        session = self._session
        photo = session.photo(reference_id) if session else None
        if photo is not None:
            self.candidate_changed.emit(reference_id, None, list(photo.points))

    def _cancel_validation(self, reference_id: str) -> None:
        entry = self._validation_tasks.pop(reference_id, None)
        handle = entry.get("handle") if entry else None
        if handle is not None:
            handle.cancel()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _require_session(self) -> PhotoEditSession:
        if self._session is None:
            raise UserError(
                code="PHOTO_SESSION_MISSING",
                title=self.tr("No photo AOI edit in progress"),
                message=self.tr("Select a reference image on the Define page before editing."),
                retryable=False,
            )
        return self._session

    def _session_is_editable(self, session: PhotoEditSession) -> bool:
        return (
            self._save_task_id is None
            and session.state not in (PhotoSessionState.SAVING, PhotoSessionState.SAVED)
        )

    def _require_editable_session(self) -> Optional[PhotoEditSession]:
        session = self._require_session()
        if not self._session_is_editable(session):
            return None
        return session

    def _all_tasks_idle(self) -> bool:
        return (
            not self._segmentation
            and not self._validation_tasks
            and self._decode_task_id is None
            and self._restore_task_id is None
            and self._recovery_task_id is None
        )

    def _set_session_state(self, state: PhotoSessionState) -> None:
        if self._session is not None:
            self._session.state = state
        self.session_state_changed.emit(
            self._session.draft_id if self._session else "", state.value
        )

    def _emit_photo_state(self, photo: PhotoReferenceDraft) -> None:
        self.photo_state_changed.emit(
            photo.reference_draft_id, photo.state.value, photo.error or ""
        )

    def _refresh_confirm_progress(self) -> None:
        session = self._session
        if session is None:
            return
        if session.photos and session.state in (
            PhotoSessionState.EDITING,
            PhotoSessionState.ALL_CONFIRMED,
        ):
            target = (
                PhotoSessionState.ALL_CONFIRMED
                if session.all_confirmed()
                else PhotoSessionState.EDITING
            )
            if session.state is not target:
                self._set_session_state(target)
        self.confirm_progress_changed.emit(session.confirmed_count(), len(session.photos))


class _EventCancellation:
    """Default cooperative cancellation token (mirrors _ThreadCancellation)."""

    def __init__(self) -> None:
        import threading

        self._event = threading.Event()

    def request_cancel(self) -> None:
        self._event.set()

    def is_cancel_requested(self) -> bool:
        return self._event.is_set()
