"""Headless GPS geofence geometry, auto-epoch preview, and batch commit service."""

from __future__ import annotations

import json
import math
from bisect import bisect_left, bisect_right
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from headgaze_v01.api.contracts import (
    CommitGeofenceEpochsRequest,
    CommitGeofenceEpochsResultDTO,
    EpochFactorAssignmentDTO,
    GeofenceEpochPreviewDTO,
    GeofenceIntervalCandidateDTO,
    GeofenceZoneDTO,
    GetGeofenceSetRequest,
    LatLonPointDTO,
    PreviewGeofenceEpochsRequest,
    ProjectGeofenceSetDTO,
    RecordingGeofenceCommitDTO,
    ResolveAnalysisSourceRequest,
    ResolveEpochConditionRequest,
    SaveGeofenceSetRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.epoch_models import (
    EpochSection,
    EpochSectionRevision,
    EpochTimeQuality,
    EpochV2RevisionStatus,
    condition_factor_ids,
    factors_conflict,
    utc_now_iso,
)
from headgaze_v01.application.epoch_naming import (
    build_design_code_map,
    format_condition_display_name,
)
from headgaze_v01.application.epoch_time_boundaries import EpochTimeBoundaryResolver
from headgaze_v01.application.epoch_v2_service import EpochV2Service
from headgaze_v01.application.geofence_models import (
    GeofenceShape,
    GeofenceZone,
    LatLonPoint,
    ProjectGeofenceSet,
)
from headgaze_v01.application.gps_track_service import GpsTrackService
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.epoch_store import EpochStore
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore

_EARTH_RADIUS_M = 6_371_000.0
_DEFAULT_FPS = 30.0


def haversine_distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return _EARTH_RADIUS_M * c


def _project_enu_m(
    lat: float,
    lon: float,
    ref_lat: float,
    ref_lon: float,
) -> tuple[float, float]:
    cos_lat = math.cos(math.radians(ref_lat))
    x = math.radians(lon - ref_lon) * _EARTH_RADIUS_M * cos_lat
    y = math.radians(lat - ref_lat) * _EARTH_RADIUS_M
    return x, y


def _point_to_segment_distance_m(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    dx = bx - ax
    dy = by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def point_in_circle(
    lat: float,
    lon: float,
    center: LatLonPoint,
    radius_m: float,
    buffer_m: float = 0.0,
) -> bool:
    return haversine_distance_m(lat, lon, center.lat, center.lon) <= float(radius_m) + max(0.0, float(buffer_m))


def point_in_polygon(
    lat: float,
    lon: float,
    vertices: Sequence[LatLonPoint],
    buffer_m: float = 0.0,
) -> bool:
    if len(vertices) < 3:
        return False
    ref_lat = sum(v.lat for v in vertices) / len(vertices)
    ref_lon = sum(v.lon for v in vertices) / len(vertices)
    px, py = _project_enu_m(lat, lon, ref_lat, ref_lon)
    poly = [_project_enu_m(v.lat, v.lon, ref_lat, ref_lon) for v in vertices]

    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-18) + xi):
            inside = not inside
        j = i
    if inside:
        return True
    if buffer_m <= 0.0:
        return False
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        if _point_to_segment_distance_m(px, py, ax, ay, bx, by) <= float(buffer_m):
            return True
    return False


def point_in_zone(lat: float, lon: float, zone: GeofenceZone) -> bool:
    if zone.shape == GeofenceShape.CIRCLE:
        if zone.center is None or zone.radius_m is None:
            return False
        return point_in_circle(lat, lon, zone.center, zone.radius_m, zone.buffer_m)
    return point_in_polygon(lat, lon, zone.vertices, zone.buffer_m)


