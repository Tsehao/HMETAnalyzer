"""Photo-YOLO training in its own process.

Started as ``python -m headgaze_v01.application.aoi.photo_yolo.train_worker <job.json>``
in development, or ``HMETAnalyzer.exe --photo-yolo-train <job.json>`` in the
frozen app. The job directory holds ``out/`` (weights), ``config/`` (Ultralytics
settings), ``runs/`` (Ultralytics output), ``progress.json``, ``result.json``
and the worker log. Nothing here reads stdout or stderr.

Only the standard library, pydantic and the contracts are imported at module
level, so the parent watcher can start before torch or Ultralytics load.
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.application.aoi.photo_yolo.atomic import replace_file
from headgaze_v01.application.aoi.photo_yolo.contracts import (
    BASE_WEIGHTS_SHA256,
    SUPPORTED_ULTRALYTICS,
    TrainingSettings,
)

_EXIT_PARENT_GONE = 3
_SYNCHRONIZE = 0x00100000
_INFINITE = 0xFFFFFFFF
GENERIC_FAILURE = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO training failed. See the app log."))
_LOGGER = logging.getLogger("photo_yolo.worker")


class WorkerJob(BaseModel):
    """Everything the worker needs. Written by the service as ``job.json``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    parent_pid: int = Field(gt=0)
    base_weights: str
    settings: TrainingSettings
    class_ids: tuple[str, ...]
    disjoint_pairs: tuple[tuple[str, str], ...] = ()
    dataset_dir: str
    records: dict[str, dict[str, list[int]]]
    link_overrides: dict[str, str] = Field(default_factory=dict)
    worker_log: str


