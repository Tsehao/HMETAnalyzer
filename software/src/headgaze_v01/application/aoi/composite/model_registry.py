"""Registry of locally available pretrained YOLO model assets."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

from headgaze_v01.application.model_asset_import_service import ASSET_KEY_BDD100K_YOLO


class ModelAssetNotFoundError(FileNotFoundError):
    """Raised when a requested model checkpoint is missing on the local system."""


@dataclass(frozen=True)
class PretrainedModelInfo:
    asset_id: str
    name: str
    task: str  # "detect" | "segment"
    revision: str
    checkpoint_rel_path: str
    class_names: tuple[str, ...]
    description: str


@dataclass(frozen=True)
class ResolvedPretrainedModel:
    info: PretrainedModelInfo
    checkpoint_path: Path
    sha256: str


BDD100K_YOLO26S_CLASSES = (
    "person",
    "rider",
    "car",
    "truck",
    "bus",
    "train",
    "motor",
    "bike",
    "traffic light",
    "traffic sign",
)

DEFAULT_MODELS: dict[str, PretrainedModelInfo] = {
    "bdd100k_yolo26s_det": PretrainedModelInfo(
        asset_id="bdd100k_yolo26s_det",
        name="BDD100K YOLO26s Detection",
        task="detect",
        revision="main",
        checkpoint_rel_path="assets/checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt",
        class_names=BDD100K_YOLO26S_CLASSES,
        description="BDD100K 10-class autonomous driving detection model",
    ),
}


class PretrainedYoloModelRegistry:
    """Manages registered pretrained YOLO models without automatic internet downloads."""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        *,
        overrides: Optional[Mapping[str, str | Path]] = None,
    ) -> None:
        self._root_dir_custom = root_dir is not None
        self._root_dir = root_dir or Path(__file__).resolve().parents[6]
        self._overrides = {
            str(key): Path(str(val)) for key, val in dict(overrides or {}).items()
        }
        self._models = dict(DEFAULT_MODELS)

    def list_models(self) -> tuple[PretrainedModelInfo, ...]:
        return tuple(self._models.values())

    def get_info(self, asset_id: str) -> PretrainedModelInfo:
        if asset_id not in self._models:
            raise KeyError(f"Pretrained model asset '{asset_id}' is not registered.")
        return self._models[asset_id]

    def resolve(self, asset_id: str) -> ResolvedPretrainedModel:
        info = self.get_info(asset_id)
        candidates: list[Path] = []
        if asset_id == "bdd100k_yolo26s_det":
            linked = self._overrides.get(ASSET_KEY_BDD100K_YOLO)
            if linked is not None and str(linked).strip():
                candidates.append(linked.expanduser().resolve())
        candidates.extend(
            [
                self._root_dir / info.checkpoint_rel_path,
                self._root_dir / "software" / info.checkpoint_rel_path,
            ]
        )
        if not self._root_dir_custom:
            try:
                from headgaze_v01.application.asset_paths import software_root

                candidates.append(software_root() / info.checkpoint_rel_path)
            except Exception:
                pass

        chk_path = next((p for p in candidates if p.is_file()), candidates[0])
        if not chk_path.is_file():
            raise ModelAssetNotFoundError(
                f"Model asset '{asset_id}' checkpoint not found at: {chk_path}. "
                "Download or supply the checkpoint file to run inference."
            )
        sha256 = hashlib.sha256(chk_path.read_bytes()).hexdigest()
        return ResolvedPretrainedModel(
            info=info,
            checkpoint_path=chk_path,
            sha256=sha256,
        )
