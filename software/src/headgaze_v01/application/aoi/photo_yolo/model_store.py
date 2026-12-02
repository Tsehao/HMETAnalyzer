"""Photo-YOLO model store under ``<project>/derived/photo_yolo``.

Layout: ``models/<revision_id>/`` (weights, manifest, marker), ``active.json``
and ``staging/job_*``.  Nothing here imports torch, ultralytics or cv2, and no
file from the project is ever unpickled.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from pydantic import BaseModel, ConfigDict

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.application.aoi.models import AoiDefinition
from headgaze_v01.application.aoi.photo_yolo.atomic import replace_file
from headgaze_v01.application.aoi.photo_yolo.contracts import (
    BASE_WEIGHTS_SHA256,
    BATCH,
    EPOCHS,
    IMAGE_SIZE,
    METHOD_VERSION,
    SEED,
    SUPPORTED_ULTRALYTICS,
    PhotoModelAoiStatus,
    PhotoModelManifest,
    PhotoModelRef,
    PhotoModelStatus,
    TrainingSettings,
)
from headgaze_v01.application.aoi.photo_yolo.dataset import (
    PhotoClassSource,
    collect_classes,
    related_pairs,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import (
    create_sibling_temp_path,
    ensure_path_budget,
)

_LOGGER = logging.getLogger(__name__)
_REVISION_RE = re.compile(r"pym_[0-9a-f]{12}")
_REPARSE_POINT_ATTRIBUTE = 0x400
_STAGING_MAX_AGE_SECONDS = 24 * 60 * 60
_DERIVED_DIR = ("derived", "photo_yolo")
_WEIGHTS_NAME = "model.safetensors"
_MANIFEST_NAME = "manifest.json"
_CONFIRMED_NAME = "confirmed.json"
_ACTIVE_NAME = "active.json"


class PhotoModelConfirmation(BaseModel):
    """Written as the marker inside a revision and as ``active.json``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision_id: str
    weights_sha256: str
    confirmed_at_utc: str


def new_revision_id() -> str:
    return f"pym_{uuid.uuid4().hex[:12]}"


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_link_or_reparse(info: os.stat_result) -> bool:
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", _REPARSE_POINT_ATTRIBUTE)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse)


def _ready_ids(
    manifest: Optional[PhotoModelManifest],
    classes: Iterable[PhotoClassSource],
    related: set[frozenset[str]],
) -> frozenset[str]:
    """AOIs whose current photos match the manifest and whose disjoint pairs still hold."""

    if manifest is None:
        return frozenset()
    current = {item.aoi_id: item for item in classes}
    blocked: set[str] = set()
    for first, second in manifest.disjoint_pairs:
        if frozenset((first, second)) in related:
            blocked.update((first, second))
    ready: set[str] = set()
    for entry in manifest.classes:
        source = current.get(entry.aoi_id)
        if source is None or entry.aoi_id in blocked:
            continue
        if source.content_sha256 == entry.content_sha256:
            ready.add(entry.aoi_id)
    return frozenset(ready)


def _estimate_seconds(photo_count: int) -> tuple[int, int]:
    if photo_count == 0:
        return 0, 0
    return max(60, round(photo_count * 6)), max(120, round(photo_count * 10))


def _overall_state(states: list[str]) -> str:
    if not states:
        return "NONE"
    if all(state == "READY" for state in states):
        return "READY"
    if all(state == "NEEDS_REVIEW" for state in states if state != "READY"):
        return "NEEDS_REVIEW"
    if "STALE" in states:
        return "STALE"
    return "UNTRAINED"


