"""AOI helpers, localization references, photo validation, composite bundle reads and weighted mapping input."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional
import numpy as np
from headgaze_v01.application.aoi.composite.artifacts import (
    find_composite_run_bundle_dir,
    read_composite_bundle as _read_composite_bundle,
)
from headgaze_v01.application.aoi.localization_reference import (
    load_localization_reference,
    localization_reference_path,
)
from headgaze_v01.application.aoi.mask_inspection import RleMaskGeometry, describe_rle_mask
from headgaze_v01.application.aoi.photo_asset_validation import (
    PhotoAssetIntegrity,
    validate_photo_reference_assets,
)
from headgaze_v01.application.aoi.fixation import WeightedMappingV3Config


class AoiFacade:
    """Mixin for ``HeadGazeEngine``: AOI helpers, localization references, photo validation, composite bundle reads and weighted mapping input. Methods use the engine's ``self.<service>`` attributes."""

    def prepare_weighted_fixation_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: WeightedMappingV3Config | dict[str, Any] | None = None,
        event_run_id: str | None = None,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        fixation_ids: tuple[str | int, ...] | list[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ):
        """Read-only V3 input preparation for Page6's asynchronous preflight."""
        return self.fixation_attribution_service.prepare_weighted_mapping_v3(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            config=config,
            event_run_id=event_run_id,
            aoi_ids=aoi_ids,
            fixation_ids=fixation_ids,
            frame_range=frame_range,
        )

    # AOI computation / file-reading helpers (logic lives in application.aoi.*)
    def describe_aoi_rle_mask(self, mask_rle: str) -> RleMaskGeometry:
        """Decode an AOI RLE mask and return its size, area, bbox and centroid."""
        return describe_rle_mask(mask_rle)

    def load_aoi_localization_reference(self, project_path: Path, reference: Any) -> tuple[np.ndarray, np.ndarray]:
        """Return ``(image_rgb, decoded_mask)`` for a canonical AOI reference."""
        return load_localization_reference(project_path, reference)

    # AOI mapping-version, library and review reads (delegate to services)
    def get_published_mapping(self, project_id: str, recording_id: str):
        """Return the explicit published-mapping pointer, or ``None``."""
        return self.mapping_version_service.get_published_mapping(project_id, recording_id)

    def get_approved_mapping_version_for_recording(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ):
        """Resolve the single approved mapping version for a recording and source."""
        return self.mapping_version_service.get_approved_version_for_recording(
            project_id, recording_id, analysis_source_id
        )

    def ensure_original_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        *,
        created_by: str | None = None,
        source: str = "legacy_mapping",
        analysis_source_id: str | None = None,
        analysis_source_kind: str = "original_scene",
        source_video_sha256: str | None = None,
        transfer_run_id: str | None = None,
        alignment_id: str | None = None,
        event_projection_id: str | None = None,
    ):
        """Register the original (version 0) mapping version for a mapping run."""
        return self.mapping_version_service.ensure_original_version(
            project_id,
            recording_id,
            mapping_run_id,
            created_by=created_by,
            source=source,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            source_video_sha256=source_video_sha256,
            transfer_run_id=transfer_run_id,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
        )

    def list_aois(self, project_id: str):
        """List the AOI definitions in the project library."""
        return self.aoi_library_service.list_aois(project_id)

    def get_aoi_review(self, project_id: str, recording_id: str):
        """Return the AOI review aggregate for a recording."""
        return self.aoi_review_service.get_review(project_id, recording_id)

    def resolve_aoi_localization_reference_path(self, project_path: Path, reference: Any) -> Path:
        """Resolve the on-disk image path of a canonical AOI reference."""
        return localization_reference_path(project_path, reference)

    def validate_aoi_photo_reference(self, reference: Any, project_dir: Path) -> PhotoAssetIntegrity:
        """Check the persisted photo asset set of one AOI photo reference (read-only)."""
        return validate_photo_reference_assets(reference, project_dir)

    def find_composite_run_bundle_dir(
        self, project_id: str, recording_id: str, analysis_source_id: Optional[str], run_id: str
    ) -> Optional[Path]:
        """Return the published composite bundle directory for a run, or ``None``."""
        rec_dir = self.store.project_path(project_id) / "recordings" / recording_id
        return find_composite_run_bundle_dir(rec_dir, analysis_source_id, run_id)

    def read_composite_bundle(self, bundle_dir: Path) -> dict[str, Any]:
        """Load and validate an immutable composite mapping bundle."""
        return _read_composite_bundle(bundle_dir)
