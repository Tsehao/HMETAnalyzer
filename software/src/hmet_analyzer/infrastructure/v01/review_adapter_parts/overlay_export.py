"""Mapping overlay video export.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from pathlib import Path
from headgaze_v01.api.errors import HeadGazeError
from hmet_analyzer.application.dto.review import MappingOverlayExportView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class OverlayExportMixin:
    """Mapping overlay video export."""

    def export_mapping_overlay_video(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        output_path: str,
        mask_enabled: bool = True,
    ) -> MappingOverlayExportView:
        """Export a source-pinned, optional derived overlay video."""

        try:
            aoi_dir = (
                self._engine.recording_path(project_id, recording_id)
                / "derived"
                / "aoi"
            )
            entries = self._mapping_artifact_entries(aoi_dir, tuple(mapping_run_ids or ()))
            matching_entries = [
                entry
                for entry in entries
                if str(entry.get("kind") or "") == "aoi_matching"
            ]
            primary = (matching_entries or entries or [None])[0]
            if not isinstance(primary, dict):
                raise UserError(
                    code="REVIEW_MAPPING_EXPORT_UNAVAILABLE",
                    title=QCoreApplication.translate("OverlayExportMixin", "Mapping overlay export unavailable"),
                    message=QCoreApplication.translate("OverlayExportMixin", "No completed source-pinned mapping run was found."),
                    retryable=False,
                )
            payload = primary.get("payload")
            payload = payload if isinstance(payload, dict) else {}
            run_dir = Path(str(primary.get("run_dir") or "")).resolve()

            raw_video = (
                payload.get("source_video")
                or payload.get("video_path")
                or (
                    payload.get("input_artifacts", {}).get("video")
                    if isinstance(payload.get("input_artifacts"), dict)
                    else None
                )
            )
            if not raw_video:
                raise UserError(
                    code="REVIEW_MAPPING_EXPORT_UNAVAILABLE",
                    title=QCoreApplication.translate("OverlayExportMixin", "Mapping source video unavailable"),
                    message=QCoreApplication.translate("OverlayExportMixin", "The mapping manifest has no source video path."),
                    retryable=False,
                )
            source_video = Path(str(raw_video))
            if not source_video.is_absolute():
                source_video = run_dir / source_video

            canonical_frames = self._mapping_canonical_path(
                primary,
                "propagation_frames_parquet",
                "propagation_frames.parquet",
            )
            canonical_masks = self._mapping_canonical_path(
                primary,
                "masks_parquet",
                "masks.parquet",
            )
            source_hash = str(
                payload.get("source_video_sha256")
                or payload.get("source_video_sha256_before")
                or ""
            ).strip() or None
            result = self._engine.export_canonical_overlay_video(
                source_video,
                canonical_frames,
                canonical_masks,
                Path(output_path),
                mask_enabled=bool(mask_enabled),
                expected_source_sha256=source_hash,
            )
            return MappingOverlayExportView(
                output_path=str(result["output_path"]),
                source_video_sha256=str(result["source_video_sha256"]),
                mapping_run_id=str(primary.get("run_id") or ""),
                frame_count=int(result["frame_count"]),
                masked_frame_count=int(result["masked_frame_count"]),
                mask_enabled=bool(result["mask_enabled"]),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except UserError:
            raise
        except (OSError, ValueError, RuntimeError) as e:
            raise UserError(
                code="REVIEW_MAPPING_EXPORT_FAILED",
                title=QCoreApplication.translate("OverlayExportMixin", "Mapping overlay export failed"),
                message=str(e),
                retryable=True,
            ) from e
