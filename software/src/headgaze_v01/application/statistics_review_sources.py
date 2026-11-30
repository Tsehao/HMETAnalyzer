"""Pinned Review/Mapping projections consumed by the Statistics service.

The Statistics service asks for two loaders: the frame -> AOI projection of an
approved effective mapping snapshot, and the per-fixation effective AOI.  Both
are resolved here from the same Review revision chain used by the Review page,
so Statistics cannot read a parent mapping that Review has overridden.
"""

from __future__ import annotations

import hashlib
from typing import Optional

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.review_revision_service import ReviewRevisionService


class StatisticsReviewSources:
    """Resolve effective Review data for statistics snapshots.

    Owns a dedicated ``ReviewRevisionService`` instance; it is not shared with
    the Review adapter.
    """

    def __init__(self, store, mapping_version_service, analysis_source_service) -> None:
        self._mapping_versions = mapping_version_service
        self._review_revisions = ReviewRevisionService(
            store,
            mapping_version_service,
            analysis_source_service,
        )

    def mapping_artifact_hash(self, project_id: str, recording_id: str, version_id: str) -> str:
        masks_path = self._mapping_versions.artifact_file(
            project_id, recording_id, version_id, "masks.parquet"
        )
        if masks_path.exists():
            return hashlib.sha256(masks_path.read_bytes()).hexdigest()
        track_path = self._mapping_versions.artifact_file(
            project_id, recording_id, version_id, "track_state.parquet"
        )
        return hashlib.sha256(track_path.read_bytes()).hexdigest() if track_path.exists() else ""

    def effective_snapshot_for_version(self, project_id: str, recording_id: str, version):
        source = self._review_revisions.build_source_snapshot_for_version(
            project_id,
            recording_id,
            version,
        )
        if source is None:
            return None
        return self._review_revisions.get_effective_snapshot(
            source,
            version_id=version.version_id,
        )

    def load_effective_mapping(self, project_id: str, snapshot):
        """Return frame→AOI assignments from the approved effective snapshot.

        Statistics must consume the same resolved assignment table as Review.
        In particular, an UNASSIGN tombstone keeps its mask but removes the
        AOI from this projection; reading only ``track_state.parquet`` would
        incorrectly resurrect the parent mapping.
        """
        version_id = str(getattr(snapshot, "mapping_version_id", "") or "").strip()
        if not version_id:
            return None
        version = self._mapping_versions.get_version(
            project_id,
            snapshot.recording_id,
            version_id,
        )
        effective = self.effective_snapshot_for_version(
            project_id,
            snapshot.recording_id,
            version,
        )
        if effective is None:
            return None
        if snapshot.video_sha256 and effective.source.video_sha256 != snapshot.video_sha256:
            raise HeadGazeError(
                ErrorCode.STATISTICS_VALIDATION_STALE,
                "The effective AOI mapping source video differs from the pinned statistics source.",
            )
        by_frame: dict[int, list[str]] = {}
        for assignment in effective.assignments:
            aoi_id = str(assignment.aoi_id or "").strip()
            assignment_status = getattr(
                assignment.assignment_status,
                "value",
                assignment.assignment_status,
            )
            if str(assignment_status).upper() in {
                "MANUAL_NON_FIXATION",
                "MANUAL_UNASSIGNED",
            }:
                continue
            if not aoi_id or aoi_id == "__fixation__":
                continue
            values = by_frame.setdefault(int(assignment.frame_index), [])
            if aoi_id not in values:
                values.append(aoi_id)
        return by_frame, effective.snapshot_hash

    def load_effective_fixation_aoi_assignments(self, project_id: str, snapshot):
        """Return one effective AOI per source fixation from pinned Review.

        This is intentionally separate from the frame projection: AOI-grain
        event metrics must not count an event once for every expanded frame.
        ``None`` is retained as an explicit unmapped/non-fixation state.
        """
        version_id = str(getattr(snapshot, "mapping_version_id", "") or "").strip()
        if not version_id:
            return None
        version = self._mapping_versions.get_version(
            project_id,
            snapshot.recording_id,
            version_id,
        )
        source = self._review_revisions.build_source_snapshot_for_version(
            project_id,
            snapshot.recording_id,
            version,
        )
        if source is None:
            return None
        if snapshot.video_sha256 and source.video_sha256 != snapshot.video_sha256:
            raise HeadGazeError(
                ErrorCode.STATISTICS_VALIDATION_STALE,
                "The effective fixation AOI source video differs from the pinned statistics source.",
            )
        fixations = self._review_revisions.get_fixations(
            source,
            version_id=version.version_id,
        )
        assignments: dict[str, Optional[str]] = {}
        for fixation in fixations:
            fixation_id = str(fixation.fixation_id or "").strip()
            if not fixation_id:
                continue
            aoi_id = str(fixation.effective_aoi_id or "").strip() or None
            assignments[fixation_id] = aoi_id
            # Review identifiers in some imported event tables carry the
            # ``evt:`` namespace while the canonical event artifact stores
            # only the suffix. Retain both exact and source-compatible keys.
            if fixation_id.startswith("evt:"):
                assignments.setdefault(fixation_id[4:], aoi_id)
        return assignments
