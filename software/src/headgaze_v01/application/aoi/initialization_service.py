"""Initialization service for SAM segmentation and recording anchor creation."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any, Optional, Sequence
import numpy as np

from headgaze_v01.application.aoi.models import AoiAnchor, AoiReferenceRole
from headgaze_v01.application.aoi.rle import encode_mask
from headgaze_v01.application.aoi.sam_adapter import SamAdapterProtocol, RealSAM2Adapter
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore


class AoiInitializationService:
    def __init__(
        self,
        store: FilesystemStore,
        sam_adapter: Optional[SamAdapterProtocol] = None,
        sam2_checkpoint: Optional[str] = None,
    ) -> None:
        self._store = store
        # ``sam2_checkpoint`` is a verified settings import link; when unset the
        # adapter keeps its own environment-variable -> bundled default lookup.
        self._sam_adapter = sam_adapter or RealSAM2Adapter(
            checkpoint_path=sam2_checkpoint
        )

    @property
    def sam_adapter(self) -> SamAdapterProtocol:
        """Expose the configured runtime for truthful result metadata."""
        return self._sam_adapter

    def ensure_model_loaded(self, cancellation: Any = None) -> None:
        """Warm the SAM2 runtime once before the first user click.

        Thin delegation to the adapter's thread-safe preload entry point.
        Adapters without a lazy runtime (e.g. the geometric fallback) are
        treated as always ready.
        """
        ensure_loaded = getattr(self._sam_adapter, "ensure_loaded", None)
        if ensure_loaded is None:
            return
        ensure_loaded(cancellation)

    @property
    def sam_model_state(self) -> dict:
        """Read-only SAM runtime state: ``{"state": str, "error": str | None}``."""
        adapter = self._sam_adapter
        state = getattr(adapter, "load_state", None)
        error = getattr(adapter, "last_error", None)
        return {
            "state": str(state) if state is not None else "ready",
            "error": str(error) if error is not None else None,
        }

    def segment_image(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> str:
        """
        Run SAM segmentation on provided image matrix and return RLE string.
        """
        mask = self._sam_adapter.segment_image_prompt(
            image_rgb, points=points, point_labels=point_labels, bbox=bbox
        )
        return encode_mask(mask)

    def _anchors_json(self, project_id: str, recording_id: str) -> Path:
        rec_path = self._store.recording_path(project_id, recording_id)
        aoi_dir = rec_path / "derived" / "aoi"
        aoi_dir.mkdir(parents=True, exist_ok=True)
        return aoi_dir / "anchors.json"

    def list_anchors(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str | None = None,
    ) -> list[AoiAnchor]:
        path = self._anchors_json(project_id, recording_id)
        if not path.exists():
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            anchors = [AoiAnchor.model_validate(item) for item in data]
            if analysis_source_id is None:
                return anchors
            source_id = str(analysis_source_id or "original_scene")
            return [
                anchor
                for anchor in anchors
                if str(getattr(anchor, "analysis_source_id", "original_scene") or "original_scene")
                == source_id
            ]
        except Exception:
            return []

    def set_anchor(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        *,
        frame_time_us: Optional[int] = None,
        anchor_id: Optional[str] = None,
        variant_id: Optional[str] = None,
        reference_id: Optional[str] = None,
        reference_role: Optional[AoiReferenceRole] = None,
        localization_method: Optional[str] = None,
        localization_score: Optional[float] = None,
        source_recording_id: Optional[str] = None,
        source_frame_idx: Optional[int] = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
        video_identity_key: Optional[str] = None,
        derived_from_anchor_id: Optional[str] = None,
        reference_origin_source_id: Optional[str] = None,
        reuse_reason: Optional[str] = None,
        rebound_at_utc: Optional[str] = None,
    ) -> AoiAnchor:
        source_id = str(analysis_source_id or "original_scene")
        anchors = self.list_anchors(project_id, recording_id)
        anchor = AoiAnchor(
            aoi_id=aoi_id,
            recording_id=recording_id,
            frame_idx=frame_idx,
            mask_rle=mask_rle,
            frame_time_us=frame_time_us,
            anchor_id=anchor_id or f"ANCHOR_{uuid.uuid4().hex[:8].upper()}",
            variant_id=variant_id,
            reference_id=reference_id,
            reference_role=reference_role,
            localization_method=localization_method,
            localization_score=localization_score,
            source_recording_id=source_recording_id,
            source_frame_idx=source_frame_idx,
            analysis_source_id=source_id,
            analysis_source_kind=str(analysis_source_kind or "original_scene"),
            source_video_sha256=source_video_sha256,
            transfer_run_id=transfer_run_id,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
            video_identity_key=video_identity_key,
            derived_from_anchor_id=derived_from_anchor_id,
            reference_origin_source_id=reference_origin_source_id,
            reuse_reason=reuse_reason,
            rebound_at_utc=rebound_at_utc,
        )

        # Original and synced external anchors coexist in one recording file;
        # replacing one source must never silently delete the other source's
        # user-authored seed.
        updated = [
            a
            for a in anchors
            if not (
                a.aoi_id == aoi_id
                and str(getattr(a, "analysis_source_id", "original_scene") or "original_scene")
                == source_id
            )
        ]
        updated.append(anchor)

        path = self._anchors_json(project_id, recording_id)
        tmp_path = path.parent / "anchors.json.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump([a.model_dump(mode="json") for a in updated], f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)

        return anchor

    def get_anchor(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        analysis_source_id: str | None = None,
    ) -> Optional[AoiAnchor]:
        for a in self.list_anchors(project_id, recording_id, analysis_source_id):
            if a.aoi_id == aoi_id:
                return a
        return None
