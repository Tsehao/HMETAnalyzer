"""Read-only pair-level preflight for AOI tracking batches."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Optional

from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.application.aoi.initialization_service import AoiInitializationService
from headgaze_v01.application.aoi.library_service import AoiLibraryService
from headgaze_v01.application.aoi.models import (
    TrackingPreflight,
    TrackingRangeMode,
    TrackingReadiness,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore


class TrackingPreflightService:
    """Report whether each selected recording/AOI pair can be tracked.

    The service deliberately resolves the logical reference and the local
    anchor independently. A group reference alone is never a tracking seed.
    """

    def __init__(
        self,
        *,
        store: FilesystemStore,
        library_service: AoiLibraryService,
        initialization_service: AoiInitializationService,
        frame_index_service: Any,
        capability_lookup: Callable[[str], Any],
        analysis_source_service: Any | None = None,
    ) -> None:
        self._store = store
        self._library_service = library_service
        self._initialization_service = initialization_service
        self._frame_index_service = frame_index_service
        self._capability_lookup = capability_lookup
        # Optional keeps the small object-backed unit harnesses backwards
        # compatible; the production engine always injects the catalog.
        self._analysis_source_service = analysis_source_service

    def inspect(
        self,
        project_id: str,
        recording_ids: Sequence[str],
        aoi_ids: Sequence[str],
        tracker_id: str,
        range_mode: str,
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        analysis_source_ids_by_recording: Mapping[str, str] | None = None,
    ) -> TrackingPreflight:
        selected_recordings = list(recording_ids)
        selected_aois = list(aoi_ids)
        source_ids = {
            str(recording_id): str(source_id or "original_scene")
            for recording_id, source_id in (analysis_source_ids_by_recording or {}).items()
        }
        source_ids_by_recording = {
            recording_id: source_ids.get(recording_id, "original_scene")
            for recording_id in selected_recordings
        }
        batch_id = f"BATCH_{uuid.uuid4().hex[:10].upper()}"
        batch_reasons: list[str] = []
        if not selected_recordings:
            batch_reasons.append("NO_RECORDINGS_SELECTED")
        if not selected_aois:
            batch_reasons.append("NO_AOIS_SELECTED")

        capability = self._capability_lookup(tracker_id)
        rows = [
            self._inspect_pair(
                project_id=project_id,
                recording_id=recording_id,
                aoi_id=aoi_id,
                capability=capability,
                range_mode=range_mode,
                start_frame=start_frame,
                end_frame=end_frame,
                analysis_source_id=source_ids_by_recording[recording_id],
            )
            for recording_id in selected_recordings
            for aoi_id in selected_aois
        ]
        can_start = bool(rows) and not batch_reasons and all(
            row.status == "READY" for row in rows
        )
        for row in rows:
            for reason in row.blocking_reasons:
                if reason.startswith("ANALYSIS_SOURCE_") and reason not in batch_reasons:
                    batch_reasons.append(reason)
        can_start = bool(rows) and not batch_reasons and all(
            row.status == "READY" for row in rows
        )
        return TrackingPreflight(
            batch_id=batch_id,
            selected_recording_ids=selected_recordings,
            selected_aoi_ids=selected_aois,
            rows=rows,
            can_start=can_start,
            blocking_reasons=batch_reasons,
            analysis_source_ids_by_recording=list(source_ids_by_recording.items()),
        )

    def _inspect_pair(
        self,
        *,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        capability: Any,
        range_mode: str,
        start_frame: Optional[int],
        end_frame: Optional[int],
        analysis_source_id: str = "original_scene",
    ) -> TrackingReadiness:
        reasons: list[str] = []
        source_id = str(analysis_source_id or "original_scene")
        if source_id != "original_scene":
            return self._inspect_external_pair(
                project_id=project_id,
                recording_id=recording_id,
                aoi_id=aoi_id,
                capability=capability,
                range_mode=range_mode,
                start_frame=start_frame,
                end_frame=end_frame,
                analysis_source_id=source_id,
            )
        resolved = None
        try:
            resolved = self._library_service.resolve_reference(
                project_id, aoi_id, recording_id
            )
        except (HeadGazeError, ValueError):
            reasons.append("REFERENCE_RESOLUTION_FAILED")
        if resolved is None:
            reasons.append("REFERENCE_MISSING")

        # Keep the original-scene preflight source-pinned as well.  A
        # recording may legitimately contain both original and external
        # anchors; the unqualified compatibility call would otherwise accept
        # whichever one happened to be serialized first.
        anchor = self._initialization_service.get_anchor(
            project_id, recording_id, aoi_id, "original_scene"
        )
        if anchor is None:
            reasons.append("LOCAL_ANCHOR_MISSING")

        frame_count: Optional[int] = None
        try:
            frame_count = self._frame_index_service.get_frame_count(
                project_id, recording_id
            )
            if frame_count <= 0:
                reasons.append("VIDEO_FRAME_INDEX_EMPTY")
        except (HeadGazeError, OSError, ValueError):
            reasons.append("VIDEO_UNAVAILABLE")

        if anchor is not None and frame_count is not None:
            if not 0 <= anchor.frame_idx < frame_count:
                reasons.append("ANCHOR_FRAME_OUT_OF_RANGE")
            if range_mode == TrackingRangeMode.CUSTOM.value:
                if start_frame is None or end_frame is None or start_frame > end_frame:
                    reasons.append("CUSTOM_RANGE_INVALID")
                elif start_frame < 0 or end_frame >= frame_count:
                    reasons.append("CUSTOM_RANGE_OUT_OF_BOUNDS")

        tracker_available = getattr(capability, "backend", "UNAVAILABLE") == "REAL"
        tracker_reason = getattr(capability, "reason", None)
        if not tracker_available:
            reasons.append("TRACKER_UNAVAILABLE")
        if (
            range_mode == TrackingRangeMode.FULL_VIDEO.value
            and not bool(getattr(capability, "supports_backward", False))
        ):
            reasons.append("BACKWARD_PROPAGATION_UNAVAILABLE")

        return TrackingReadiness(
            recording_id=recording_id,
            aoi_id=aoi_id,
            reference_type=(str(resolved.reference_type) if resolved else None),
            reference_id=(resolved.reference_id if resolved else None),
            variant_id=(resolved.variant_id if resolved else None),
            anchor_id=(anchor.anchor_id if anchor else None),
            anchor_frame_idx=(anchor.frame_idx if anchor else None),
            anchor_frame_time_us=(anchor.frame_time_us if anchor else None),
            video_available=frame_count is not None,
            frame_count=frame_count,
            tracker_available=tracker_available,
            tracker_reason=tracker_reason,
            status="READY" if not reasons else "NOT_READY",
            blocking_reasons=reasons,
            analysis_source_id=source_id,
            analysis_source_kind="original_scene",
        )

    def _inspect_external_pair(
        self,
        *,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        capability: Any,
        range_mode: str,
        start_frame: Optional[int],
        end_frame: Optional[int],
        analysis_source_id: str,
    ) -> TrackingReadiness:
        """Inspect an external source without consulting original-scene data.

        A source-specific reference *and* local anchor are required.  The
        source catalog is also the authority for the video fingerprint and
        Sync transfer IDs written into both objects.
        """
        source_kind = "synced_external" if analysis_source_id.startswith("sync:") else "unknown"
        common = dict(
            recording_id=recording_id,
            aoi_id=aoi_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=source_kind,
        )
        if self._analysis_source_service is None:
            # Legacy test doubles do not expose the source resolver.  Keep the
            # explicit structured block rather than claiming external support.
            return TrackingReadiness(
                **common,
                tracker_reason="The analysis source resolver is not configured.",
                status="NOT_READY",
                blocking_reasons=[
                    "ANALYSIS_SOURCE_NOT_READY"
                    if analysis_source_id.startswith("sync:diagnostic:")
                    else "ANALYSIS_SOURCE_AOI_UNSUPPORTED"
                ],
            )
        try:
            source = self._analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
        except Exception:
            return TrackingReadiness(
                **common,
                tracker_reason="The selected Sync source is not READY.",
                status="NOT_READY",
                blocking_reasons=["ANALYSIS_SOURCE_NOT_READY"],
            )
        if not bool(getattr(source, "available", False)) or getattr(source, "kind", None) != "synced_external":
            return TrackingReadiness(
                **common,
                tracker_reason=str(getattr(source, "unavailable_reason", None) or "The selected Sync source is not READY."),
                status="NOT_READY",
                blocking_reasons=["ANALYSIS_SOURCE_NOT_READY"],
            )
        common["analysis_source_kind"] = str(
            getattr(source, "kind", "synced_external") or "synced_external"
        )

        reasons: list[str] = []
        try:
            resolved = self._library_service.resolve_reference(
                project_id, aoi_id, recording_id, analysis_source_id
            )
        except (HeadGazeError, ValueError):
            resolved = None
            reasons.append("ANALYSIS_SOURCE_REFERENCE_RESOLUTION_FAILED")
        if resolved is None:
            reasons.append("ANALYSIS_SOURCE_REFERENCE_MISSING")
        elif getattr(resolved, "analysis_source_id", analysis_source_id) != analysis_source_id:
            reasons.append("ANALYSIS_SOURCE_REFERENCE_MISMATCH")

        # ``resolve_reference`` identifies the logical reference, but the
        # immutable object carries the stronger video/transfer lineage.  A
        # source-aware preflight must validate both; otherwise a source-scoped
        # variant could still point at an old reference with the same logical
        # id after a Sync rerun.
        reference = None
        if resolved is not None:
            try:
                aoi = self._library_service.get_aoi(project_id, aoi_id)
                reference = next(
                    (
                        item
                        for item in tuple(getattr(aoi, "references", ()))
                        if item.reference_id == resolved.reference_id
                    ),
                    None,
                )
            except (HeadGazeError, ValueError, AttributeError):
                reference = None
        if resolved is not None and reference is None:
            reasons.append("ANALYSIS_SOURCE_REFERENCE_ARTIFACT_MISSING")
        elif reference is not None:
            reference_source = source
            reference_source_recording = str(
                getattr(resolved, "source_recording_id", "") or recording_id
            )
            if reference_source_recording != recording_id:
                try:
                    reference_source = self._analysis_source_service.resolve_source(
                        ResolveAnalysisSourceRequest(
                            project_id=project_id,
                            recording_id=reference_source_recording,
                            source_id=analysis_source_id,
                        )
                    )
                except Exception:
                    reference_source = None
            ref_is_rebound = bool(
                getattr(reference, "reference_origin_source_id", None)
                or getattr(reference, "derived_from_reference_id", None)
                or getattr(reference, "reuse_reason", None)
            )
            ref_vkey = str(getattr(reference, "video_identity_key", "") or "").strip()
            target_vkey = str(getattr(reference_source or source, "video_identity_key", "") or "").strip()
            if ref_vkey and target_vkey and ref_vkey == target_vkey:
                ref_is_rebound = True

            expected_reference_fields = {
                "analysis_source_id": analysis_source_id,
                "analysis_source_kind": "synced_external",
                "source_video_sha256": str(getattr(reference_source, "video_sha256", "") or ""),
                "transfer_run_id": str(getattr(reference_source, "transfer_run_id", "") or ""),
                "alignment_id": str(getattr(reference_source, "alignment_id", "") or ""),
                "event_projection_id": str(getattr(reference_source, "event_projection_id", "") or ""),
            }
            for field, expected in expected_reference_fields.items():
                if ref_is_rebound and field in (
                    "source_video_sha256",
                    "transfer_run_id",
                    "alignment_id",
                    "event_projection_id",
                ):
                    continue
                actual = str(getattr(reference, field, "") or "")
                if not expected or actual != expected:
                    reasons.append(f"ANALYSIS_SOURCE_REFERENCE_{field.upper()}_MISMATCH")

        anchor = self._initialization_service.get_anchor(
            project_id, recording_id, aoi_id, analysis_source_id
        )
        if anchor is None:
            reasons.append("ANALYSIS_SOURCE_LOCAL_ANCHOR_MISSING")
        else:
            if str(getattr(anchor, "analysis_source_id", "original_scene")) != analysis_source_id:
                reasons.append("ANALYSIS_SOURCE_ANCHOR_MISMATCH")
            anchor_is_rebound = bool(
                getattr(anchor, "reference_origin_source_id", None)
                or getattr(anchor, "derived_from_anchor_id", None)
                or getattr(anchor, "reuse_reason", None)
            )
            anchor_vkey = str(getattr(anchor, "video_identity_key", "") or "").strip()
            source_vkey = str(getattr(source, "video_identity_key", "") or "").strip()
            if anchor_vkey and source_vkey and anchor_vkey == source_vkey:
                anchor_is_rebound = True

            if str(getattr(anchor, "analysis_source_kind", "synced_external") or "") != "synced_external":
                reasons.append("ANALYSIS_SOURCE_ANCHOR_ANALYSIS_SOURCE_KIND_MISMATCH")

            if not anchor_is_rebound:
                expected_sha = str(getattr(source, "video_sha256", "") or "")
                anchor_sha = str(getattr(anchor, "source_video_sha256", "") or "")
                if expected_sha and anchor_sha and anchor_sha != expected_sha:
                    reasons.append("ANALYSIS_SOURCE_ANCHOR_VIDEO_MISMATCH")
                elif expected_sha and not anchor_sha:
                    reasons.append("ANALYSIS_SOURCE_ANCHOR_PROVENANCE_MISSING")
                for field, expected in (
                    ("transfer_run_id", str(getattr(source, "transfer_run_id", "") or "")),
                    ("alignment_id", str(getattr(source, "alignment_id", "") or "")),
                    ("event_projection_id", str(getattr(source, "event_projection_id", "") or "")),
                ):
                    actual = str(getattr(anchor, field, "") or "")
                    if not expected or actual != expected:
                        reasons.append(f"ANALYSIS_SOURCE_ANCHOR_{field.upper()}_MISMATCH")

        frame_count = int(getattr(source, "total_frames", 0) or 0)
        if not str(getattr(source, "video_path", "") or "") or frame_count <= 0:
            reasons.append("ANALYSIS_SOURCE_VIDEO_UNAVAILABLE")
        if anchor is not None and frame_count > 0:
            if not 0 <= anchor.frame_idx < frame_count:
                reasons.append("ANCHOR_FRAME_OUT_OF_RANGE")
            if range_mode == TrackingRangeMode.CUSTOM.value:
                if start_frame is None or end_frame is None or start_frame > end_frame:
                    reasons.append("CUSTOM_RANGE_INVALID")
                elif start_frame < 0 or end_frame >= frame_count:
                    reasons.append("CUSTOM_RANGE_OUT_OF_BOUNDS")

        tracker_available = getattr(capability, "backend", "UNAVAILABLE") == "REAL"
        tracker_reason = getattr(capability, "reason", None)
        if not tracker_available:
            reasons.append("TRACKER_UNAVAILABLE")
        if range_mode == TrackingRangeMode.FULL_VIDEO.value and not bool(
            getattr(capability, "supports_backward", False)
        ):
            reasons.append("BACKWARD_PROPAGATION_UNAVAILABLE")
        return TrackingReadiness(
            **common,
            reference_type=(str(resolved.reference_type) if resolved else None),
            reference_id=(resolved.reference_id if resolved else None),
            variant_id=(resolved.variant_id if resolved else None),
            anchor_id=(anchor.anchor_id if anchor else None),
            anchor_frame_idx=(anchor.frame_idx if anchor else None),
            anchor_frame_time_us=(anchor.frame_time_us if anchor else None),
            video_available=frame_count > 0,
            frame_count=frame_count or None,
            tracker_available=tracker_available,
            tracker_reason=tracker_reason,
            status="READY" if not reasons else "NOT_READY",
            blocking_reasons=reasons,
            source_video_sha256=str(getattr(source, "video_sha256", "") or "") or None,
            transfer_run_id=getattr(source, "transfer_run_id", None),
            alignment_id=getattr(source, "alignment_id", None),
            event_projection_id=getattr(source, "event_projection_id", None),
        )
