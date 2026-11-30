"""Review artifact reads, mask math and review service factories."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional
import numpy as np
from headgaze_v01.application.aoi import review_queries as _review_queries
from headgaze_v01.application.aoi.recompute_service import CutiePropagationBackend, RecomputeService
from headgaze_v01.application.aoi.review_queries import ReviewMaskMeasurement
from headgaze_v01.application.aoi.review_revision_service import ReviewRevisionService
from headgaze_v01.application.event_input_resolution import read_shared_vendor_event_groups
from headgaze_v01.events.vendor import group_vendor_events


class ReviewFacade:
    """Mixin for ``HeadGazeEngine``: Review artifact reads, mask math and review service factories. Methods use the engine's ``self.<service>`` attributes."""

    # Review artifact reads and mask math (plain data; logic lives in application.aoi.review_queries)
    @staticmethod
    def read_review_mapping_csv(path: Path) -> list[dict[str, object]]:
        """Return fresh rows of a Review mapping CSV, parsed once per file version."""
        return _review_queries.read_mapping_csv(path)

    @staticmethod
    def read_review_run_manifest(path: Path) -> object:
        """Return a private copy of a parsed Review run manifest JSON."""
        return _review_queries.read_run_manifest(path)

    @staticmethod
    def read_review_v3_indexed_csv(
        run_dir: Path,
        artifact_name: str,
        *,
        expected_run_id: Optional[str] = None,
    ) -> list[dict[str, object]]:
        """Read a V3 Review CSV through the artifact index and digest gate."""
        return _review_queries.read_v3_indexed_csv(
            run_dir, artifact_name, expected_run_id=expected_run_id
        )

    @staticmethod
    def read_review_v3_indexed_attributions(
        run_dir: Path,
        *,
        expected_run_id: Optional[str] = None,
    ) -> Optional[list[dict[str, object]]]:
        """Read V3 fixation attributions, or ``None`` when the index does not validate."""
        return _review_queries.read_v3_indexed_attributions(run_dir, expected_run_id=expected_run_id)

    @staticmethod
    def read_review_frame_index_rows(frame_path: Path) -> list[dict[str, Any]]:
        """Return ``frame_idx``/``timestamp`` rows of a frame index Parquet."""
        return _review_queries.read_frame_index_rows(frame_path)

    @staticmethod
    def read_review_mapping_frame_masks(path: Path, frame_index: int) -> list[dict[str, Any]]:
        """Return ``masks.parquet`` rows for one frame (raises on read errors)."""
        return _review_queries.read_mapping_frame_mask_rows(path, frame_index)

    @staticmethod
    def read_review_canonical_frame_rows(
        path: Optional[Path],
        frame_index: int,
    ) -> Optional[list[dict[str, Any]]]:
        """Return one frame's canonical Parquet rows, or ``None`` when unavailable."""
        return _review_queries.read_canonical_frame_rows(path, frame_index)

    @staticmethod
    def read_review_png_mask_rle(path: Path) -> Optional[tuple[int, int, str]]:
        """Encode a compatibility PNG mask as ``(width, height, rle_counts)``."""
        return _review_queries.read_png_mask_rle(path)

    @staticmethod
    def read_native_vendor_event_groups(gaze_path: Path) -> Optional[list]:
        """Return shared vendor-event groups for a canonical gaze table, or ``None``."""
        return read_shared_vendor_event_groups(gaze_path)

    @staticmethod
    def group_vendor_event_rows(vendor_types: list, vendor_numbers: list) -> list:
        """Group vendor event label columns into contiguous event runs."""
        return group_vendor_events(vendor_types, vendor_numbers)

    @staticmethod
    def decode_review_reference_mask(reference: Any) -> np.ndarray:
        """Decode an accepted Review reference mask and validate its dimensions."""
        return _review_queries.decode_review_reference_mask(reference)

    @staticmethod
    def decode_review_anchor_mask(rle_counts: str, *, frame_idx: int) -> np.ndarray:
        """Decode a local anchor mask used as a REBUILD seed."""
        return _review_queries.decode_review_anchor_mask(rle_counts, frame_idx=frame_idx)

    @staticmethod
    def require_review_seed_shape(
        seed_mask: np.ndarray,
        *,
        expected_shape: tuple[int, int],
        anchor_frame: int,
    ) -> None:
        """Raise when a REBUILD seed mask does not match the reference frame size."""
        _review_queries.require_review_seed_shape(
            seed_mask, expected_shape=expected_shape, anchor_frame=anchor_frame
        )

    @staticmethod
    def review_mask_is_visible(mask: Optional[np.ndarray]) -> bool:
        """Return True when a propagated mask exists and has a positive pixel."""
        return _review_queries.review_mask_is_visible(mask)

    @staticmethod
    def measure_review_mask(
        mask: Any,
        *,
        frame_idx: int,
        expected_shape: tuple[int, int],
    ) -> ReviewMaskMeasurement:
        """Binarize a propagated mask and return its RLE, bbox, centroid and area."""
        return _review_queries.measure_review_mask(
            mask, frame_idx=frame_idx, expected_shape=expected_shape
        )

    # Review service factories: each call returns a NEW instance bound to this engine.
    def create_review_revision_service(self) -> Optional[ReviewRevisionService]:
        """Return a new Review revision service, or ``None`` without a mapping-version service."""
        mapping_versions = getattr(self, "mapping_version_service", None)
        if mapping_versions is None:
            return None
        return ReviewRevisionService(
            self.store,
            mapping_versions,
            getattr(self, "analysis_source_service", None),
            getattr(self, "aoi_library_service", None),
        )

    def create_cutie_propagation_backend(self, runtime_options: Any = None) -> CutiePropagationBackend:
        """Return a Cutie propagation backend over this engine's tracking services."""
        return CutiePropagationBackend(
            self.aoi_tracking_service,
            self.aoi_frame_index_service,
            runtime_options=runtime_options,
        )

    def create_recompute_service(
        self,
        propagation: Any,
        *,
        seed_loader: Callable[[str, str, str], object],
        source_video_path_resolver: Optional[Callable[[str, str, str], Any]] = None,
    ) -> RecomputeService:
        """Return a new correction recompute service bound to this engine's stores."""
        return RecomputeService(
            self.store,
            self.mapping_version_service,
            self.aoi_correction_request_service,
            propagation,
            seed_loader=seed_loader,
            source_video_path_resolver=source_video_path_resolver,
        )
