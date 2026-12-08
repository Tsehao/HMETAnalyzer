"""Project-level Summary read model aggregation.

The service deliberately performs the source catalog and external-media
checks in one backend request.  Summary widgets therefore consume immutable
rows instead of issuing per-cell filesystem scans.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from headgaze_v01.api.contracts import (
    ListAnalysisSourcesRequest,
    ListEventRunsRequest,
    ListRecordingsRequest,
    ListSummaryRecordingsRequest,
    SummaryActivityDTO,
    SummaryRecordingDTO,
    SummaryRecordingListResponse,
)
from headgaze_v01.application.analysis_source_service import AnalysisSourceService
from headgaze_v01.application.aoi.mapping_state import aoi_mapping_state
from headgaze_v01.application.data_service import DataService
from headgaze_v01.application.relative_media import MEDIA_MANIFEST_NAME

logger = logging.getLogger(__name__)

_NATIVE_EVENT_LABELS = frozenset({"fixation", "saccade", "blink"})
_COMPLETED_RUN_STATES = frozenset({"completed", "succeeded"})
_EPOCH_STATUS_RANK = {"draft": 1, "needs_review": 2, "finalized": 3}
_RECENT_ACTIVITY_LIMIT = 6


def _utc_moment(value: Any) -> datetime | None:
    """Parse a stored timestamp; records without a usable one are not listed."""

    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


class SummaryRecordingService:
    """Build the source-aware project Summary read model."""

    def __init__(
        self,
        data_service: DataService,
        analysis_source_service: AnalysisSourceService,
        *,
        event_service: Any = None,
    ) -> None:
        self._data = data_service
        self._sources = analysis_source_service
        self._events = event_service
        self._gaze_stats_cache: dict[str, tuple[tuple[int, int], tuple[float | None, bool]]] = {}

    def list_recordings(
        self,
        request: ListSummaryRecordingsRequest,
    ) -> SummaryRecordingListResponse:
        """Aggregate recording details, source counts and media status once."""

        recordings_response = self._data.list_recordings(
            ListRecordingsRequest(
                project_id=request.project_id,
                limit=request.limit,
                offset=request.offset,
            )
        )
        # One source-catalog request covers the project.  Do not call the
        # source service from each table cell or from each recording row.
        source_response = self._sources.list_sources(
            ListAnalysisSourcesRequest(project_id=request.project_id)
        )
        source_by_recording: dict[str, list[Any]] = {}
        for source in source_response.sources:
            source_by_recording.setdefault(str(source.recording_id), []).append(source)

        rows: list[SummaryRecordingDTO] = []
        activity: list[tuple[datetime, SummaryActivityDTO]] = []
        for recording in recordings_response.recordings:
            recording_id = str(recording.recording_id)
            sources = source_by_recording.get(recording_id, [])
            ready_count = sum(1 for source in sources if bool(source.available))
            blocked_count = sum(
                1
                for source in sources
                if str(getattr(source, "kind", "")) == "synced_external"
                and not bool(getattr(source, "available", False))
            )
            video = self._external_video_status(request.project_id, recording_id)
            valid_percent, native_events = self._gaze_stats(request.project_id, recording_id)
            scene_duration_us = next(
                (
                    int(getattr(source, "duration_us", 0) or 0)
                    for source in sources
                    if str(getattr(source, "kind", "")) == "original_scene"
                ),
                0,
            )
            completed_runs = self._completed_event_runs(request.project_id, recording_id)
            epoch_status, epoch_at = self._epoch_state(request.project_id, recording_id)
            mapping_status, published_at = self._mapping_state(request.project_id, recording_id)
            participant_id = getattr(recording, "participant_id", None)
            milestones = (
                ("import", recording.created_at_utc, ""),
                ("events", max((run.created_at_utc for run in completed_runs), default=None), ""),
                ("aoi", published_at, ""),
                ("epoch", epoch_at, epoch_status),
            )
            for kind, stamp, state in milestones:
                moment = _utc_moment(stamp) if stamp else None
                if moment is not None:
                    activity.append((moment, SummaryActivityDTO(
                        kind=kind,
                        recording_id=recording_id,
                        participant_id=participant_id,
                        at_utc=moment.isoformat(),
                        status=state,
                    )))
            rows.append(
                SummaryRecordingDTO(
                    project_id=str(recording.project_id),
                    recording_id=recording_id,
                    participant_id=getattr(recording, "participant_id", None),
                    status=str(getattr(recording.status, "value", recording.status)),
                    adapter_id=str(recording.adapter_id),
                    created_at_utc=str(recording.created_at_utc),
                    gaze_rows_total=int(recording.gaze_rows_total),
                    gaze_valid_percent=valid_percent,
                    duration_s=self._scene_duration_s(
                        request.project_id, recording_id, scene_duration_us
                    ),
                    native_events_available=native_events,
                    event_run_count=len(completed_runs),
                    mapping_status=mapping_status,
                    epoch_status=epoch_status,
                    scene_frames_total=getattr(recording, "scene_frames_total", None),
                    data_version=getattr(recording, "data_version", None),
                    size_bytes=int(getattr(recording, "size_bytes", 0) or 0),
                    available_source_count=ready_count,
                    blocked_source_count=blocked_count,
                    external_video_status=video["status"],
                    external_video_file_name=video.get("file_name"),
                    external_video_reason=video.get("reason"),
                    **self._stream_fields(request.project_id, recording_id),
                )
            )
        return SummaryRecordingListResponse(
            project_id=request.project_id,
            recordings=rows,
            total_count=int(recordings_response.total_count),
            source_root=self._source_root(request.project_id, rows),
            recent_activity=[
                item
                for _moment, item in sorted(activity, key=lambda pair: pair[0], reverse=True)[
                    :_RECENT_ACTIVITY_LIMIT
                ]
            ],
        )

    def _recording_dir(self, project_id: str, recording_id: str) -> Path | None:
        store = getattr(self._data, "store", None)
        if store is None:
            return None
        try:
            return Path(store.recording_path(project_id, recording_id))
        except (OSError, ValueError):
            return None

    def _stream_fields(self, project_id: str, recording_id: str) -> dict[str, Any]:
        """Optional stream states: file checks and one small JSON, no data parsing."""
        from headgaze_v01.application.media_resolver import stems_from_provider
        from headgaze_v01.application.stream_bindings import load_stream_bindings, resolve_streams

        recording_dir = self._recording_dir(project_id, recording_id)
        if recording_dir is None:
            return {}
        stems = stems_from_provider(getattr(self._sources, "external_video_stems_provider", None))
        try:
            streams = resolve_streams(recording_dir, external_video_stems=stems)
            stale = load_stream_bindings(recording_dir).stale
        except OSError:
            return {}
        return {
            "streams": {role: source.status for role, source in streams.items()},
            "stream_files": {role: source.file_name for role, source in streams.items() if source.file_name},
            "stale_streams": sorted(stale),
        }

    def _gaze_stats(self, project_id: str, recording_id: str) -> tuple[float | None, bool]:
        """Read validity and native-event presence once per parquet version."""

        recording_dir = self._recording_dir(project_id, recording_id)
        if recording_dir is None:
            return None, False
        path = recording_dir / "gaze_samples.parquet"
        try:
            file_stat = path.stat()
            version = (file_stat.st_mtime_ns, file_stat.st_size)
            cache_key = str(path)
            cached = self._gaze_stats_cache.get(cache_key)
            if cached is not None and cached[0] == version:
                return cached[1]
            names = set(pq.read_schema(path).names)
            columns = [name for name in ("gaze_valid", "vendor_event_type") if name in names]
            table = pq.read_table(path, columns=columns) if columns else None
            percent: float | None = None
            native = False
            if table is not None and table.num_rows > 0:
                if "gaze_valid" in names:
                    # Null flags are not valid samples.
                    valid = pc.sum(table["gaze_valid"].cast(pa.int8())).as_py() or 0
                    percent = round(100.0 * int(valid) / table.num_rows, 2)
                if "vendor_event_type" in names:
                    labels = pc.unique(table["vendor_event_type"]).to_pylist()
                    native = any(
                        str(label).strip().casefold() in _NATIVE_EVENT_LABELS
                        for label in labels
                        if label is not None
                    )
        except (AttributeError, KeyError, OSError, ValueError, pa.ArrowException) as error:
            logger.debug(
                "Gaze statistics unavailable project_id=%s recording_id=%s: %s",
                project_id,
                recording_id,
                error,
            )
            return None, False
        result = (percent, native)
        self._gaze_stats_cache[cache_key] = (version, result)
        return result

    def _scene_duration_s(
        self,
        project_id: str,
        recording_id: str,
        catalog_duration_us: int,
    ) -> float | None:
        """Prefer the source catalog, then the import-seeded media cache."""

        if catalog_duration_us > 0:
            return round(catalog_duration_us / 1_000_000.0, 3)
        recording_dir = self._recording_dir(project_id, recording_id)
        if recording_dir is None:
            return None
        try:
            cache = json.loads(
                (recording_dir / "derived" / "media_cache" / "sceneview.json").read_text(
                    encoding="utf-8"
                )
            )
            duration = float(cache["media"]["duration_s"])
        except (KeyError, OSError, TypeError, ValueError):
            return None
        return round(duration, 3) if duration > 0 else None

    def _completed_event_runs(self, project_id: str, recording_id: str) -> list[Any]:
        if self._events is None:
            return []
        try:
            response = self._events.list_runs(
                ListEventRunsRequest(project_id=project_id, recording_id=recording_id)
            )
        except Exception as error:  # noqa: BLE001 - one bad run must not hide Summary
            logger.debug("Event runs unavailable recording_id=%s: %s", recording_id, error)
            return []
        return [
            run
            for run in response.event_runs
            if str(run.status).casefold() in _COMPLETED_RUN_STATES
        ]

    def _mapping_state(self, project_id: str, recording_id: str) -> tuple[str, str | None]:
        recording_dir = self._recording_dir(project_id, recording_id)
        return ("none", None) if recording_dir is None else aoi_mapping_state(recording_dir)

    def _epoch_state(self, project_id: str, recording_id: str) -> tuple[str, str | None]:
        """Return the most complete active Epoch revision and when it was saved."""

        recording_dir = self._recording_dir(project_id, recording_id)
        if recording_dir is None:
            return "none", None
        epoch_dir = recording_dir / "derived" / "e2"
        best = "none"
        best_at: str | None = None
        try:
            active = json.loads((epoch_dir / "active.json").read_text(encoding="utf-8"))
            for revision_id in (active.get("by_source") or {}).values():
                name = str(revision_id)
                if Path(name).name != name:
                    continue
                try:
                    manifest = json.loads(
                        (epoch_dir / "r" / name / "manifest.json").read_text(encoding="utf-8")
                    )
                except (OSError, ValueError):
                    # A deleted revision must not hide another source's progress.
                    continue
                status = str(manifest.get("status") or "").casefold()
                if _EPOCH_STATUS_RANK.get(status, 0) > _EPOCH_STATUS_RANK.get(best, 0):
                    best = status
                    best_at = str(
                        manifest.get("finalized_at_utc") or manifest.get("created_at_utc") or ""
                    ) or None
        except (AttributeError, OSError, ValueError):
            return best, best_at
        return best, best_at

    def _source_root(self, project_id: str, rows: list[SummaryRecordingDTO]) -> str | None:
        """Resolve the common raw-data folder from relative media manifests."""

        parents: list[str] = []
        for row in rows:
            recording_dir = self._recording_dir(project_id, row.recording_id)
            if recording_dir is None:
                continue
            try:
                manifest = json.loads(
                    (recording_dir / MEDIA_MANIFEST_NAME).read_text(encoding="utf-8")
                )
                relative = str(manifest.get("source_recording_relative_path") or "")
            except (AttributeError, OSError, ValueError):
                continue
            if relative:
                parents.append(
                    os.path.normpath(os.path.join(os.fspath(recording_dir), relative, os.pardir))
                )
        if not parents:
            return None
        try:
            return os.path.commonpath(parents)
        except ValueError:
            return None

    def _external_video_status(
        self,
        project_id: str,
        recording_id: str,
    ) -> dict[str, str | None]:
        checker = getattr(self._sources, "external_video_status", None)
        if callable(checker):
            result = checker(project_id, recording_id)
            if isinstance(result, dict):
                status = str(result.get("status") or "not_detected")
                if status not in {"detected", "not_detected", "unreadable"}:
                    status = "unreadable"
                return {
                    "status": status,
                    "file_name": result.get("file_name"),
                    "reason": result.get("reason"),
                }
        # A test/future source catalog that does not yet implement media
        # inspection must not infer detection from a source's READY state.
        return {
            "status": "not_detected",
            "file_name": None,
            "reason": "External/action video inspection is unavailable.",
        }