class WorkerResult(BaseModel):
    """Written as ``result.json``; ``train_seconds``, ``device`` and the version only on success."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    message: str = ""
    train_seconds: float | None = None
    device: str | None = None
    ultralytics_version: str | None = None


class StopTraining(RuntimeError):
    """A known reason to stop; the message is short and safe to show."""


# ------------------------------------------------------------- parent watch


def _exit_because_parent_gone() -> None:
    os._exit(_EXIT_PARENT_GONE)


def start_parent_watch(parent_pid: int) -> None:
    """Exit this process as soon as the parent process ends.

    On Windows the parent handle is opened here, once. If it cannot be opened,
    the parent is already gone (or cannot be watched), so the worker exits.
    """

    if sys.platform != "win32":
        def poll() -> None:
            while os.getppid() == parent_pid:
                time.sleep(1.0)
            _exit_because_parent_gone()

        threading.Thread(target=poll, daemon=True, name="photo-yolo-parent-watch").start()
        return

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    wait_for_object = kernel32.WaitForSingleObject
    wait_for_object.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait_for_object.restype = wintypes.DWORD

    handle = open_process(_SYNCHRONIZE, False, parent_pid)
    if not handle:
        _exit_because_parent_gone()

    def wait() -> None:
        wait_for_object(handle, _INFINITE)
        _exit_because_parent_gone()

    threading.Thread(target=wait, daemon=True, name="photo-yolo-parent-watch").start()


# ----------------------------------------------------------------- helpers


def _write_json_atomic(path: Path, payload: BaseModel | dict) -> None:
    text = payload.model_dump_json() if isinstance(payload, BaseModel) else json.dumps(payload)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    replace_file(temp, path)


def _open_worker_log(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _LOGGER.addHandler(handler)
    _LOGGER.setLevel(logging.INFO)
    _LOGGER.propagate = False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _block_network() -> None:
    """Refuse every non-local connection and every Ultralytics asset download."""

    import socket

    from ultralytics.utils import downloads

    local = {"127.0.0.1", "::1", "localhost", None, ""}

    def refuse(kind: str):
        raise ConnectionError(f"Network access is blocked during photo YOLO training ({kind}).")

    def host(address: object) -> object:
        return address[0] if isinstance(address, tuple) else address

    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def guarded_connect(self, address):
        return connect(self, address) if host(address) in local else refuse("connect")

    def guarded_connect_ex(self, address):
        return connect_ex(self, address) if host(address) in local else refuse("connect")

    def guarded_getaddrinfo(name, *args, **kwargs):
        return getaddrinfo(name, *args, **kwargs) if name in local else refuse("lookup")

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    socket.getaddrinfo = guarded_getaddrinfo
    downloads.safe_download = lambda *args, **kwargs: refuse("download")


def disjoint_matrix(class_ids: tuple[str, ...], pairs: tuple[tuple[str, str], ...]):
    """Symmetric (nc, nc) bool matrix from the AOI pairs recorded at export time."""

    import torch

    index = {aoi_id: position for position, aoi_id in enumerate(class_ids)}
    matrix = torch.zeros(len(class_ids), len(class_ids), dtype=torch.bool)
    for first, second in pairs:
        matrix[index[first], index[second]] = True
        matrix[index[second], index[first]] = True
    return matrix


# ----------------------------------------------------------------- trainer


def make_trainer(job: WorkerJob, job_dir: Path, on_epoch: Callable[[int], None], epochs_done: list[int]):
    """Ultralytics trainer for the photo model, with the rules of the reference run.

    Only the photo-specific parts are changed: the dataset, the partial loss,
    skipped validation and final eval, ``workers=0`` and the device choice.
    """

    import torch
    from ultralytics.models.yolo.segment import SegmentationTrainer
    from ultralytics.utils.torch_utils import unwrap_model

    from headgaze_v01.application.aoi.photo_yolo.partial_loss import (
        PartialSegmentLoss26,
        build_photo_dataset,
        make_partial_criterion,
    )

    names = {index: aoi_id for index, aoi_id in enumerate(job.class_ids)}
    dataset = Path(job.dataset_dir)
    data = {
        "path": str(dataset),
        "train": str(dataset / "images"),
        "val": str(dataset / "images"),
        "nc": len(names),
        "channels": 3,
        "names": names,
        "aoi_records": job.records,
    }
    disjoint = disjoint_matrix(job.class_ids, job.disjoint_pairs)
    builds = [0]

    class PhotoTrainer(SegmentationTrainer):
        def get_dataset(self):
            return dict(data)  # skips the checks that can download a font

        def build_dataset(self, img_path, mode="train", batch=None):
            if mode != "train":
                return super().build_dataset(img_path, mode, batch)
            # RAM cache: workers=0 would otherwise decode every full-size PNG again each epoch.
            return build_photo_dataset(img_path, imgsz=self.args.imgsz, batch_size=batch,
                                       hyp=self.args, data=self.data, cache="ram")

        def _build_train_pipeline(self):
            builds[0] += 1
            if builds[0] > 1:  # Ultralytics would halve the batch on out-of-memory
                raise StopTraining(QT_TRANSLATE_NOOP("HeadGazeCore", "Out of GPU memory. The batch size is not reduced automatically."))
            return super()._build_train_pipeline()

        def _handle_nan_recovery(self, epoch):
            if super()._handle_nan_recovery(epoch):
                raise StopTraining(QT_TRANSLATE_NOOP("HeadGazeCore", "The loss became NaN or infinite."))
            return False

        def validate(self):  # the default mAP counts unlabelled AOIs as errors
            return {}, 0.0

        def final_eval(self):  # last.pt is evaluated separately
            pass

        def read_results_csv(self):  # Ultralytics imports polars here; the release build excludes it
            return {}

    def on_start(trainer):
        model = unwrap_model(trainer.model)
        model.criterion = make_partial_criterion(model, disjoint)

    def on_epoch_end(trainer):
        criterion = unwrap_model(trainer.model).criterion
        if not all(type(getattr(criterion, b)) is PartialSegmentLoss26 for b in ("one2many", "one2one")):
            raise StopTraining(QT_TRANSLATE_NOOP("HeadGazeCore", "The partial loss was replaced during training."))
        epochs_done[0] += 1
        on_epoch(epochs_done[0])

    device = 0 if torch.cuda.is_available() else "cpu"
    trainer = PhotoTrainer(overrides=dict(
        model=job.base_weights, data="photo_yolo", epochs=job.settings.epochs, imgsz=job.settings.image_size,
        batch=job.settings.batch, device=device, seed=job.settings.seed,
        deterministic=True, amp=False, plots=False, val=False, patience=0, workers=0,
        project=str(job_dir / "runs"), name="train", exist_ok=False, overlap_mask=False,
        mosaic=0.0, mixup=0.0, cutmix=0.0, copy_paste=0.0, fliplr=0.0, flipud=0.0, verbose=False,
    ))
    trainer.add_callback("on_train_start", on_start)
    trainer.add_callback("on_train_epoch_end", on_epoch_end)
    return trainer


def _save_weights(last: Path, out_dir: Path) -> None:
    """Save the EMA weights of ``last.pt`` (written by this process) as safetensors."""

    import torch
    from safetensors.torch import save_file

    # Only the checkpoint this worker has just written is loaded; no project file is unpickled.
    checkpoint = torch.load(last, map_location="cpu", weights_only=False)
    model = checkpoint.get("ema") or checkpoint["model"]
    state = {key: value.detach().contiguous().cpu().clone() for key, value in model.state_dict().items()}
    out_dir.mkdir(parents=True, exist_ok=True)
    save_file(state, str(out_dir / "model.safetensors"), metadata={"format": "pt"})


def _run(job: WorkerJob, job_dir: Path) -> WorkerResult:
    import ultralytics
    import torch

    if ultralytics.__version__ != SUPPORTED_ULTRALYTICS:
        raise StopTraining(QT_TRANSLATE_NOOP("HeadGazeCore", "The installed Ultralytics version is not the supported one."))
    base = Path(job.base_weights)
    if not base.is_file() or _sha256(base) != BASE_WEIGHTS_SHA256:
        raise StopTraining(QT_TRANSLATE_NOOP("HeadGazeCore", "The base model file does not match the expected checksum."))

    epochs_done = [0]
    progress_path = job_dir / "progress.json"

    def on_epoch(done: int) -> None:
        _LOGGER.info("Epoch %d of %d finished", done, job.settings.epochs)
        _write_json_atomic(progress_path, {"epoch": done, "epochs": job.settings.epochs})

    trainer = make_trainer(job, job_dir, on_epoch, epochs_done)
    started = time.perf_counter()
    trainer.train()
    seconds = time.perf_counter() - started
    device = str(trainer.device)
    last = Path(trainer.last)
    if epochs_done[0] != job.settings.epochs or not last.is_file():
        raise StopTraining(QT_TRANSLATE_NOOP("HeadGazeCore", "Training did not finish every epoch."))
    _save_weights(last, job_dir / "out")
    del trainer
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return WorkerResult(ok=True, train_seconds=seconds, device=device, ultralytics_version=ultralytics.__version__)


def _failure_message(error: BaseException) -> str:
    if isinstance(error, StopTraining):
        return str(error)
    text = str(error).lower()
    if "out of memory" in text or type(error).__name__ == "OutOfMemoryError":
        return QT_TRANSLATE_NOOP("HeadGazeCore", "Out of GPU memory. Close other GPU programs and try again.")
    return GENERIC_FAILURE


def main(job_path: str | os.PathLike) -> int:
    job_file = Path(job_path).resolve()
    job_dir = job_file.parent
    try:
        job = WorkerJob.model_validate_json(job_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - nothing else can be read without the job
        _write_json_atomic(job_dir / "result.json", WorkerResult(ok=False, message=QT_TRANSLATE_NOOP("HeadGazeCore", "The training job is damaged.")))
        return 2

    start_parent_watch(job.parent_pid)  # before any slow import
    os.environ["YOLO_OFFLINE"] = "True"
    os.environ["YOLO_AUTOINSTALL"] = "False"
    os.environ["YOLO_CONFIG_DIR"] = str(job_dir / "config")
    (job_dir / "config").mkdir(parents=True, exist_ok=True)
    _open_worker_log(Path(job.worker_log))

    result: WorkerResult
    try:
        from headgaze_v01.application.asset_paths import prepare_ultralytics_import, set_third_party_link_overrides

        set_third_party_link_overrides(job.link_overrides)
        prepare_ultralytics_import()
        _block_network()
        result = _run(job, job_dir)
        _LOGGER.info("Training finished in %.1f s on %s", result.train_seconds or 0.0, result.device)
    except Exception as error:  # noqa: BLE001 - every failure must become a readable result
        _LOGGER.exception("Photo YOLO training failed")
        result = WorkerResult(ok=False, message=_failure_message(error))
    _write_json_atomic(job_dir / "result.json", result)
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
