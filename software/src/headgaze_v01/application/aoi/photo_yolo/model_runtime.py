"""Load a photo-YOLO revision for prediction. torch and Ultralytics are imported lazily.

The weights are a safetensors file. They are loaded into a network built from the
software's own base model definition, with ``strict=True``. No file from the project
is unpickled.
"""

from __future__ import annotations

import hashlib
import logging
import os
from copy import deepcopy
from pathlib import Path
from typing import Sequence

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.photo_yolo.contracts import (
    BASE_WEIGHTS_SHA256,
    SUPPORTED_ULTRALYTICS,
    PhotoModelManifest,
)
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

_LOGGER = logging.getLogger(__name__)
_CONFIDENCE = 0.25


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_runtime():
    """Offline setup first, then the imports: Ultralytics is importable only after this in the release."""

    from headgaze_v01.application.asset_paths import prepare_ultralytics_import

    os.environ.setdefault("YOLO_OFFLINE", "True")
    prepare_ultralytics_import()
    try:
        import ultralytics
        from safetensors.torch import load_file
        from ultralytics import YOLO
        from ultralytics.nn.tasks import SegmentationModel
    except ImportError as error:
        _LOGGER.error("Ultralytics or safetensors could not be imported: %r", error)
        raise HeadGazeError(
            ErrorCode.OPTIONAL_DEPENDENCY_MISSING,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Ultralytics could not be imported, so the photo model cannot run.")),
        ) from error
    return ultralytics, load_file, YOLO, SegmentationModel


class PhotoYoloDetector:
    """A photo-YOLO model: class ids map to AOI ids, predictions are per frame."""

    def __init__(self, yolo, image_size: int) -> None:
        self._yolo = yolo
        self._image_size = image_size

    @classmethod
    def load(cls, manifest: PhotoModelManifest, weights_path: Path, base_weights_path: Path) -> "PhotoYoloDetector":
        if not Path(base_weights_path).is_file() or _sha256(Path(base_weights_path)) != BASE_WEIGHTS_SHA256:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The base photo model does not match its checksum.")),
            )
        if not Path(weights_path).is_file() or _sha256(Path(weights_path)) != manifest.weights_sha256:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO weights do not match the manifest.")),
            )
        ultralytics, load_file, YOLO, SegmentationModel = _load_runtime()
        if ultralytics.__version__ != SUPPORTED_ULTRALYTICS or manifest.ultralytics_version != SUPPORTED_ULTRALYTICS:
            raise HeadGazeError(
                ErrorCode.OPTIONAL_DEPENDENCY_MISSING,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The installed Ultralytics version does not match the photo model.")),
            )

        wrapper = YOLO(str(base_weights_path))
        base = wrapper.model
        net = SegmentationModel(deepcopy(base.yaml), ch=3, nc=len(manifest.classes), verbose=False)
        # Training builds the network the same way: Ultralytics keeps the source width of the
        # classification branch (cv3) when it loads the base model, so the head must match it.
        net.load(base, verbose=False)
        net.load_state_dict(load_file(str(weights_path), device="cpu"), strict=True)
        net.names = {entry.class_id: entry.aoi_id for entry in manifest.classes}
        net.args = dict(getattr(base, "args", {}))
        net.task = "segment"
        net.eval()
        # Replacing the module on the wrapper; the predictor is rebuilt on the next call.
        wrapper.model = net
        wrapper.task = "segment"
        wrapper.predictor = None
        return cls(wrapper, manifest.settings.image_size)

    def predict(self, frames: Sequence, *, conf: float = _CONFIDENCE):
        """Predict on BGR frames, one result per frame, in the same order."""

        frames = list(frames)
        if not frames:
            return []
        results = self._yolo.predict(
            frames,
            conf=conf,
            imgsz=self._image_size,
            retina_masks=True,
            batch=len(frames),
            verbose=False,
        )
        if len(results) != len(frames):
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Photo YOLO returned a different number of results.")),
            )
        return results