class GpsGeofenceService:
    """Manage project-shared GPS geofences and derive Epoch V2 sections from GPS trajectories."""

    def __init__(
        self,
        filesystem_store: FilesystemStore,
        epoch_v2_service: EpochV2Service,
        gps_track_service: GpsTrackService,
        analysis_source_service: Any = None,
    ) -> None:
        self._filesystem_store = filesystem_store
        self._store = EpochStore(filesystem_store)
        self._epoch_v2 = epoch_v2_service
        self._gps = gps_track_service
        self._analysis_sources = analysis_source_service

    # ------------------------------------------------------------------
    # Project Geofence Set CRUD
    # ------------------------------------------------------------------
    def get_geofence_set(self, request: GetGeofenceSetRequest) -> ProjectGeofenceSetDTO:
        loaded = self._store.load_geofence_set(request.project_id)
        if loaded is None:
            return ProjectGeofenceSetDTO(
                project_id=request.project_id,
                geofence_revision_id="",
                zones=[],
            )
        return self._geofence_set_dto(loaded)

    def save_geofence_set(self, request: SaveGeofenceSetRequest) -> ProjectGeofenceSetDTO:
        zones = tuple(self._zone_model(item) for item in request.zones)
        design_rev = request.design_revision_id
        if design_rev is None:
            active_design = self._store.load_design(request.project_id)
            design_rev = active_design.design_revision_id if active_design is not None else None
        model = ProjectGeofenceSet(
            project_id=request.project_id,
            geofence_revision_id=f"gf_{new_ulid()[:12]}",
            design_revision_id=design_rev,
            zones=zones,
        )
        saved = self._store.save_geofence_set(model)
        return self._geofence_set_dto(saved)

    # ------------------------------------------------------------------
    # Preview & Batch Commit
    # ------------------------------------------------------------------
    def preview_epochs(self, request: PreviewGeofenceEpochsRequest) -> GeofenceEpochPreviewDTO:
        zones = self._resolve_zones(request.project_id, request.zones)
        design = self._store.load_design(request.project_id)
        total_frames, frame_rate, _sha = self._resolve_recording_media(
            request.project_id,
            request.recording_id,
            request.analysis_source_id,
            hint_total_frames=request.total_frames,
            hint_frame_rate=request.frame_rate,
        )
        from headgaze_v01.api.contracts import GetGpsTrackRequest

        try:
            track = self._gps.get_track(
                GetGpsTrackRequest(
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    analysis_source_id=request.analysis_source_id,
                )
            )
        except HeadGazeError as error:
            return GeofenceEpochPreviewDTO(
                project_id=request.project_id,
                recording_id=request.recording_id,
                analysis_source_id=request.analysis_source_id,
                aligned=False,
                warnings=[str(error)],
            )

        if not track.aligned:
            return GeofenceEpochPreviewDTO(
                project_id=request.project_id,
                recording_id=request.recording_id,
                analysis_source_id=request.analysis_source_id,
                aligned=False,
                warnings=[track.failure_reason or f"GPS alignment status: {track.alignment_quality}"],
            )

        candidates, hit_counts, dur_ms, warnings = self._compute_candidates(
            project_id=request.project_id,
            recording_id=request.recording_id,
            analysis_source_id=request.analysis_source_id,
            track_points=track.points,
            zones=zones,
            design=design,
            total_frames=total_frames,
            frame_rate=frame_rate,
        )
        return GeofenceEpochPreviewDTO(
            project_id=request.project_id,
            recording_id=request.recording_id,
            analysis_source_id=request.analysis_source_id,
            aligned=True,
            candidates=[
                GeofenceIntervalCandidateDTO.model_validate(item)
                for item in candidates
            ],
            zone_hit_counts=hit_counts,
            zone_duration_ms=dur_ms,
            warnings=warnings,
        )

    def commit_epochs(self, request: CommitGeofenceEpochsRequest) -> CommitGeofenceEpochsResultDTO:
        zones = self._resolve_zones(request.project_id, request.zones)
        design = (
            self._store.load_design(request.project_id, request.design_revision_id)
            if request.design_revision_id
            else self._store.load_design(request.project_id)
        )
        if design is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "Please create at least one Factor and Level before computing Epoch intervals.",
            )

        target_ids: list[str] = []
        seen: set[str] = set()
        raw_targets = request.recording_ids if request.recording_ids else [request.recording_id]
        for raw in raw_targets:
            rid = str(raw or "").strip()
            if rid and rid not in seen:
                seen.add(rid)
                target_ids.append(rid)
        if not target_ids:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "At least one recording_id is required.")

        raw_primary = str(request.recording_id or "").strip()
        primary_id = raw_primary if raw_primary in target_ids else target_ids[0]
        from headgaze_v01.api.contracts import GetGpsTrackRequest

        results: list[RecordingGeofenceCommitDTO] = []
        primary_revision_dto = None
        total_added = 0
        warnings: list[str] = []

        for rid in target_ids:
            try:
                track = self._gps.get_track(
                    GetGpsTrackRequest(
                        project_id=request.project_id,
                        recording_id=rid,
                        analysis_source_id=request.analysis_source_id,
                    )
                )
            except HeadGazeError as error:
                results.append(
                    RecordingGeofenceCommitDTO(recording_id=rid, status="skipped", reason=str(error))
                )
                warnings.append(f"{rid}: {error}")
                continue
            if not track.aligned:
                msg = track.failure_reason or "GPS track is not time-aligned."
                results.append(
                    RecordingGeofenceCommitDTO(recording_id=rid, status="skipped", reason=msg)
                )
                warnings.append(f"{rid}: {msg}")
                continue

            total_frames, frame_rate, video_sha256 = self._resolve_recording_media(
                request.project_id,
                rid,
                request.analysis_source_id,
            )
            active_id = self._store._load_v2_active_revision_id(
                request.project_id, rid, request.analysis_source_id
            )
            parent = None
            if active_id:
                parent = self._store.load_section_revision(
                    request.project_id, rid, active_id, request.analysis_source_id
                )
                if parent.status == EpochV2RevisionStatus.FINALIZED:
                    msg = "Epoch revision is already finalized; reopen before recomputing."
                    results.append(
                        RecordingGeofenceCommitDTO(recording_id=rid, status="skipped", reason=msg)
                    )
                    warnings.append(f"{rid}: {msg}")
                    continue
                if total_frames <= 0:
                    total_frames = parent.total_frames
                if not video_sha256:
                    video_sha256 = parent.video_sha256
                parent = self._epoch_v2.move_to_design(parent, design) or parent

            candidates, _hits, _dur, rec_warnings = self._compute_candidates(
                project_id=request.project_id,
                recording_id=rid,
                analysis_source_id=request.analysis_source_id,
                track_points=track.points,
                zones=zones,
                design=design,
                total_frames=total_frames,
                frame_rate=frame_rate,
            )
            warnings.extend(f"{rid}: {w}" for w in rec_warnings)

            existing_origins = self._epoch_v2._load_section_origins(
                request.project_id, rid, active_id
            )
            origin_by_sid = {
                str(entry.get("section_id") or ""): str(entry.get("origin") or "manual")
                for entry in existing_origins
                if entry.get("section_id") and not entry.get("deleted")
            }
            retained: list[EpochSection] = []
            replaced_gps_count = 0
            for sec in (parent.sections if parent else ()):
                sec_origin = origin_by_sid.get(sec.section_id, "manual")
                if request.replace_previous_gps and sec_origin == "gps_geofence":
                    replaced_gps_count += 1
                    continue
                retained.append(sec)

            conditions = tuple(parent.conditions if parent else ())
            condition_ids = {c.condition_id for c in conditions}
            seen_cond_keys: dict[tuple[str, str], str] = {}
            new_sections: list[EpochSection] = []
            new_origins: list[dict[str, Any]] = []
            idx_path = self._epoch_v2._timestamp_index_path(
                request.project_id, rid, request.analysis_source_id
            )

            retained_factor_ids = condition_factor_ids(conditions)
            for cand in candidates:
                start_f = int(cand["start_frame_idx"])
                end_f = int(cand["end_frame_idx"])
                # Never overwrite kept intervals of the same factor: clip around
                # them. Intervals of other factors (e.g. frame-labelled task
                # phases) may overlap GPS intervals.
                cand_factors = frozenset({str(cand["factor_id"])})
                blocked = False
                for manual_sec in retained:
                    if not factors_conflict(
                        cand_factors,
                        retained_factor_ids.get(str(manual_sec.condition_id), frozenset()),
                    ):
                        continue
                    if EpochV2Service._ranges_overlap(
                        start_f, end_f, manual_sec.start_frame_idx, manual_sec.end_frame_idx
                    ):
                        if start_f < manual_sec.start_frame_idx <= end_f:
                            end_f = manual_sec.start_frame_idx - 1
                        elif start_f <= manual_sec.end_frame_idx < end_f:
                            start_f = manual_sec.end_frame_idx + 1
                        else:
                            blocked = True
                            break
                if blocked or end_f < start_f:
                    continue

                key = (cand["factor_id"], cand["level_id"])
                condition_id = seen_cond_keys.get(key)
                if condition_id is None:
                    cond_dto = self._epoch_v2.resolve_condition(
                        ResolveEpochConditionRequest(
                            project_id=request.project_id,
                            design_revision_id=design.design_revision_id,
                            assignments=[
                                EpochFactorAssignmentDTO(
                                    factor_id=cand["factor_id"],
                                    level_id=cand["level_id"],
                                )
                            ],
                        )
                    )
                    condition_id = cond_dto.condition_id
                    seen_cond_keys[key] = condition_id
                    if condition_id not in condition_ids:
                        conditions = (*conditions, self._epoch_v2._condition_model(cond_dto))
                        condition_ids.add(condition_id)

                bounds = EpochTimeBoundaryResolver.resolve_section_bounds(
                    start_f,
                    end_f,
                    frame_rate=frame_rate,
                    start_time_us=cand["start_time_us"],
                    end_time_exclusive_us=cand["end_time_exclusive_us"],
                    quality=EpochTimeQuality.CFR_DERIVED,
                    timestamp_index_path=idx_path,
                )
                sec = EpochSection(
                    project_id=request.project_id,
                    recording_id=rid,
                    section_id=f"es_{new_ulid()[:12]}",
                    condition_id=condition_id,
                    design_revision_id=design.design_revision_id,
                    analysis_source_id=request.analysis_source_id,
                    analysis_source_kind=(
                        "synced_external" if str(request.analysis_source_id).startswith("sync:") else "original_scene"
                    ),
                    video_sha256=video_sha256,
                    start_frame_idx=start_f,
                    end_frame_idx=end_f,
                    start_time_us=bounds.start_time_us,
                    end_time_exclusive_us=bounds.end_time_exclusive_us,
                    time_quality=bounds.quality,
                    time_index_id=("video_timestamp.csv" if bounds.quality == EpochTimeQuality.INDEXED else None),
                    note=f"GPS Geofence: {cand['zone_name']}",
                )
                new_sections.append(sec)
                new_origins.append(
                    {
                        "section_id": sec.section_id,
                        "origin": "gps_geofence",
                        "zone_id": cand["zone_id"],
                        "zone_name": cand["zone_name"],
                        "overlap_trimmed": bool(cand["overlap_trimmed"]),
                        "original_start_frame_idx": int(start_f),
                        "original_end_frame_idx": int(end_f),
                        "original_factor_id": str(cand["factor_id"]),
                        "original_level_id": str(cand["level_id"]),
                        "override": False,
                        "deleted": False,
                    }
                )

            retained_ids = {s.section_id for s in retained}
            merged_origins = [
                dict(entry)
                for entry in existing_origins
                if entry.get("section_id") in retained_ids
            ]
            merged_origins.extend(new_origins)
            sidecars = {
                "section_origins.json": json.dumps(merged_origins, ensure_ascii=False, indent=2),
            }
            all_sections = tuple(
                sorted((*retained, *new_sections), key=lambda s: (s.start_frame_idx, s.section_id))
            )
            revision = EpochSectionRevision(
                epoch_revision_id="",
                project_id=request.project_id,
                recording_id=rid,
                parent_revision_id=active_id,
                status=EpochV2RevisionStatus.DRAFT,
                design_revision_id=design.design_revision_id,
                analysis_source_id=request.analysis_source_id,
                analysis_source_kind=(
                    "synced_external" if str(request.analysis_source_id).startswith("sync:") else "original_scene"
                ),
                video_sha256=video_sha256,
                total_frames=max(0, int(total_frames)),
                sections=all_sections,
                conditions=conditions,
                design=design,
            )
            committed = self._store.commit_section_revision(revision, sidecars)
            rev_dto = self._epoch_v2._revision_dto(committed)
            if rid == primary_id or primary_revision_dto is None:
                primary_revision_dto = rev_dto
            total_added += len(new_sections)
            results.append(
                RecordingGeofenceCommitDTO(
                    recording_id=rid,
                    status="committed",
                    epoch_revision_id=committed.epoch_revision_id,
                    added_count=len(new_sections),
                    kept_manual_count=len(retained),
                    replaced_gps_count=replaced_gps_count,
                )
            )

        return CommitGeofenceEpochsResultDTO(
            project_id=request.project_id,
            primary_recording_id=primary_id,
            results=results,
            primary_revision=primary_revision_dto,
            total_added_count=total_added,
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _resolve_zones(
        self,
        project_id: str,
        override: Optional[list[GeofenceZoneDTO]],
    ) -> tuple[GeofenceZone, ...]:
        if override is not None:
            return tuple(self._zone_model(item) for item in override)
        loaded = self._store.load_geofence_set(project_id)
        return loaded.zones if loaded is not None else ()

    def _resolve_recording_media(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        *,
        hint_total_frames: int = 0,
        hint_frame_rate: Optional[float] = None,
    ) -> tuple[int, float, str]:
        total_frames = int(hint_total_frames or 0)
        fps = float(hint_frame_rate or 0.0)
        sha = ""

        if self._analysis_sources is not None:
            try:
                src = self._analysis_sources.resolve_source(
                    ResolveAnalysisSourceRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id=analysis_source_id,
                    )
                )
                if total_frames <= 0:
                    total_frames = int(getattr(src, "total_frames", 0) or 0)
                if fps <= 0:
                    fps = float(getattr(src, "fps", 0.0) or 0.0)
                sha = str(getattr(src, "video_sha256", "") or "")
            except Exception:
                pass

        if total_frames <= 0 or fps <= 0:
            try:
                rec_dir = self._filesystem_store.recording_path(project_id, recording_id)
                cache_path = rec_dir / "derived" / "media_cache" / "sceneview.json"
                if cache_path.is_file():
                    payload = json.loads(cache_path.read_text(encoding="utf-8"))
                    media = payload.get("media") or {}
                    if total_frames <= 0:
                        total_frames = int(media.get("total_frames") or 0)
                    if fps <= 0:
                        fps = float(media.get("fps") or 0.0)
                    if not sha:
                        sha = str(payload.get("video_sha256") or "")
            except Exception:
                pass

        return max(0, total_frames), (fps if fps > 0 else _DEFAULT_FPS), sha

    def _compute_candidates(
        self,
        *,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        track_points: Iterable[Any],
        zones: Sequence[GeofenceZone],
        design: Any,
        total_frames: int,
        frame_rate: float,
    ) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, int], list[str]]:
        warnings: list[str] = []
        active_zones = [
            z for z in zones if z.enabled and z.factor_id.strip() and z.level_id.strip()
        ]
        unbound = [z.name for z in zones if z.enabled and (not z.factor_id.strip() or not z.level_id.strip())]
        if unbound:
            warnings.append(f"Skipped unbound geofences: {', '.join(unbound)}")

        # Times on this source's video: the scene clock for the original scene,
        # the frame sync map for a synced source (5.2-5.7 s later on the AIS
        # recording; using the scene clock put every Epoch that much early).
        points = list(track_points)
        on_scene_clock = str(analysis_source_id or "original_scene") == "original_scene"
        timed = []
        for p in points:
            t_us = getattr(p, "source_time_us", None)
            if t_us is None and on_scene_clock:
                t_us = p.t_session_us
            if t_us is not None:
                timed.append((int(t_us), p))
        if points and not timed and not on_scene_clock:
            warnings.append(
                "This synced source has no frame sync map, so GPS times cannot be placed on its "
                "video. Rebuild the synced analysis source."
            )
            return [], {}, {}, warnings
        timed.sort(key=lambda item: item[0])
        pts = [p for _t, p in timed]
        times_by_point = {id(p): t for t, p in timed}
        if not pts or not active_zones:
            return [], {}, {}, warnings

        # Lookup readable display names + condition codes (A1, B2, ...) from current design when present.
        level_names: dict[tuple[str, str], str] = {}
        if design is not None:
            _, code_map = build_design_code_map(design)
            for factor in getattr(design, "factors", ()):
                for level in getattr(factor, "levels", ()):
                    cond_code = code_map.get((factor.factor_id, level.level_id), ("", "", ""))[2]
                    compact = format_condition_display_name(factor.display_name, level.display_name)
                    if cond_code and compact == cond_code:
                        level_names[(factor.factor_id, level.level_id)] = cond_code
                    elif cond_code:
                        level_names[(factor.factor_id, level.level_id)] = f"{cond_code} · {level.display_name}"
                    else:
                        level_names[(factor.factor_id, level.level_id)] = compact

        zone_by_id = {z.zone_id: z for z in active_zones}
        zone_order = {z.zone_id: idx for idx, z in enumerate(active_zones)}

        # Step 1: Per-point highest-priority matching zone
        point_matches: list[tuple[int, Optional[str], bool]] = []
        for pt in pts:
            t_us = times_by_point[id(pt)]
            if t_us < 0:
                # Track points before video start cannot form negative session frames cleanly; still track
                t_us = 0
            hits = [z for z in active_zones if point_in_zone(float(pt.latitude), float(pt.longitude), z)]
            if not hits:
                point_matches.append((t_us, None, False))
                continue
            hits.sort(key=lambda z: (int(z.priority), zone_order[z.zone_id]))
            point_matches.append((t_us, hits[0].zone_id, len(hits) > 1))

        # Step 2: Collapse consecutive runs of the same winning zone_id
        raw_runs: list[dict[str, Any]] = []
        for t_us, zid, had_overlap in point_matches:
            if zid is None:
                if raw_runs and raw_runs[-1]["zone_id"] is not None:
                    raw_runs.append({"zone_id": None, "start_us": t_us, "end_us": t_us, "count": 1, "overlap": False})
                continue
            if raw_runs and raw_runs[-1]["zone_id"] == zid:
                raw_runs[-1]["end_us"] = max(raw_runs[-1]["end_us"], t_us)
                raw_runs[-1]["count"] += 1
                raw_runs[-1]["overlap"] = raw_runs[-1]["overlap"] or had_overlap
            else:
                raw_runs.append(
                    {"zone_id": zid, "start_us": t_us, "end_us": t_us, "count": 1, "overlap": had_overlap}
                )

        # Remove sentinel None markers and merge same-zone gaps within gap_merge_ms
        zone_runs = [r for r in raw_runs if r["zone_id"] is not None]
        merged_runs: list[dict[str, Any]] = []
        # Check if any OTHER zone hit occurred chronologically between two runs of same zone
        for idx, run in enumerate(zone_runs):
            zid = run["zone_id"]
            if merged_runs and merged_runs[-1]["zone_id"] == zid:
                gap_us = run["start_us"] - merged_runs[-1]["end_us"]
                max_gap_us = int(zone_by_id[zid].gap_merge_ms) * 1000
                if gap_us <= max_gap_us:
                    merged_runs[-1]["end_us"] = max(merged_runs[-1]["end_us"], run["end_us"])
                    merged_runs[-1]["count"] += run["count"]
                    merged_runs[-1]["overlap"] = merged_runs[-1]["overlap"] or run["overlap"]
                    continue
            merged_runs.append(dict(run))

        # Resolve timeline once for frame conversion
        idx_path = self._epoch_v2._timestamp_index_path(project_id, recording_id, analysis_source_id)
        timeline = EpochTimeBoundaryResolver._load_timeline(idx_path) if idx_path else None
        if total_frames <= 0 and timeline is not None:
            total_frames = len(timeline.frame_indices)

        candidates: list[dict[str, Any]] = []
        hit_counts: dict[str, int] = {}
        dur_ms_map: dict[str, int] = {}
        prev_end_frame = -1

        for run in merged_runs:
            zone = zone_by_id[run["zone_id"]]
            start_us = max(0, int(run["start_us"]))
            end_us = max(start_us, int(run["end_us"]))
            dwell_ms = (end_us - start_us) // 1000
            if dwell_ms < int(zone.min_dwell_ms):
                continue

            start_f, end_f = self._time_range_to_frames(
                start_us, end_us, timeline=timeline, frame_rate=frame_rate, total_frames=total_frames
            )
            trimmed = bool(run["overlap"])
            if start_f <= prev_end_frame:
                start_f = prev_end_frame + 1
                trimmed = True
            if total_frames > 0 and start_f >= total_frames:
                continue
            if end_f < start_f:
                continue

            prev_end_frame = end_f
            end_excl_us = end_us if end_us > start_us else start_us + int(round(1_000_000.0 / max(1.0, frame_rate)))
            span_dur_ms = max(0, (end_excl_us - start_us) // 1000)

            hit_counts[zone.zone_id] = hit_counts.get(zone.zone_id, 0) + 1
            dur_ms_map[zone.zone_id] = dur_ms_map.get(zone.zone_id, 0) + span_dur_ms
            display_name = level_names.get((zone.factor_id, zone.level_id), zone.name)
            candidates.append(
                {
                    "candidate_id": f"gc_{new_ulid()[:10]}",
                    "zone_id": zone.zone_id,
                    "zone_name": zone.name,
                    "factor_id": zone.factor_id,
                    "level_id": zone.level_id,
                    "display_name": display_name,
                    "color_hex": zone.color_hex,
                    "start_frame_idx": int(start_f),
                    "end_frame_idx": int(end_f),
                    "start_time_us": int(start_us),
                    "end_time_exclusive_us": int(end_excl_us),
                    "duration_ms": int(span_dur_ms),
                    "point_count": int(run["count"]),
                    "overlap_trimmed": trimmed,
                }
            )

        return candidates, hit_counts, dur_ms_map, warnings

    @staticmethod
    def _time_range_to_frames(
        start_us: int,
        end_us: int,
        *,
        timeline: Any,
        frame_rate: float,
        total_frames: int,
    ) -> tuple[int, int]:
        if timeline is not None and len(getattr(timeline, "timestamps_ms", ())) > 0:
            ts = timeline.timestamps_ms
            base_ms = float(timeline.scene_frame_0_ms)
            start_ms = base_ms + start_us / 1000.0
            end_ms = base_ms + end_us / 1000.0
            start_f = max(0, min(len(ts) - 1, bisect_left(ts, start_ms)))
            end_f = max(start_f, min(len(ts) - 1, bisect_right(ts, end_ms) - 1))
        else:
            fps = float(frame_rate or _DEFAULT_FPS)
            start_f = max(0, int(round(start_us * fps / 1_000_000.0)))
            end_f = max(start_f, int(round(end_us * fps / 1_000_000.0)))
        if total_frames > 0:
            start_f = min(start_f, total_frames - 1)
            end_f = min(end_f, total_frames - 1)
        return start_f, max(start_f, end_f)

    # ------------------------------------------------------------------
    # Conversion helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _zone_model(dto: GeofenceZoneDTO) -> GeofenceZone:
        return GeofenceZone(
            zone_id=str(dto.zone_id or "").strip() or f"gz_{new_ulid()[:10]}",
            name=dto.name.strip(),
            shape=GeofenceShape(dto.shape),
            center=LatLonPoint(lat=dto.center.lat, lon=dto.center.lon) if dto.center is not None else None,
            radius_m=float(dto.radius_m) if dto.radius_m is not None else None,
            vertices=tuple(LatLonPoint(lat=v.lat, lon=v.lon) for v in dto.vertices),
            factor_id=str(dto.factor_id or "").strip(),
            level_id=str(dto.level_id or "").strip(),
            priority=int(dto.priority),
            min_dwell_ms=int(dto.min_dwell_ms),
            gap_merge_ms=int(dto.gap_merge_ms),
            buffer_m=float(dto.buffer_m),
            color_hex=str(dto.color_hex or "#F59E0B"),
            enabled=bool(dto.enabled),
        )

    @staticmethod
    def _geofence_set_dto(model: ProjectGeofenceSet) -> ProjectGeofenceSetDTO:
        return ProjectGeofenceSetDTO(
            schema_version=model.schema_version,
            project_id=model.project_id,
            geofence_revision_id=model.geofence_revision_id,
            design_revision_id=model.design_revision_id,
            updated_at_utc=model.updated_at_utc,
            zones=[
                GeofenceZoneDTO(
                    zone_id=z.zone_id,
                    name=z.name,
                    shape=z.shape.value,
                    center=(
                        LatLonPointDTO(lat=z.center.lat, lon=z.center.lon)
                        if z.center is not None
                        else None
                    ),
                    radius_m=z.radius_m,
                    vertices=[LatLonPointDTO(lat=v.lat, lon=v.lon) for v in z.vertices],
                    factor_id=z.factor_id,
                    level_id=z.level_id,
                    priority=z.priority,
                    min_dwell_ms=z.min_dwell_ms,
                    gap_merge_ms=z.gap_merge_ms,
                    buffer_m=z.buffer_m,
                    color_hex=z.color_hex,
                    enabled=z.enabled,
                )
                for z in model.zones
            ],
        )
