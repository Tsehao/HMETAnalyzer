"""Legacy per-frame PNG mask reads and mask frame discovery.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence
import pyarrow.parquet as pq
import numpy as np
from PIL import Image
from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    MappingAssignment,
    MaskSource,
    ReviewFixationView,
    ReviewSourceSnapshot,
)
from headgaze_v01.application.aoi.rle import encode_mask
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_path


class LegacyMaskReadMixin:
    """Legacy per-frame PNG mask reads and mask frame discovery."""

    def _load_legacy_masks(
        self,
        source: ReviewSourceSnapshot,
        fixations: Sequence[ReviewFixationView],
        assignments: Sequence[MappingAssignment],
        *,
        frames: set[int] | None = None,
    ) -> list[AoiMaskRevision]:
        """Normalize legacy fixation/matching PNGs without altering them.

        The base overlay is retained as ``__fixation__``.  The matching overlay
        is added only for an explicitly matched assignment and shares its
        stable object ID.  This is what makes UNASSIGN remove the AOI label
        while retaining the underlying segmentation for a later manual edit.
        """
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        by_frame: dict[int, ReviewFixationView] = {}
        for fixation in fixations:
            for frame in range(fixation.start_frame, fixation.end_frame + 1):
                by_frame.setdefault(frame, fixation)
        assignment_by_frame = {
            (assignment.object_id, assignment.frame_index): assignment
            for assignment in assignments
        }
        source_provenance = {
            "analysis_source_id": source.analysis_source_id,
            "analysis_source_kind": source.analysis_source_kind,
            "source_video_sha256": source.video_sha256 or None,
            "transfer_run_id": source.transfer_run_id or None,
            "alignment_id": source.alignment_id or None,
            "event_projection_id": source.event_projection_id or None,
        }
        results: list[AoiMaskRevision] = []
        seen: set[tuple[str, str, int]] = set()

        def append_masks(mask_dir: Path, *, mapped: bool, run_id: str | None = None) -> None:
            for frame, path in self._mask_paths(mask_dir).items():
                if frames is not None and frame not in frames:
                    continue
                fixation = by_frame.get(frame)
                if fixation is None:
                    continue
                candidate_assignments = assignments
                if mapped and run_id:
                    run_assignments = tuple(
                        assignment
                        for assignment in assignments
                        if assignment.source == f"legacy:{run_id}"
                    )
                    if run_assignments:
                        candidate_assignments = run_assignments
                object_id = self._fixation_object_for_frame(
                    fixation,
                    candidate_assignments,
                    frame,
                )
                if object_id is None:
                    continue
                assignment = assignment_by_frame.get((object_id, frame))
                if mapped:
                    if assignment is None or assignment.aoi_id is None:
                        continue
                    aoi_id = assignment.aoi_id
                else:
                    aoi_id = "__fixation__"
                key = (aoi_id, object_id, frame)
                if key in seen:
                    continue
                decoded = self._read_png_mask(path)
                if decoded is None:
                    continue
                seen.add(key)
                bbox = mask_to_bbox(decoded)
                centroid = mask_to_centroid(decoded)
                results.append(
                    AoiMaskRevision(
                        recording_id=source.recording_id,
                        frame_idx=frame,
                        aoi_id=aoi_id,
                        object_id=object_id,
                        revision=0,
                        is_active=True,
                        source=MaskSource.AUTO,
                        mask_height=int(decoded.shape[0]),
                        mask_width=int(decoded.shape[1]),
                        rle_counts=encode_mask(decoded),
                        bbox_x=bbox[0] if bbox is not None else None,
                        bbox_y=bbox[1] if bbox is not None else None,
                        bbox_w=bbox[2] if bbox is not None else None,
                        bbox_h=bbox[3] if bbox is not None else None,
                        centroid_x=centroid[0] if centroid is not None else None,
                        centroid_y=centroid[1] if centroid is not None else None,
                        area=mask_area(decoded),
                        run_id=run_id,
                        **source_provenance,
                    )
                )

        def append_canonical_masks(mask_path: Path, *, run_id: str) -> None:
            """Read canonical AOI matching masks when PNG overlays are absent."""
            if not mask_path.is_file():
                return
            # Canonical mask rows were published by an older schema that did
            # not include ``analysis_source_kind``.  The matching run
            # manifest is the trusted source of the complete external
            # lineage; validate it before allowing any row-level omission.
            # This remains fail-closed when the manifest is absent or
            # incomplete, while retaining compatibility with valid legacy
            # canonical tables.
            if source.analysis_source_id != "original_scene":
                run_manifest = self._read_run_json(
                    source_aoi_path(
                        recording_dir,
                        source.analysis_source_id,
                        "aoi_matching",
                        run_id,
                        "run.json",
                    ),
                    "AOI matching",
                )
                self._validate_external_run_provenance(
                    run_manifest,
                    source,
                    label="canonical AOI matching run",
                )
            try:
                rows = pq.read_table(mask_path).to_pylist()
            except Exception:
                return
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                try:
                    frame = int(row.get("frame_idx"))
                except (TypeError, ValueError):
                    continue
                if frames is not None and frame not in frames:
                    continue
                if source.analysis_source_id != "original_scene":
                    # A row only needs to carry the fields its schema
                    # declares.  Any declared value is still compared
                    # exactly; omitted/null fields inherit only from the
                    # already-validated run manifest above.
                    self._validate_external_canonical_mask_row(
                        row,
                        source,
                        label="canonical AOI mask",
                    )
                fixation = by_frame.get(frame)
                aoi_id = str(row.get("aoi_id") or "").strip()
                event_id = str(row.get("event_id") or "").strip()
                rle_counts = str(row.get("rle_counts") or "").strip()
                if fixation is None or not aoi_id or not rle_counts:
                    continue
                expected_fixation_id = (
                    f"{source.event_run_id}:{event_id}" if event_id else ""
                )
                candidates = [
                    assignment
                    for assignment in assignments
                    if assignment.frame_index == frame
                    and assignment.aoi_id == aoi_id
                    and (
                        not expected_fixation_id
                        or assignment.fixation_id in {
                            expected_fixation_id,
                            event_id,
                        }
                        or str(assignment.fixation_id or "").endswith(f":{event_id}")
                    )
                ]
                if not candidates:
                    continue
                assignment = candidates[0]
                object_id = assignment.object_id
                key = (aoi_id, object_id, frame)
                if key in seen:
                    continue
                try:
                    mask_height = int(row.get("mask_height") or 0)
                    mask_width = int(row.get("mask_width") or 0)
                except (TypeError, ValueError):
                    continue
                if mask_height <= 0 or mask_width <= 0:
                    continue
                try:
                    mask_source = MaskSource(str(row.get("mask_source") or "AUTO").upper())
                except ValueError:
                    mask_source = MaskSource.AUTO
                try:
                    frame_time_us = (
                        int(row["frame_time_us"])
                        if row.get("frame_time_us") is not None
                        else None
                    )
                    frame_pts = (
                        int(row["frame_pts"])
                        if row.get("frame_pts") is not None
                        else None
                    )
                except (TypeError, ValueError):
                    frame_time_us = None
                    frame_pts = None
                seen.add(key)
                results.append(
                    AoiMaskRevision(
                        recording_id=source.recording_id,
                        frame_idx=frame,
                        aoi_id=aoi_id,
                        object_id=object_id,
                        frame_time_us=frame_time_us,
                        frame_pts=frame_pts,
                        revision=0,
                        is_active=True,
                        source=mask_source,
                        mask_height=mask_height,
                        mask_width=mask_width,
                        rle_counts=rle_counts,
                        bbox_x=self._optional_int(row.get("bbox_x")),
                        bbox_y=self._optional_int(row.get("bbox_y")),
                        bbox_w=self._optional_int(row.get("bbox_w")),
                        bbox_h=self._optional_int(row.get("bbox_h")),
                        centroid_x=self._optional_float(row.get("centroid_x")),
                        centroid_y=self._optional_float(row.get("centroid_y")),
                        area=int(row.get("area") or 0),
                        run_id=run_id,
                        **source_provenance,
                    )
                )

        append_masks(
            source_aoi_path(
                recording_dir,
                source.analysis_source_id,
                "fixation_attribution",
                source.base_fixation_run_id,
                "overlay_masks",
            ),
            mapped=False,
            run_id=source.base_fixation_run_id,
        )
        for matching_run_id in source.matching_run_ids:
            append_canonical_masks(
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "masks.parquet",
                ),
                run_id=matching_run_id,
            )
            append_masks(
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "aoi_masks",
                ),
                mapped=True,
                run_id=matching_run_id,
            )
        return results

    @staticmethod
    def _fixation_object_for_frame(
        fixation: ReviewFixationView,
        assignments: Sequence[MappingAssignment],
        frame: int,
    ) -> str | None:
        candidates = [
            assignment.object_id
            for assignment in assignments
            if assignment.fixation_id == fixation.fixation_id and assignment.frame_index == frame
        ]
        if candidates:
            return candidates[0]
        return fixation.object_ids[0] if fixation.object_ids else None

    @staticmethod
    def _canonical_matching_mask_frames(path: Path) -> tuple[int, ...]:
        """Read frame indexes from a canonical AOI matching table.

        Matching PNGs are optional in newer runs; the parquet table is the
        durable mask source in that layout.  A malformed optional table is
        treated as unavailable so the legacy best-frame fallback remains
        readable and diagnostics stay at the source validation boundary.
        """
        if not path.is_file():
            return ()
        try:
            rows = pq.read_table(path, columns=["frame_idx"]).to_pylist()
        except Exception:
            return ()
        frames: set[int] = set()
        for row in rows:
            try:
                frames.add(int(row.get("frame_idx")))
            except (AttributeError, TypeError, ValueError):
                continue
        return tuple(sorted(frames))

    @staticmethod
    def _mask_paths(mask_dir: Path) -> dict[int, Path]:
        if not mask_dir.is_dir():
            return {}
        paths: dict[int, Path] = {}
        for path in sorted(mask_dir.glob("frame_*.png")):
            try:
                paths[int(path.stem.rsplit("_", 1)[1])] = path
            except (IndexError, ValueError):
                continue
        return paths

    @staticmethod
    def _read_png_mask(path: Path) -> np.ndarray | None:
        try:
            with Image.open(path) as image:
                mask = np.asarray(image.convert("L"), dtype=np.uint8)
        except (OSError, ValueError):
            return None
        if mask.ndim != 2 or not np.any(mask):
            return None
        return (mask > 0).astype(np.uint8)
