"""Marker → Epoch V2 segmentation: projection, pairing and boundaries.

The service fixes every input snapshot (marker revision, rule revision,
design, source/video identity, timeline) before running the pure pairing
algorithm, so a preview is exactly reproducible at commit time.  Previews
never write to disk; the Epoch V2 service turns a preview payload into one
atomic batch commit (plan sections 7–8).
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.application.epoch_models import condition_factor_ids, find_section_conflict
from headgaze_v01.application.epoch_marker_rules import (
    ALGORITHM_VERSION,
    FrameBoundaryIndex,
    PositionedMarker,
    PairingResult,
    pair_markers,
)
from headgaze_v01.application.marker_models import (
    MarkerAvailability,
    MarkerDiagnostic,
    MarkerProjection,
    MarkerRevision,
    MarkerSegmentationMode,
    SegmentationSignature,
)
from headgaze_v01.conversion.frame_mapper import build_frame_timeline
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.marker_store import MarkerStore


@dataclass(frozen=True)
class TimelineResolution:
    boundary_index: FrameBoundaryIndex | None
    time_quality: str
    time_index_id: str | None
    unavailable_reason: str | None = None


@dataclass(frozen=True)
class SegmentationComputation:
    """Full in-memory preview result, reused verbatim by the commit path."""

    preview_id: str
    project_id: str
    recording_id: str
    analysis_source_id: str
    projection: MarkerProjection
    signature: SegmentationSignature
    signature_sha256: str
    pairing: PairingResult
    submittable: bool
    existing_section_count: int
    overlapping_existing_count: int
    excluded_marker_ids: tuple[str, ...] = ()
    base_epoch_revision_id: Optional[str] = None


class EpochSegmentationService:
    def __init__(
        self,
        filesystem_store: FilesystemStore,
        marker_store: MarkerStore,
        epoch_store=None,
        analysis_source_service=None,
    ) -> None:
        self._filesystem_store = filesystem_store
        self.marker_store = marker_store
        self._epoch_store = epoch_store
        self._analysis_source_service = analysis_source_service
        # Artifact paths of the source currently being segmented.  Set per
        # preview/commit call; kept on the instance so cross-source
        # projection can read the immutable alignment snapshot.
        self._artifact_paths: dict[str, str] = {}

    def set_analysis_source_service(self, service) -> None:
        self._analysis_source_service = service

    def _resolve_artifact_paths(
        self, project_id: str, recording_id: str, analysis_source_id: str,
    ) -> dict[str, str]:
        if self._analysis_source_service is None:
            return {}
        try:
            from headgaze_v01.api.contracts import GetAnalysisSourceRequest

            dto = self._analysis_source_service.get_source(GetAnalysisSourceRequest(
                project_id=project_id,
                recording_id=recording_id,
                source_id=analysis_source_id,
            ))
        except Exception:
            return {}
        return dict(getattr(dto, "artifact_paths", {}) or {})

    # ------------------------------------------------------------------
    # Timeline resolution
    # ------------------------------------------------------------------
    def _original_index_path(self, project_id: str, recording_id: str) -> Path | None:
        path = self._filesystem_store.recording_path(project_id, recording_id) / "source" / "video_timestamp.csv"
        return path if path.is_file() else None

    def _load_pts_map(self, artifact_paths: dict[str, str]) -> FrameBoundaryIndex | None:
        relative = (
            artifact_paths.get("action_pts_frame_map_csv")
            or artifact_paths.get("action_pts_frame_map")
        )
        if not relative:
            return None
        path = Path(relative)
        if not path.is_file():
            return None
        frames: list[int] = []
        times: list[int] = []
        try:
            with path.open("r", encoding="utf-8", newline="") as stream:
                for row in csv.DictReader(stream):
                    frames.append(int(row["frame_index"]))
                    times.append(int(row["frame_time_us"]))
        except (OSError, KeyError, ValueError):
            return None
        if not frames:
            return None
        return FrameBoundaryIndex(times, end_boundary_us=None)

    def _load_alignment(self, artifact_paths: dict[str, str]) -> tuple[float, float] | None:
        """Return (alpha, beta_sec) from the immutable alignment snapshot."""

        relative = (
            artifact_paths.get("alignment_snapshot_json")
            or artifact_paths.get("temporal_alignment_snapshot_json")
        )
        if not relative:
            return None
        path = Path(relative)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        alpha = payload.get("action_time_scale")
        beta = payload.get("action_time_intercept_sec")
        if alpha is None or beta is None:
            return None
        try:
            return float(alpha), float(beta)
        except (TypeError, ValueError):
            return None

    def resolve_timeline(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        analysis_source_kind: str,
        artifact_paths: dict[str, str],
    ) -> TimelineResolution:
        """Resolve the target source frame timeline without decoding video.

        Original sources use the authoritative ``video_timestamp.csv``.
        Synced external sources use their published PTS/frame map; mapping
        scene-relative marker times additionally requires the immutable
        alignment snapshot.  Anything else is an explicit UNAVAILABLE —
        never an FPS guess.
        """

        if analysis_source_kind == "synced_external":
            pts_index = self._load_pts_map(artifact_paths)
            if pts_index is None:
                return TimelineResolution(None, "time_unresolved", None, "The synced source has no action PTS/frame map.")
            return TimelineResolution(pts_index, "indexed", "action_pts_frame_map.csv")
        index_path = self._original_index_path(project_id, recording_id)
        if index_path is None:
            return TimelineResolution(
                None, "time_unresolved", None,
                "The recording has no source/video_timestamp.csv frame time index.",
            )
        try:
            timeline = build_frame_timeline(index_path)
        except HeadGazeError as error:
            return TimelineResolution(None, "time_unresolved", None, f"The frame time index is unusable: {error.message}")
        times_us = [
            int(value) * 1000 - int(timeline.scene_frame_0_ms) * 1000
            for value in timeline.timestamps_ms
        ]
        end_boundary = (
            int(timeline.last_frame_end_ms) * 1000 - int(timeline.scene_frame_0_ms) * 1000
            if timeline.last_frame_end_ms is not None
            else None
        )
        return TimelineResolution(
            FrameBoundaryIndex(times_us, end_boundary), "indexed", "video_timestamp.csv",
        )

    # ------------------------------------------------------------------
    # Projection + pairing
    # ------------------------------------------------------------------
    def project_markers(
        self,
        marker_revision: MarkerRevision,
        target_source_id: str,
        target_source_kind: str,
        target_video_sha256: str,
        total_frames: int,
        frame_index_base: int,
        timeline: TimelineResolution,
        excluded_marker_ids: tuple[str, ...] = (),
    ) -> tuple[tuple[PositionedMarker, ...], MarkerProjection, tuple[MarkerDiagnostic, ...], bool]:
        diagnostics: list[MarkerDiagnostic] = []
        excluded = set(excluded_marker_ids)
        same_source = marker_revision.reference_analysis_source_id == target_source_id
        scene_to_action = None
        if not same_source:
            if target_source_kind != "synced_external":
                diagnostics.append(
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_SOURCE_MISMATCH",
                        message=(
                            "Markers were recorded for source "
                            f"'{marker_revision.reference_analysis_source_id}' and cannot be projected to '{target_source_id}'."
                        ),
                    )
                )
                return (), self._projection(marker_revision, target_source_id, target_source_kind,
                                            target_video_sha256, total_frames, frame_index_base,
                                            timeline, "UNAVAILABLE",
                                            "Marker reference source differs from the target source."), tuple(diagnostics), True
            alignment = self._load_alignment(self._current_artifact_paths())
            if alignment is None:
                return (), self._projection(
                    marker_revision, target_source_id, target_source_kind, target_video_sha256,
                    total_frames, frame_index_base, timeline, "UNAVAILABLE",
                    "Cross-source projection needs the immutable alignment snapshot."
                ), tuple(diagnostics), True
            scene_to_action = alignment
        positioned: list[PositionedMarker] = []
        blocked = False
        for order_index, marker in enumerate(marker_revision.markers):
            if marker.tombstone:
                continue
            if marker.marker_id in excluded:
                continue
            time_us = marker.source_relative_time_us
            if time_us is not None and scene_to_action is not None:
                alpha, beta = scene_to_action
                from math import isfinite

                if not isfinite(alpha) or alpha <= 0:
                    diagnostics.append(MarkerDiagnostic(
                        severity="error", code="MARKER_MAPPING_INVALID",
                        message="The alignment snapshot has an invalid time scale.",
                        marker_id=marker.marker_id,
                    ))
                    blocked = True
                    continue
                time_us = round((alpha * (time_us / 1_000_000.0) + beta) * 1_000_000.0)
            if marker.frame_idx is not None and same_source:
                positioned.append(PositionedMarker(
                    marker_id=marker.marker_id,
                    marker_code=marker.marker_code,
                    order_index=order_index,
                    time_us=time_us,
                    frame_idx=marker.frame_idx,
                    pair_key=marker.pair_key,
                ))
                continue
            if time_us is not None and timeline.boundary_index is not None:
                raw_target_time = time_us
                frame = timeline.boundary_index.lower_bound_frame(time_us)
                if frame is None:
                    diagnostics.append(MarkerDiagnostic(
                        severity="error", code="MARKER_TIME_OUT_OF_RANGE",
                        message=f"Marker {marker.marker_code} at {time_us}us is outside the source timeline.",
                        marker_id=marker.marker_id,
                    ))
                    blocked = True
                    continue
                snapped = timeline.boundary_index.frame_start_us(frame)
                positioned.append(PositionedMarker(
                    marker_id=marker.marker_id,
                    marker_code=marker.marker_code,
                    order_index=order_index,
                    time_us=snapped if snapped is not None else time_us,
                    frame_idx=frame,
                    pair_key=marker.pair_key,
                    raw_time_us=raw_target_time,
                ))
                continue
            diagnostics.append(MarkerDiagnostic(
                severity="error",
                code="MARKER_FRAME_NOT_PORTABLE" if not same_source else "MARKER_POSITION_UNRESOLVED",
                message=(
                    f"Marker {marker.marker_code} has no position usable on source '{target_source_id}'."
                ),
                marker_id=marker.marker_id,
            ))
            blocked = True
        if timeline.boundary_index is None and any(item.frame_idx is None for item in positioned):
            blocked = True
        projection = self._projection(
            marker_revision, target_source_id, target_source_kind, target_video_sha256,
            total_frames, frame_index_base, timeline,
            "READY" if timeline.boundary_index is not None else "UNAVAILABLE",
            timeline.unavailable_reason,
        )
        return tuple(positioned), projection, tuple(diagnostics), blocked

    def set_current_artifact_paths(self, artifact_paths: dict[str, str]) -> None:
        self._artifact_paths = dict(artifact_paths or {})

    def _current_artifact_paths(self) -> dict[str, str]:
        return getattr(self, "_artifact_paths", {})

    @staticmethod
    def _projection(
        marker_revision: MarkerRevision,
        source_id: str,
        source_kind: str,
        video_sha256: str,
        total_frames: int,
        frame_index_base: int,
        timeline: TimelineResolution,
        status: str,
        unresolved_reason: str | None,
    ) -> MarkerProjection:
        return MarkerProjection(
            marker_revision_id=marker_revision.marker_revision_id,
            analysis_source_id=source_id,
            analysis_source_kind=source_kind,
            video_sha256=video_sha256,
            total_frames=total_frames,
            frame_index_base=frame_index_base,
            time_quality=timeline.time_quality,
            time_index_id=timeline.time_index_id,
            status=status,
            unresolved_reason=unresolved_reason,
        )

    # ------------------------------------------------------------------
    # Preview computation (pure; no writes)
    # ------------------------------------------------------------------
    def compute_segmentation(
        self,
        *,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        analysis_source_kind: str,
        video_sha256: str,
        total_frames: int,
        frame_index_base: int,
        artifact_paths: dict[str, str],
        marker_revision: MarkerRevision,
        rule_set,
        design_revision_id: str,
        segmentation_mode: MarkerSegmentationMode,
        existing_sections: tuple[Any, ...] = (),
        existing_conditions: tuple[Any, ...] = (),
        excluded_marker_ids: tuple[str, ...] = (),
        base_epoch_revision_id: Optional[str] = None,
    ) -> SegmentationComputation:
        artifact_paths = dict(artifact_paths or {})
        if analysis_source_kind == "synced_external" and not artifact_paths:
            # Resolve the immutable artifact paths through the source catalog
            # so no GUI layer ever passes filesystem paths around.
            artifact_paths = self._resolve_artifact_paths(
                project_id, recording_id, analysis_source_id,
            )
        self.set_current_artifact_paths(artifact_paths)
        if marker_revision is None:
            # A recording without any marker revision is a legal ABSENT
            # input: the preview reports a blocked state instead of failing.
            marker_revision = MarkerRevision(
                marker_revision_id="",
                project_id=project_id,
                recording_id=recording_id,
                reference_analysis_source_id=analysis_source_id,
                availability=MarkerAvailability.ABSENT,
            )
        if rule_set is None:
            # No rules configured yet: pairing reports the standard
            # MARKER_RULES_EMPTY block instead of crashing on None.
            from headgaze_v01.application.marker_models import MarkerRuleSetRevision

            rule_set = MarkerRuleSetRevision(
                rule_revision_id="",
                project_id=project_id,
                design_revision_id=design_revision_id,
            )
        timeline = self.resolve_timeline(
            project_id, recording_id, analysis_source_id, analysis_source_kind, artifact_paths,
        )
        positioned, projection, diagnostics, blocked = self.project_markers(
            marker_revision,
            analysis_source_id,
            analysis_source_kind,
            video_sha256,
            total_frames,
            frame_index_base,
            timeline,
            excluded_marker_ids,
        )
        pairing = pair_markers(positioned, rule_set)
        diagnostics = tuple(diagnostics) + pairing.diagnostics
        blocked = blocked or pairing.blocked
        # Unknown codes require an explicit mapping or IGNORE before the
        # batch may be submitted (plan 7.5); the warning stays in the
        # diagnostics list for the UI.
        if any(item.code == "MARKER_CODE_UNKNOWN" for item in pairing.diagnostics):
            blocked = True
        if marker_revision.availability not in {MarkerAvailability.READY, MarkerAvailability.PARTIAL}:
            blocked = True
            diagnostics = diagnostics + (
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_REVISION_NOT_USABLE",
                    message=f"Marker availability is {marker_revision.availability.value}; segmentation needs usable markers.",
                ),
            )
        if projection.status != "READY":
            blocked = True
        if not rule_set.rules:
            blocked = True

        # Record alignment residuals: raw measured time vs the snapped frame
        # boundary the section actually uses (plan 7.3).  Raw marker times
        # are never presented as exact section boundaries.
        raw_times = {
            marker.marker_id: marker.raw_time_us if marker.raw_time_us is not None else marker.time_us
            for marker in positioned
        }
        candidates = list(pairing.candidates)
        if timeline.boundary_index is not None:
            with_residuals: list = []
            for candidate in candidates:
                snapped_start = timeline.boundary_index.frame_start_us(candidate.start_frame_idx)
                snapped_end = timeline.boundary_index.boundary_us(candidate.end_frame_idx + 1)
                raw_start = raw_times.get(candidate.start_marker_id)
                raw_end = (
                    raw_times.get(candidate.end_marker_id)
                    if candidate.end_marker_id
                    else None
                )
                with_residuals.append(candidate.model_copy(update={
                    "start_time_us": snapped_start,
                    "end_time_exclusive_us": snapped_end,
                    "time_quality": timeline.time_quality,
                    "start_residual_us": (
                        snapped_start - int(raw_start)
                        if snapped_start is not None and raw_start is not None
                        else None
                    ),
                    "end_residual_us": (
                        snapped_end - int(raw_end)
                        if snapped_end is not None and raw_end is not None
                        else None
                    ),
                }))
            candidates = with_residuals

        # Frame-boundary sanity against the recording extent.  END boundary
        # may equal total_frames (first excluded position after the last
        # frame); anything beyond is out of range and blocks.
        for candidate in candidates:
            if total_frames > 0 and candidate.end_frame_idx >= total_frames:
                diagnostics = diagnostics + (
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_FRAME_OUT_OF_RANGE",
                        message=f"Candidate {candidate.candidate_id} ends beyond the recording ({candidate.end_frame_idx} >= {total_frames}).",
                    ),
                )
                blocked = True

        # Only existing intervals of the candidate's own factor block it.
        factor_ids_by_condition = condition_factor_ids(existing_conditions)
        overlapping = sum(
            1
            for candidate in candidates
            if find_section_conflict(
                existing_sections,
                factor_ids_by_condition,
                candidate.start_frame_idx,
                candidate.end_frame_idx,
                frozenset({str(candidate.factor_id)}),
            ) is not None
        )
        if segmentation_mode == MarkerSegmentationMode.APPEND_NON_OVERLAPPING and overlapping:
            blocked = True
            diagnostics = diagnostics + (
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_CANDIDATE_OVERLAP",
                    message=f"{overlapping} candidate(s) overlap existing sections; resolve conflicts before saving.",
                ),
            )
        if not candidates and not pairing.diagnostics:
            blocked = True

        signature = SegmentationSignature(
            marker_revision_id=marker_revision.marker_revision_id,
            rule_revision_id=rule_set.rule_revision_id,
            design_revision_id=design_revision_id,
            analysis_source_id=analysis_source_id,
            video_sha256=video_sha256,
            total_frames=total_frames,
            boundary_policy=rule_set.boundary_policy.value,
            segmentation_mode=segmentation_mode.value,
            algorithm_version=ALGORITHM_VERSION,
            excluded_marker_ids=tuple(sorted(excluded_marker_ids)),
            base_epoch_revision_id=base_epoch_revision_id,
        )
        return SegmentationComputation(
            preview_id=f"segprev_{new_ulid()[:12]}",
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            projection=projection,
            signature=signature,
            signature_sha256=signature.canonical(),
            pairing=PairingResult(tuple(candidates), diagnostics, blocked),
            submittable=not blocked and bool(candidates),
            existing_section_count=len(existing_sections),
            overlapping_existing_count=overlapping,
            excluded_marker_ids=tuple(sorted(excluded_marker_ids)),
            base_epoch_revision_id=base_epoch_revision_id,
        )
