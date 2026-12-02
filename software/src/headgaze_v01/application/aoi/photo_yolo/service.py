"""Photo-YOLO training: export the photos, run one worker process, publish the result.

Training runs in its own process so that cancelling or crashing it cannot take the
app down. The GPU gate keeps training apart from mapping. Only the worker writes
the weights; this service checks the worker's result before it publishes anything.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

import headgaze_v01
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.asset_paths import get_third_party_link_overrides, software_root
from headgaze_v01.application.aoi.library_service import AoiLibraryService
from headgaze_v01.application.aoi.models import AoiDefinition
from headgaze_v01.application.aoi.photo_yolo.contracts import (
    BASE_WEIGHTS_SHA256,
    METHOD_VERSION,
    SUPPORTED_ULTRALYTICS,
    PhotoModelClass,
    PhotoModelManifest,
    PhotoModelRef,
    PhotoModelStatus,
    TrainingSettings,
)
from headgaze_v01.application.aoi.photo_yolo.dataset import collect_classes, export_dataset
from headgaze_v01.application.aoi.photo_yolo.model_runtime import PhotoYoloDetector
from headgaze_v01.application.aoi.photo_yolo.preview import load_preview
from headgaze_v01.application.aoi.photo_yolo.model_store import PhotoModelStore, new_revision_id
from headgaze_v01.application.aoi.photo_yolo.train_worker import GENERIC_FAILURE, WorkerJob, WorkerResult
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore

_LOGGER = logging.getLogger(__name__)
WORKER_POLL_SECONDS = 0.5
TERMINATE_WAIT_SECONDS = 5.0
_WEIGHTS_NAME = "model.safetensors"
_TEXT_PREPARING = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Preparing photos"))
_TEXT_TRAINING = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Training the photo YOLO model"))
_TEXT_SAVING = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Saving the model"))
_TEXT_DONE = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Done"))


def worker_command(job_path: Path) -> list[str]:
    """Command line of the training worker: the app itself when frozen, else the module."""

    if getattr(sys, "frozen", False):
        return [sys.executable, "--photo-yolo-train", str(job_path)]
    return [sys.executable, "-m", "headgaze_v01.application.aoi.photo_yolo.train_worker", str(job_path)]


def _busy_error() -> HeadGazeError:
    return HeadGazeError(
        ErrorCode.INVALID_ARGUMENT,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Another GPU job is running. Wait for it to finish, then try again.")),
        recoverable=True,
    )


class GpuJobGate:
    """Training runs alone. Mappings may run together, but never while training runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._training = False
        self._mappings = 0

    @contextmanager
    def training(self) -> Iterator[None]:
        with self._lock:
            if self._training or self._mappings:
                raise _busy_error()
            self._training = True
        try:
            yield
        finally:
            with self._lock:
                self._training = False

    @contextmanager
    def mapping(self) -> Iterator[None]:
        with self._lock:
            if self._training:
                raise _busy_error()
            self._mappings += 1
        try:
            yield
        finally:
            with self._lock:
                self._mappings -= 1


# One gate for the whole process: every engine (one per open project) shares it.
PROCESS_GPU_GATE = GpuJobGate()