class PhotoModelStore:
    def __init__(self, store: FilesystemStore) -> None:
        self._store = store

    @staticmethod
    def _checked_revision_id(revision_id: object) -> str:
        text = str(revision_id)
        if not _REVISION_RE.fullmatch(text):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO revision ID is invalid.")))
        return text

    def _safe(self, project_id: str, *parts: object) -> Path:
        """Resolve a path under ``derived/photo_yolo``; reject escapes, links and reparse points."""

        project_dir = self._store.project_path(project_id)
        root = project_dir.joinpath(*_DERIVED_DIR)
        candidate = Path(os.path.abspath(root.joinpath(*(str(part) for part in parts))))
        try:
            candidate.relative_to(root)
        except ValueError as error:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO path escapes its project folder.")),
            ) from error
        workspace = self._store.workspace_root
        current = workspace
        for part in candidate.relative_to(workspace).parts:
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                break
            if _is_link_or_reparse(info):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO path crosses a symlink or junction.")),
                )
        ensure_path_budget((candidate,), operation="resolve photo YOLO path")
        return candidate

    def revision_dir(self, project_id: str, revision_id: str) -> Path:
        """Folder of one revision; the revision ID is checked before it becomes a path."""
        return self._safe(project_id, "models", self._checked_revision_id(revision_id))

    def preview_root(self, project_id: str, revision_id: str) -> Path:
        """Folder that holds one unique subfolder per preview build."""
        return self._safe(project_id, "models", self._checked_revision_id(revision_id), "preview")

    def preview_json_path(self, project_id: str, revision_id: str) -> Path:
        return self._safe(project_id, "models", self._checked_revision_id(revision_id), "preview.json")

    def write_json_atomic(self, project_id: str, target: Path, payload: object) -> None:
        self._write_atomic(project_id, target, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    def _write_atomic(self, project_id: str, target: Path, data: bytes) -> None:
        self._safe(project_id, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_path = create_sibling_temp_path(target, operation="write photo YOLO metadata")
        try:
            with open(temp_path, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            replace_file(temp_path, target)
        finally:
            temp_path.unlink(missing_ok=True)

    @staticmethod
    def is_current(manifest: PhotoModelManifest) -> bool:
        settings = manifest.settings
        return (
            manifest.method_version == METHOD_VERSION
            and manifest.base_weights_sha256 == BASE_WEIGHTS_SHA256
            and manifest.ultralytics_version == SUPPORTED_ULTRALYTICS
            and settings == TrainingSettings(image_size=IMAGE_SIZE, epochs=EPOCHS, batch=BATCH, seed=SEED)
        )

    def new_staging_dir(self, project_id: str) -> Path:
        path = self._safe(project_id, "staging", f"job_{uuid.uuid4().hex}")
        path.mkdir(parents=True, exist_ok=False)
        return path

    def remove_old_staging(self, project_id: str) -> None:
        """Delete ``staging/job_*`` directories older than 24 hours; nothing else."""

        staging = self._safe(project_id, "staging")
        if not staging.is_dir():
            return
        cutoff = time.time() - _STAGING_MAX_AGE_SECONDS
        for entry in staging.iterdir():
            if not entry.name.startswith("job_"):
                continue
            try:
                info = entry.lstat()
                if not stat.S_ISDIR(info.st_mode) or _is_link_or_reparse(info):
                    continue
                if info.st_mtime < cutoff:
                    shutil.rmtree(entry)
            except OSError as error:
                _LOGGER.warning("Could not remove old photo YOLO staging %s: %s", entry, error)

    def publish(self, project_id: str, built_dir: Path, manifest: PhotoModelManifest) -> Path:
        """Move a finished build directory into ``models/``. Never overwrites a revision."""

        revision_id = self._checked_revision_id(manifest.revision_id)
        if manifest.project_id != str(project_id):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO manifest belongs to another project.")))
        built = self._safe(project_id, built_dir)
        weights = self._safe(project_id, built, _WEIGHTS_NAME)
        if not weights.is_file():
            raise HeadGazeError(ErrorCode.REQUIRED_FILE_MISSING, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO weights are missing from the build.")))
        if _sha256_file(weights) != manifest.weights_sha256:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO weights do not match the manifest.")))
        self._write_atomic(
            project_id,
            self._safe(project_id, built, _MANIFEST_NAME),
            manifest.model_dump_json(indent=2).encode("utf-8"),
        )
        final = self._safe(project_id, "models", revision_id)
        if final.exists():
            raise HeadGazeError(ErrorCode.PACKAGE_CONFLICT, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This photo YOLO revision already exists.")))
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(built, final)
        return final

    def load_manifest(self, project_id: str, revision_id: str) -> PhotoModelManifest:
        revision = self._checked_revision_id(revision_id)
        path = self._safe(project_id, "models", revision, _MANIFEST_NAME)
        manifest = self._store.read_json_model(path, PhotoModelManifest)
        if manifest.project_id != str(project_id) or manifest.revision_id != revision:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO manifest does not belong to this project or revision.")),
            )
        return manifest

    def verify_weights(self, project_id: str, manifest: PhotoModelManifest) -> Path:
        path = self._safe(project_id, "models", manifest.revision_id, _WEIGHTS_NAME)
        if not path.is_file():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO weights are missing.")))
        if _sha256_file(path) != manifest.weights_sha256:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO weights do not match the manifest.")))
        return path

    def confirm(self, project_id: str, revision_id: str) -> PhotoModelManifest:
        """Mark a revision as used by saved results and make it the active model."""

        manifest = self.load_manifest(project_id, revision_id)
        self.verify_weights(project_id, manifest)
        record = PhotoModelConfirmation(
            revision_id=manifest.revision_id,
            weights_sha256=manifest.weights_sha256,
            confirmed_at_utc=_now_utc(),
        )
        payload = record.model_dump_json(indent=2).encode("utf-8")
        # The marker comes first, so a revision is never active without it.
        self._write_atomic(project_id, self._safe(project_id, "models", manifest.revision_id, _CONFIRMED_NAME), payload)
        self._write_atomic(project_id, self._safe(project_id, _ACTIVE_NAME), payload)
        return manifest

    def discard(self, project_id: str, revision_id: str) -> None:
        """Delete a revision that was never confirmed."""

        revision = self._checked_revision_id(revision_id)
        directory = self._safe(project_id, "models", revision)
        if not directory.is_dir():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO revision was not found.")))
        if self._safe(project_id, "models", revision, _CONFIRMED_NAME).exists():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "A confirmed photo YOLO revision cannot be discarded, because saved results may refer to it.")),
            )
        shutil.rmtree(directory)

    def discard_unconfirmed_except(self, project_id: str, revision_id: str) -> None:
        """Delete every other revision that was never confirmed.

        Used after a new revision is published. A revision with ``confirmed.json``
        is never touched, and a failed deletion is only logged, because the new
        revision is already in place.
        """

        keep = self._checked_revision_id(revision_id)
        try:
            models_dir = self._safe(project_id, "models")
            entries = sorted(models_dir.iterdir()) if models_dir.is_dir() else []
        except (HeadGazeError, OSError) as error:
            _LOGGER.warning("Could not list photo YOLO revisions for cleanup: %s", error)
            return
        for entry in entries:
            if entry.name == keep or not _REVISION_RE.fullmatch(entry.name):
                continue
            try:
                directory = self._safe(project_id, "models", entry.name)
                if self._safe(project_id, "models", entry.name, _CONFIRMED_NAME).exists():
                    continue
                if directory.is_dir() and not _is_link_or_reparse(directory.lstat()):
                    shutil.rmtree(directory)
            except (HeadGazeError, OSError) as error:
                _LOGGER.warning("Could not remove unconfirmed photo YOLO revision %s: %s", entry.name, error)

    def _readable_revisions(self, project_id: str) -> list[tuple[PhotoModelManifest, bool]]:
        """Readable revisions with their confirmed flag; damaged ones are logged and skipped."""

        found: list[tuple[PhotoModelManifest, bool]] = []
        try:
            models_dir = self._safe(project_id, "models")
            entries = sorted(models_dir.iterdir()) if models_dir.is_dir() else []
        except (HeadGazeError, OSError) as error:
            _LOGGER.warning("Could not list photo YOLO revisions: %s", error)
            return found
        for entry in entries:
            if not _REVISION_RE.fullmatch(entry.name):
                continue
            try:
                manifest = self.load_manifest(project_id, entry.name)
                self._require_weights(project_id, manifest)
            except (HeadGazeError, OSError) as error:
                _LOGGER.warning("Ignoring unreadable photo YOLO revision %s: %s", entry.name, error)
                continue
            confirmed = self._safe(project_id, "models", entry.name, _CONFIRMED_NAME).exists()
            found.append((manifest, confirmed))
        return found

    def _require_weights(self, project_id: str, manifest: PhotoModelManifest) -> None:
        if not self._safe(project_id, "models", manifest.revision_id, _WEIGHTS_NAME).is_file():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO weights are missing.")))

    def _active_manifest(self, project_id: str) -> Optional[PhotoModelManifest]:
        try:
            path = self._safe(project_id, _ACTIVE_NAME)
            if not path.exists():
                return None
            active = self._store.read_json_model(path, PhotoModelConfirmation)
            manifest = self.load_manifest(project_id, active.revision_id)
            self._require_weights(project_id, manifest)
        except (HeadGazeError, OSError) as error:
            _LOGGER.warning("Ignoring unreadable active photo YOLO model: %s", error)
            return None
        if active.weights_sha256 != manifest.weights_sha256 or not self.is_current(manifest):
            return None
        return manifest

    def status(
        self,
        project_id: str,
        aois: list[AoiDefinition],
        aoi_ids: Optional[Iterable[str]] = None,
    ) -> PhotoModelStatus:
        """Readiness of each photo-YOLO AOI. ``aoi_ids`` only filters the states that decide the result."""

        classes = collect_classes(aois)
        related = related_pairs(aois)
        revisions = self._readable_revisions(project_id)
        active = self._active_manifest(project_id)
        ready = _ready_ids(active, classes, related)

        current = [manifest for manifest, confirmed in revisions if not confirmed and self.is_current(manifest)]
        pending = max(current, key=lambda item: (item.created_at_utc, item.revision_id), default=None)
        pending_ready = _ready_ids(pending, classes, related) if pending is not None else frozenset()
        # A pending revision is offered only if confirming it keeps every READY AOI usable.
        offered = pending is not None and bool(pending_ready) and ready <= pending_ready

        trained = {entry.aoi_id for manifest, _ in revisions for entry in manifest.classes}
        wanted = None if aoi_ids is None else set(aoi_ids)
        scoped = [item for item in classes if wanted is None or item.aoi_id in wanted]
        aoi_states: list[PhotoModelAoiStatus] = []
        for item in scoped:
            if item.aoi_id in ready:
                state = "READY"
            elif offered and item.aoi_id in pending_ready:
                state = "NEEDS_REVIEW"
            elif item.aoi_id in trained:
                state = "STALE"
            else:
                state = "UNTRAINED"
            aoi_states.append(
                PhotoModelAoiStatus(
                    aoi_id=item.aoi_id,
                    name=item.name,
                    photo_count=item.photo_count,
                    state=state,
                )
            )

        all_photos: set[str] = set()
        for item in classes:
            all_photos |= item.photo_sha256s
        estimate_min, estimate_max = _estimate_seconds(len(all_photos))
        return PhotoModelStatus(
            state=_overall_state([item.state for item in aoi_states]),
            aois=tuple(aoi_states),
            active_revision_id=active.revision_id if active is not None else None,
            pending_revision_id=pending.revision_id if offered and pending is not None else None,
            photo_count=len(all_photos),
            estimated_seconds_min=estimate_min,
            estimated_seconds_max=estimate_max,
        )

    def resolve_ref(self, project_id: str, aois: list[AoiDefinition]) -> Optional[PhotoModelRef]:
        """The active model for READY AOIs only, or None when no AOI is READY."""

        classes = collect_classes(aois)
        active = self._active_manifest(project_id)
        ready = _ready_ids(active, classes, related_pairs(aois))
        if active is None or not ready:
            return None
        return PhotoModelRef(
            revision_id=active.revision_id,
            weights_sha256=active.weights_sha256,
            method_version=active.method_version,
            class_ids={entry.aoi_id: entry.class_id for entry in active.classes if entry.aoi_id in ready},
        )
