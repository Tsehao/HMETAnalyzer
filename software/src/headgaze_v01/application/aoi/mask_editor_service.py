"""Backend-neutral AOI mask preview/acceptance service."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from headgaze_v01.application.aoi.models import EditedSeedMask
from headgaze_v01.application.aoi.rle import encode_mask
from headgaze_v01.application.aoi.sam_adapter import SamAdapterProtocol
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import ensure_path_budget


class MaskEditorService:
    """Use the configured SAM/SAM2 adapter without coupling Review to its UI."""

    def __init__(self, store: FilesystemStore, sam_adapter: SamAdapterProtocol) -> None:
        self._store = store
        self._sam_adapter = sam_adapter

    def preview(
        self,
        image_rgb: np.ndarray,
        *,
        frame_index: int,
        aoi_id: str,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
        source_method: str,
    ) -> EditedSeedMask:
        mask = np.asarray(
            self._sam_adapter.segment_image_prompt(
                image_rgb,
                points=points,
                point_labels=point_labels,
                bbox=bbox,
            )
        )
        if mask.ndim != 2 or mask.shape != image_rgb.shape[:2]:
            raise ValueError("SAM mask dimensions do not match the source frame")
        if not np.any(mask > 0):
            raise ValueError("SAM returned an empty mask")
        return EditedSeedMask(
            seed_id=f"SEED_{new_ulid()}",
            frame_index=frame_index,
            aoi_id=aoi_id,
            mask_rle=encode_mask((mask > 0).astype(np.uint8)),
            mask_width=int(mask.shape[1]),
            mask_height=int(mask.shape[0]),
            source_method=source_method,
        )

    def accept_seed(
        self,
        project_id: str,
        recording_id: str,
        seed: EditedSeedMask,
    ) -> str:
        accepted = seed.model_copy(update={"accepted": True})
        if (
            not seed.seed_id
            or seed.seed_id in {".", ".."}
            or any(char in seed.seed_id for char in "/\\<>:\"|?*")
            or any(ord(char) < 32 for char in seed.seed_id)
        ):
            raise ValueError("seed_id must be a safe filesystem path component")
        relative = Path("derived") / "aoi" / "review" / "seeds" / f"{seed.seed_id}.json"
        valid_project_id = self._store._validated_project_id(project_id)
        valid_recording_id = self._store._validated_recording_id(recording_id)
        planned_recording = (
            self._store.workspace_root
            / "projects"
            / valid_project_id
            / "recordings"
            / valid_recording_id
        )
        path = planned_recording / relative
        ensure_path_budget(
            (
                planned_recording,
                path,
                path.parent / f".tmp_12345678.tmp{path.suffix}",
            ),
            operation="save AOI mask editor seed",
        )
        path = self._store.recording_path(valid_project_id, valid_recording_id) / relative
        self._store.write_json_atomic(path, accepted)
        return relative.as_posix()

    def load_seed(self, project_id: str, recording_id: str, reference: str) -> EditedSeedMask:
        relative = Path(reference)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("seed reference must stay inside the recording")
        path = self._store.recording_path(project_id, recording_id) / relative
        seed = self._store.read_json_model(path, EditedSeedMask)
        if not seed.accepted:
            raise ValueError("seed mask has not been accepted")
        return seed