def _cancel_requested(cancellation: object | None) -> bool:
    if cancellation is None:
        return False
    for name in ("is_cancel_requested", "is_cancelled"):
        value = getattr(cancellation, name, None)
        if value is None:
            continue
        return bool(value()) if callable(value) else bool(value)
    return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _log_tail(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return "(no worker log)"


def _user_message(text: str) -> str:
    """A worker message is shown only when it has no path or traceback in it."""

    if not text or any(marker in text for marker in ("\\", "/", "Traceback", ".py")):
        return GENERIC_FAILURE
    return text


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=TERMINATE_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _worker_env() -> dict[str, str]:
    env = dict(os.environ)
    env["HMET_ASSET_ROOT"] = str(software_root())
    if not getattr(sys, "frozen", False):
        src = str(Path(headgaze_v01.__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join(part for part in (src, env.get("PYTHONPATH", "")) if part)
    return env


def _read_progress_epoch(path: Path, fallback: int) -> int:
    try:
        return int(json.loads(path.read_text(encoding="utf-8"))["epoch"])
    except (OSError, ValueError, KeyError, TypeError):
        return fallback


class PhotoYoloService:
    def __init__(
        self,
        store: FilesystemStore,
        library_service: AoiLibraryService,
        base_weights_resolver: Callable[[], Path],
        gpu_gate: GpuJobGate,
    ) -> None:
        self._store = store
        self._library = library_service
        self._base_weights = base_weights_resolver
        self._gate = gpu_gate
        self._models = PhotoModelStore(store)

    def status(self, project_id: str, aois: list[AoiDefinition], aoi_ids=None) -> PhotoModelStatus:
        return self._models.status(project_id, aois, aoi_ids)

    def resolve_ref(self, project_id: str, aois: list[AoiDefinition]) -> Optional[PhotoModelRef]:
        return self._models.resolve_ref(project_id, aois)

    def open_for_plan(self, project_id: str, ref: PhotoModelRef) -> tuple[PhotoModelManifest, Path]:
        """Load the frozen revision and check it against the plan; returns the manifest and verified weights."""
        manifest = self._models.load_manifest(project_id, ref.revision_id)
        by_aoi = {entry.aoi_id: entry.class_id for entry in manifest.classes}
        same_classes = all(by_aoi.get(aoi_id) == class_id for aoi_id, class_id in ref.class_ids.items())
        if manifest.weights_sha256 != ref.weights_sha256 or manifest.method_version != ref.method_version or not same_classes:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The photo model changed after the plan was prepared. Prepare the plan again.")),
                recoverable=True,
            )
        return manifest, self._models.verify_weights(project_id, manifest)

    def open_revision(self, project_id: str, revision_id: str) -> tuple[PhotoModelManifest, Path]:
        """Manifest and verified weights of one revision (used by the preview)."""
        manifest = self._models.load_manifest(project_id, revision_id)
        return manifest, self._models.verify_weights(project_id, manifest)

    def preview_for(self, project_id: str, revision_id: str) -> Optional[dict]:
        """Saved preview of a revision with absolute image paths; None when missing or damaged."""
        try:
            return load_preview(self._models.revision_dir(project_id, revision_id), revision_id)
        except HeadGazeError:
            return None

    def load_detector(self, manifest: PhotoModelManifest, weights: Path):
        """Build the detector for a verified revision; the caller drops it when the pass ends."""
        return PhotoYoloDetector.load(manifest, weights, self._base_weights())

    def confirm(self, project_id: str, revision_id: str) -> PhotoModelManifest:
        return self._models.confirm(project_id, revision_id)

    def discard(self, project_id: str, revision_id: str) -> None:
        self._models.discard(project_id, revision_id)

    def train(
        self,
        project_id: str,
        *,
        assume_no_overlap: bool,
        progress: Callable[[int, int, str], None] | None = None,
        cancellation: object | None = None,
        settings: TrainingSettings = TrainingSettings(),
    ) -> PhotoModelManifest:
        with self._gate.training():
            self._models.remove_old_staging(project_id)
            staging = self._models.new_staging_dir(project_id)
            try:
                return self._train_in(
                    project_id,
                    staging,
                    assume_no_overlap=assume_no_overlap,
                    progress=progress,
                    cancellation=cancellation,
                    settings=settings,
                )
            finally:
                shutil.rmtree(staging, ignore_errors=True)

    def _train_in(
        self,
        project_id: str,
        staging: Path,
        *,
        assume_no_overlap: bool,
        progress: Callable[[int, int, str], None] | None,
        cancellation: object | None,
        settings: TrainingSettings,
    ) -> PhotoModelManifest:
        total = settings.epochs + 2

        def report(done: int, text: CoreText) -> None:
            if callable(progress):
                progress(done, total, text)

        def check() -> None:
            if _cancel_requested(cancellation):
                raise HeadGazeError(ErrorCode.JOB_CANCELLED, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO training was cancelled.")), recoverable=True)

        report(0, _TEXT_PREPARING)
        aois = self._library.list_aois(project_id)
        classes = collect_classes(aois)
        if not classes:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No photo AOI is ready for training.")))
        for item in classes:
            if item.photo_count == 0:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo AOI '{name}' has no photos."), name=item.name),
                )
        exported = export_dataset(
            self._store.project_path(project_id),
            classes,
            aois,
            staging / "dataset",
            assume_no_overlap=assume_no_overlap,
            check_cancelled=check,
        )
        check()
        base = Path(self._base_weights())
        if not base.is_file():
            raise HeadGazeError(ErrorCode.REQUIRED_FILE_MISSING, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The base photo YOLO model is missing.")))
        job = WorkerJob(
            parent_pid=os.getpid(),
            base_weights=str(base),
            settings=settings,
            class_ids=tuple(item.aoi_id for item in classes),
            disjoint_pairs=exported.disjoint_pairs,
            dataset_dir=str(staging / "dataset"),
            records=exported.records,
            link_overrides={key: str(value) for key, value in get_third_party_link_overrides().items()},
            worker_log=str(staging / "worker.log"),
        )
        job_path = staging / "job.json"
        job_path.write_text(job.model_dump_json(indent=2), encoding="utf-8")

        # The worker's stdout and stderr go to a file; they may be missing in the frozen app.
        with open(staging / "process.log", "ab") as sink:
            process = subprocess.Popen(
                worker_command(job_path),
                cwd=str(staging),
                env=_worker_env(),
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        try:
            self._follow(process, staging, total, report, check)
        finally:
            _stop(process)

        result = self._read_result(staging)
        if result is None:
            _LOGGER.error(
                "Photo YOLO worker ended with code %s and no result.\nOutput:\n%s\nWorker log:\n%s",
                process.returncode,
                _log_tail(staging / "process.log"),
                _log_tail(staging / "worker.log"),
            )
            raise HeadGazeError(ErrorCode.INTERNAL_ERROR, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO training stopped unexpectedly.")), recoverable=True)
        if not result.ok:
            _LOGGER.error("Photo YOLO worker failed: %s. Log:\n%s", result.message, _log_tail(staging / "worker.log"))
            raise HeadGazeError(ErrorCode.INTERNAL_ERROR, _user_message(result.message), recoverable=True)
        if (
            result.ultralytics_version != SUPPORTED_ULTRALYTICS
            or not result.device
            or result.train_seconds is None
            or not math.isfinite(result.train_seconds)
            or result.train_seconds < 0
        ):
            _LOGGER.error("Photo YOLO worker returned an unexpected result: %s", result.model_dump_json())
            raise HeadGazeError(ErrorCode.INTERNAL_ERROR, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO training returned an unexpected result.")), recoverable=True)
        out_dir = staging / "out"
        weights = out_dir / _WEIGHTS_NAME
        if not weights.is_file():
            raise HeadGazeError(ErrorCode.REQUIRED_FILE_MISSING, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO training did not save the model.")))

        report(settings.epochs + 1, _TEXT_SAVING)
        check()
        manifest = PhotoModelManifest(
            revision_id=new_revision_id(),
            method_version=METHOD_VERSION,
            project_id=project_id,
            created_at_utc=datetime.now(timezone.utc).isoformat(),
            base_weights_sha256=BASE_WEIGHTS_SHA256,
            ultralytics_version=result.ultralytics_version,
            settings=settings,
            classes=tuple(
                PhotoModelClass(
                    class_id=index,
                    aoi_id=item.aoi_id,
                    aoi_name=item.name,
                    content_sha256=item.content_sha256,
                    photo_count=item.photo_count,
                )
                for index, item in enumerate(classes)
            ),
            disjoint_pairs=exported.disjoint_pairs,
            image_count=exported.image_count,
            train_seconds=result.train_seconds,
            device=result.device,
            weights_sha256=_sha256(weights),
        )
        check()
        self._models.publish(project_id, out_dir, manifest)
        self._models.discard_unconfirmed_except(project_id, manifest.revision_id)
        report(total, _TEXT_DONE)
        return manifest

    def _follow(self, process: subprocess.Popen, staging: Path, total: int, report, check) -> None:
        """Wait for the worker, reporting epochs and honouring cancellation."""

        last_epoch = 0
        while process.poll() is None:
            check()
            epoch = _read_progress_epoch(staging / "progress.json", last_epoch)
            if epoch > last_epoch:
                last_epoch = epoch
                report(epoch, _TEXT_TRAINING)
            time.sleep(WORKER_POLL_SECONDS)
        check()
        epoch = _read_progress_epoch(staging / "progress.json", last_epoch)
        if epoch > last_epoch:
            report(epoch, _TEXT_TRAINING)

    @staticmethod
    def _read_result(staging: Path) -> Optional[WorkerResult]:
        path = staging / "result.json"
        if not path.is_file():
            return None
        try:
            return WorkerResult.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _LOGGER.error("Photo YOLO worker result is unreadable.")
            return None
