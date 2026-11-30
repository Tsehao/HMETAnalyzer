"""Canonical mapping rows, frames and PNG mask decoding.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from pathlib import Path
import numpy as np
from headgaze_v01 import HeadGazeEngine
from hmet_analyzer.application.dto.review import MappingFrameStateView, MappingMaskView


class MappingCanonicalMixin:
    """Canonical mapping rows, frames and PNG mask decoding."""

    @staticmethod
    def _mapping_entry_source_provenance(
        entry: dict[str, object] | None,
    ) -> dict[str, object]:
        """Project one persisted mapping run's immutable source pin.

        Mapping frame data crosses into Qt as a DTO, so it must carry the
        same source identity as the run manifest that produced its masks and
        annotations.  Missing fields intentionally retain the original-scene
        defaults; an external page then rejects the payload instead of
        guessing which source it belongs to.
        """
        payload = entry.get("payload") if isinstance(entry, dict) else None
        payload = payload if isinstance(payload, dict) else {}
        return {
            "analysis_source_id": str(
                payload.get("analysis_source_id") or "original_scene"
            ).strip()
            or "original_scene",
            "analysis_source_kind": str(
                payload.get("analysis_source_kind") or "original_scene"
            ).strip()
            or "original_scene",
            "source_video_sha256": (
                str(payload.get("source_video_sha256") or "").strip() or None
            ),
            "transfer_run_id": (
                str(payload.get("transfer_run_id") or "").strip() or None
            ),
            "alignment_id": (
                str(payload.get("alignment_id") or "").strip() or None
            ),
            "event_projection_id": (
                str(payload.get("event_projection_id") or "").strip() or None
            ),
            "source_manifest_sha256": (
                str(payload.get("source_manifest_sha256") or "").strip() or None
            ),
        }

    @staticmethod
    def _mapping_mask_from_png(
        path: Path,
        *,
        aoi_id: str,
        label: str | None,
        color_hex: str,
    ) -> MappingMaskView | None:
        measured = HeadGazeEngine.read_review_png_mask_rle(path)
        if measured is None:
            return None
        width, height, rle_counts = measured
        return MappingMaskView(
            aoi_id=str(aoi_id),
            mask_rle=rle_counts,
            mask_width=width,
            mask_height=height,
            label=label,
            color_hex=str(color_hex or "#3B82F6"),
        )

    @classmethod
    def _mapping_canonical_path(
        cls,
        entry: dict[str, object],
        key: str,
        filename: str,
    ) -> Path | None:
        """Resolve one canonical artifact while keeping it run-local."""

        run_dir = Path(str(entry.get("run_dir") or "")).resolve()
        if not run_dir.is_dir():
            return None
        payload = entry.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        canonical = payload.get("canonical_artifacts")
        canonical = canonical if isinstance(canonical, dict) else {}
        artifacts = payload.get("artifacts")
        artifacts = artifacts if isinstance(artifacts, dict) else {}
        raw = canonical.get(key) or artifacts.get(key)
        candidate = Path(str(raw)) if raw else run_dir / filename
        if not candidate.is_absolute():
            candidate = run_dir / candidate
        candidate = candidate.resolve()
        if not cls._path_is_under(candidate, run_dir):
            return None
        return candidate

    @staticmethod
    def _mapping_row_text(row: dict[str, object], name: str) -> str:
        value = row.get(name)
        if value is None:
            return ""
        return str(value).strip()

    @staticmethod
    def _mapping_row_float(row: dict[str, object], name: str) -> float | None:
        value = row.get(name)
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if np.isfinite(result) else None

    @staticmethod
    def _mapping_row_bool(row: dict[str, object], name: str, default: bool = False) -> bool:
        value = row.get(name)
        if isinstance(value, bool):
            return value
        if value is None:
            return default
        return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}

    @classmethod
    def _mapping_canonical_rows(
        cls,
        path: Path | None,
        frame_index: int,
    ) -> list[dict[str, object]] | None:
        """Read one frame from a canonical Parquet file.

        ``None`` means the canonical artifact is absent/unreadable, allowing
        the compatibility PNG path.  An empty list means the artifact was
        valid but contains no row for this frame; callers must preserve that
        distinction so a persisted UNAVAILABLE row blocks PNG fallback.
        """

        return HeadGazeEngine.read_review_canonical_frame_rows(path, frame_index)

    @classmethod
    def _mapping_canonical_frame(
        cls,
        entry: dict[str, object],
        frame_index: int,
        *,
        aoi_id: str,
        label: str | None,
        color_hex: str,
    ) -> tuple[MappingFrameStateView, MappingMaskView | None, bool]:
        """Return canonical state/mask for one frame, if the state exists."""

        frame_path = cls._mapping_canonical_path(
            entry,
            "propagation_frames_parquet",
            "propagation_frames.parquet",
        )
        state_rows = cls._mapping_canonical_rows(frame_path, frame_index)
        if state_rows is None:
            return MappingFrameStateView(aoi_id=aoi_id), None, False
        requested_aoi = str(aoi_id or "").strip()
        matching_rows = [
            row
            for row in state_rows
            if not requested_aoi
            or not cls._mapping_row_text(row, "aoi_id")
            or cls._mapping_row_text(row, "aoi_id") == requested_aoi
        ]
        if not matching_rows:
            # A valid canonical file with no row for this AOI/frame is still
            # authoritative: treat the missing row as an unavailable state
            # instead of reviving a stale compatibility PNG.
            return (
                MappingFrameStateView(
                    aoi_id=requested_aoi or "__aoi__",
                    overlay_state="UNAVAILABLE",
                    reason="canonical_state_row_missing",
                    mask_available=False,
                    mask_source="canonical",
                ),
                None,
                True,
            )
        state_row = matching_rows[0]
        state = cls._mapping_row_text(state_row, "overlay_state").upper() or "UNAVAILABLE"
        mask_available = cls._mapping_row_bool(state_row, "mask_available")
        confidence = cls._mapping_row_float(state_row, "propagation_confidence")
        reason = (
            cls._mapping_row_text(state_row, "reason")
            or cls._mapping_row_text(state_row, "propagation_reason")
            or None
        )
        mask_source = cls._mapping_row_text(state_row, "mask_source") or None
        reference = cls._mapping_row_text(state_row, "mask_ref")

        mask: MappingMaskView | None = None
        if mask_available and reference and state != "UNAVAILABLE":
            mask_path = cls._mapping_canonical_path(entry, "masks_parquet", "masks.parquet")
            mask_rows = cls._mapping_canonical_rows(mask_path, frame_index)
            if mask_rows is not None:
                mask_row = next(
                    (
                        row
                        for row in mask_rows
                        if cls._mapping_row_text(row, "mask_ref") == reference
                    ),
                    None,
                )
                if mask_row is None:
                    mask_row = next(
                        (
                            row
                            for row in mask_rows
                            if cls._mapping_row_text(row, "aoi_id") == requested_aoi
                        ),
                        None,
                    )
                if mask_row is not None:
                    rle = cls._mapping_row_text(mask_row, "rle_counts")
                    try:
                        width = int(mask_row.get("mask_width") or 0)
                        height = int(mask_row.get("mask_height") or 0)
                    except (TypeError, ValueError):
                        width = height = 0
                    if rle and width > 0 and height > 0:
                        mask = MappingMaskView(
                            aoi_id=requested_aoi or cls._mapping_row_text(mask_row, "aoi_id") or "__aoi__",
                            mask_rle=rle,
                            mask_width=width,
                            mask_height=height,
                            label=label,
                            color_hex=color_hex,
                            overlay_state=state,
                            propagation_confidence=(
                                confidence
                                if confidence is not None
                                else cls._mapping_row_float(mask_row, "propagation_confidence")
                            ),
                            reason=reason
                            or cls._mapping_row_text(mask_row, "propagation_reason")
                            or None,
                            mask_source=mask_source
                            or cls._mapping_row_text(mask_row, "mask_source")
                            or None,
                        )
        if mask_available and mask is None:
            mask_available = False
            reason = reason or "canonical_mask_row_missing"
        return (
            MappingFrameStateView(
                aoi_id=requested_aoi or "__aoi__",
                overlay_state=state,
                propagation_confidence=confidence,
                reason=reason,
                mask_available=mask_available,
                mask_source=mask_source,
            ),
            mask,
            True,
        )

    @staticmethod
    def _mapping_mask_dir(
        entry: dict[str, object],
        name: str,
        payload_key: str,
    ) -> Path:
        run_dir = Path(str(entry["run_dir"]))
        local = run_dir / name
        if local.is_dir():
            return local
        payload = entry.get("payload")
        if isinstance(payload, dict):
            raw = payload.get(payload_key)
            if raw:
                candidate = Path(str(raw))
                if candidate.is_dir():
                    return candidate
            artifacts = payload.get("artifacts")
            if isinstance(artifacts, dict):
                raw = artifacts.get(payload_key)
                if raw:
                    candidate = Path(str(raw))
                    if candidate.is_dir():
                        return candidate
        return local
