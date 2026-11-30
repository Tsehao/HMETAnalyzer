"""Mapping frame mask reads and revision-source resolution.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import ReviewRevisionValidationError
from hmet_analyzer.application.dto.review import MappingMaskView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class FrameMasksMixin:
    """Mapping frame mask reads and revision-source resolution."""

    def get_mapping_frame_masks(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
    ) -> list[MappingMaskView]:
        """Read active mask rows for one frame from an immutable version artifact."""
        try:
            revision_masks = self._revision_frame_masks(
                project_id,
                recording_id,
                version_id,
                int(frame_index),
            )
            if revision_masks is not None:
                return revision_masks
            path = self._engine.mapping_artifact_file(
                project_id,
                recording_id,
                version_id,
                "masks.parquet",
            )
            if not path.is_file():
                return []
            mask_rows = HeadGazeEngine.read_review_mapping_frame_masks(path, int(frame_index))
            palette = ("#3B82F6", "#F97316", "#22C55E", "#A855F7", "#E11D48")
            masks: list[MappingMaskView] = []
            for row in mask_rows:
                if not bool(row.get("is_active", True)):
                    continue
                aoi_id = str(row.get("aoi_id") or "")
                rle = str(row.get("rle_counts") or "")
                width = int(row.get("mask_width") or 0)
                height = int(row.get("mask_height") or 0)
                if not aoi_id or not rle or width <= 0 or height <= 0:
                    continue
                color = palette[sum(ord(char) for char in aoi_id) % len(palette)]
                masks.append(
                    MappingMaskView(
                        aoi_id=aoi_id,
                        mask_rle=rle,
                        mask_width=width,
                        mask_height=height,
                        label=aoi_id,
                        color_hex=color,
                    )
                )
            return masks
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (OSError, ValueError, RuntimeError) as e:
            raise UserError(
                code="REVIEW_MASK_LOAD_FAILED",
                title=QCoreApplication.translate("FrameMasksMixin", "Mapping mask unavailable"),
                message=str(e),
                retryable=True,
            ) from e

    def _revision_frame_masks(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
        *,
        source: ReviewSourceSnapshot | None = None,
    ) -> list[MappingMaskView] | None:
        """Resolve a Page7 immutable revision when it has a fixation source.

        ``None`` retains support for tracking-only/legacy mapping versions;
        an invalid explicit fixation revision raises a user-visible error
        rather than falling back to a different latest run.
        """
        if self._review_revisions is None:
            return None
        if source is None:
            version = self._engine.get_mapping_version(project_id, recording_id, version_id)
            source = self._revision_source_for_version(project_id, recording_id, version)
        if source is None:
            return None
        try:
            masks = self._review_revisions.get_frame_masks(
                source, frame_index, version_id=version_id
            )
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            raise UserError(
                code="REVIEW_SOURCE_INVALID",
                title=QCoreApplication.translate("FrameMasksMixin", "Review source unavailable"),
                message=str(error),
                retryable=True,
            ) from error
        palette = ("#3B82F6", "#F97316", "#22C55E", "#A855F7", "#E11D48")
        return [
            MappingMaskView(
                aoi_id=mask.aoi_id,
                mask_rle=mask.rle_counts,
                mask_width=mask.mask_width,
                mask_height=mask.mask_height,
                label=None if mask.aoi_id == "__fixation__" else mask.aoi_id,
                color_hex="#8B5CF6" if mask.aoi_id == "__fixation__" else palette[
                    sum(ord(character) for character in mask.aoi_id) % len(palette)
                ],
            )
            for mask in masks
        ]

    def _revision_source_for_version(
        self,
        project_id: str,
        recording_id: str,
        version,
    ):
        """Build one explicit Review source for a mapping version.

        Fixation attribution and AOI matching are a single lineage.  Keeping
        this resolution in one helper prevents frame overlays, fixation
        context, and revision commits from selecting different "latest"
        artifacts.
        """
        if self._review_revisions is None:
            return None
        try:
            return self._review_revisions.build_source_snapshot_for_version(
                project_id,
                recording_id,
                version,
            )
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            raise UserError(
                code="REVIEW_SOURCE_INVALID",
                title=QCoreApplication.translate("FrameMasksMixin", "Review source unavailable"),
                message=str(error),
                retryable=True,
            ) from error
