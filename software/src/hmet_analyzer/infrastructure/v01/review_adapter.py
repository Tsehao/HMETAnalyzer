"""V01 Review Adapter implementing ReviewPort."""

from __future__ import annotations

import copy
import csv
import json
from bisect import bisect_left
from collections.abc import Iterator
from pathlib import Path
import threading
import uuid

import numpy as np
import pyarrow.parquet as pq

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import (
    GetEventTimelineWindowRequest,
    GetGazePageRequest,
    GetGazeWindowPageRequest,
    ListEventRunsRequest,
    ResolveAnalysisSourceRequest,
)
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    CorrectionRequest,
    CorrectionStatus,
    EditedSeedMask,
    FrameRangeSelection,
    MaskSource,
    ReviewDraftStatus,
    ReviewEditType,
    ReviewIssueStatus,
    TrackState,
)
from headgaze_v01.application.aoi.rle import decode_mask, encode_mask
from headgaze_v01.application.aoi.trackers.base import TrackedFrameResult
from headgaze_v01.application.aoi.recompute_service import (
    CutiePropagationBackend,
    RecomputeProgress,
    RecomputeService,
)
from headgaze_v01.application.aoi.review_revision_service import (
    ReviewRevisionConflict,
    ReviewRevisionService,
    ReviewRevisionValidationError,
    ReviewRebuildResult,
)
from headgaze_v01.application.aoi.v3_review_artifacts import (
    V3ReviewArtifactError,
    locate_v3_indexed_artifact,
    read_v3_artifact_index,
    read_v3_verified_csv,
)
from headgaze_v01.application.event_input_resolution import (
    read_shared_vendor_event_groups,
)
from headgaze_v01.events.vendor import group_vendor_events

from hmet_analyzer.application.dto.review import (
    ConfidenceIntervalView,
    CorrectionRequestView,
    EditedSeedMaskView,
    EventItemView,
    FixationReviewCommitRequest,
    FixationReviewCommitResult,
    GazeSampleView,
    AoiMappingSummaryView,
    MappingAssignmentView,
    MappingAnnotationView,
    MappingFrameDataView,
    MappingFrameStateView,
    MappingOverlayExportView,
    MappingRunStatisticsView,
    MappingBranchView,
    MappingMaskView,
    MappingVersionView,
    PublishedMappingView,
    PublishReviewSessionRequest,
    PublishReviewSessionResult,
    ReviewBatchResultView,
    ReviewBatchView,
    ReviewBatchProgressView,
    ReviewDraftView,
    ReviewFixationContextView,
    ReviewFixationView,
    ReviewReferenceView,
    ReviewIssueView,
    ReviewSessionSummaryView,
    ReviewSessionView,
    RecomputeProgressView,
    RecomputeResultView,
)
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.review_port import ReviewPort
from hmet_analyzer.infrastructure.logging.logger import log_event
from headgaze_v01.infrastructure.artifact_read_cache import cached_read, copy_rows
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.infrastructure.v01.mapping_overlay_exporter import (
    export_canonical_overlay_video,
)

# Cache kinds for parsed run artifacts.  Each names the parser, so the same
# file may be cached under different interpretations without collisions.
_MAPPING_CSV_KIND = "review_mapping_csv/v1"
_RUN_MANIFEST_KIND = "review_run_manifest_json/v1"
_V3_INDEX_KIND = "review_v3_index/v1"
_V3_VERIFIED_CSV_KIND = "review_v3_verified_csv/v1"


def _load_json_document(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_run_manifest(path: Path) -> object:
    """Parse a run manifest once per file version.

    Callers get a private deep copy because manifest payloads flow into DTOs
    and entry dictionaries.  Read and parse errors raise, and are not cached,
    so callers keep their existing ``except`` handling.
    """
    return copy.deepcopy(
        cached_read(path, _RUN_MANIFEST_KIND, lambda: _load_json_document(path), size_factor=3)
    )


class V01ReviewAdapter(ReviewPort):
    """Adapts HeadGazeEngine data and event stores to ReviewPort."""

    MAX_GAZE_WINDOW_SAMPLES = 20_000

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine
        # Shared cache: revision snapshots are expensive to normalize and must
        # not be rebuilt for every video frame.
        self._native_events_cache_guard = threading.Lock()
        self._native_events_cache: dict[tuple[object, ...], tuple[EventItemView, ...]] = {}
        self._native_events_locks: dict[tuple[str, str], threading.Lock] = {}
        # Page bootstrap and the Event player can request the same first gaze
        # batch concurrently.  Cache the bounded, immutable DTO conversion by
        # source-file stat metadata and coalesce identical reads so a context
        # refresh performs one parquet scan instead of two.
        self._gaze_batch_cache_guard = threading.Lock()
        self._gaze_batch_cache: dict[
            tuple[object, ...], tuple[GazeSampleView, ...]
        ] = {}
        self._gaze_batch_locks: dict[tuple[str, str, int, int], threading.Lock] = {}
        mapping_versions = getattr(engine, "mapping_version_service", None)
        self._review_revisions = (
            ReviewRevisionService(
                engine.store,
                mapping_versions,
                getattr(engine, "analysis_source_service", None),
                getattr(engine, "aoi_library_service", None),
            )
            if mapping_versions is not None
            else None
        )

    def get_gaze_batch(
        self,
        project_id: str,
        recording_id: str,
        offset: int = 0,
        limit: int = 100,
    ) -> list[GazeSampleView]:
        try:
            cache_key = self._gaze_batch_cache_key(project_id, recording_id, offset, limit)
            lock_key = (project_id, recording_id, int(offset), int(limit))
            if cache_key is not None:
                with self._gaze_batch_cache_guard:
                    cached = self._gaze_batch_cache.get(cache_key)
                if cached is not None:
                    return list(cached)
                with self._gaze_batch_lock(lock_key):
                    # Re-read the signature after waiting; the source may have
                    # been replaced while another worker was reading it.
                    cache_key = self._gaze_batch_cache_key(
                        project_id, recording_id, offset, limit
                    )
                    if cache_key is not None:
                        with self._gaze_batch_cache_guard:
                            cached = self._gaze_batch_cache.get(cache_key)
                        if cached is not None:
                            return list(cached)
                    samples = self._read_gaze_batch(project_id, recording_id, offset, limit)
                    final_key = self._gaze_batch_cache_key(
                        project_id, recording_id, offset, limit
                    )
                    if final_key is not None:
                        with self._gaze_batch_cache_guard:
                            # Keep only the current version for this request;
                            # a replaced recording must not retain stale DTOs.
                            for old_key in tuple(self._gaze_batch_cache):
                                if (
                                    len(old_key) >= 4
                                    and old_key[0] == project_id
                                    and old_key[1] == recording_id
                                    and old_key[2] == int(offset)
                                    and old_key[3] == int(limit)
                                    and old_key != final_key
                                ):
                                    self._gaze_batch_cache.pop(old_key, None)
                            self._gaze_batch_cache[final_key] = tuple(samples)
                    return list(samples)
            return self._read_gaze_batch(project_id, recording_id, offset, limit)
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def _gaze_batch_cache_key(
        self,
        project_id: str,
        recording_id: str,
        offset: int,
        limit: int,
    ) -> tuple[object, ...] | None:
        gaze_path, _frame_path = self._native_events_paths(project_id, recording_id)
        signature = self._file_signature(gaze_path)
        if signature is None:
            return None
        return (project_id, recording_id, int(offset), int(limit), signature)

    def _gaze_batch_lock(
        self,
        key: tuple[str, str, int, int],
    ) -> threading.Lock:
        with self._gaze_batch_cache_guard:
            return self._gaze_batch_locks.setdefault(key, threading.Lock())

    def _read_gaze_batch(
        self,
        project_id: str,
        recording_id: str,
        offset: int,
        limit: int,
    ) -> list[GazeSampleView]:
        req = GetGazePageRequest(
            project_id=project_id,
            recording_id=recording_id,
            columns=[
                "sample_id",
                "t_session_us",
                "gaze_x_px",
                "gaze_y_px",
                "gaze_valid",
                "coordinate_space",
            ],
            start_sample_id=offset,
            limit=limit,
        )
        res = self._engine.get_gaze_page(req)

        # Convert pyarrow record batch / dict records to GazeSampleView.
        samples: list[GazeSampleView] = []
        if res.rows:
            for idx, r in enumerate(res.rows):
                samples.append(
                    GazeSampleView(
                        sample_id=r.get("sample_id", offset + idx),
                        timestamp_ms=float(r.get("t_session_us", 0.0)) / 1000.0,
                        x_px=float(r["gaze_x_px"]) if r.get("gaze_x_px") is not None else 0.0,
                        y_px=float(r["gaze_y_px"]) if r.get("gaze_y_px") is not None else 0.0,
                        valid=bool(r.get("gaze_valid", True)),
                        confidence=(
                            float(r["confidence"])
                            if r.get("confidence") is not None
                            else None
                        ),
                        coordinate_space=str(
                            r.get("coordinate_space") or "scene_camera_raw_pixel"
                        ),
                    )
                )
        return samples

    def get_gaze_window(
        self,
        project_id: str,
        recording_id: str,
        start_us: int,
        end_us: int,
    ) -> list[GazeSampleView]:
        """Read exact gaze rows by session time, paging without rate estimates."""
        try:
            if int(end_us) < int(start_us):
                raise ValueError("end_us must be greater than or equal to start_us")
            samples: list[GazeSampleView] = []
            offset = 0
            while True:
                response = self._engine.get_gaze_window_page(
                    GetGazeWindowPageRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        start_us=int(start_us),
                        end_us=int(end_us),
                        columns=[
                            "sample_id",
                            "t_session_us",
                            "gaze_x_px",
                            "gaze_y_px",
                            "gaze_valid",
                            "coordinate_space",
                        ],
                        offset=offset,
                        limit=5000,
                    )
                )
                for index, row in enumerate(response.rows):
                    if len(samples) >= self.MAX_GAZE_WINDOW_SAMPLES:
                        raise RuntimeError(
                            "gaze playback window exceeded the bounded "
                            f"{self.MAX_GAZE_WINDOW_SAMPLES:,}-sample limit"
                        )
                    samples.append(
                        GazeSampleView(
                            sample_id=int(row.get("sample_id", offset + index)),
                            timestamp_ms=float(row.get("t_session_us", 0.0)) / 1000.0,
                            x_px=(
                                float(row["gaze_x_px"])
                                if row.get("gaze_x_px") is not None
                                else 0.0
                            ),
                            y_px=(
                                float(row["gaze_y_px"])
                                if row.get("gaze_y_px") is not None
                                else 0.0
                            ),
                            valid=bool(row.get("gaze_valid", True)),
                            coordinate_space=str(
                                row.get("coordinate_space")
                                or "scene_camera_raw_pixel"
                            ),
                        )
                    )
                next_cursor = response.next_cursor
                if next_cursor is None:
                    break
                next_offset = int(next_cursor)
                if next_offset <= offset:
                    raise RuntimeError(
                        "V01 gaze time-window pagination did not advance"
                    )
                offset = next_offset
            return samples
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_events(
        self,
        project_id: str,
        recording_id: str,
        run_id: str | None = None,
    ) -> list[EventItemView]:
        try:
            if run_id == NATIVE_EVENT_RUN_ID:
                return self._get_native_events(project_id, recording_id)
            runs_req = ListEventRunsRequest(project_id=project_id, recording_id=recording_id)
            runs_res = self._engine.list_event_runs(runs_req)

            selected = next(
                (
                    run for run in runs_res.event_runs
                    if run.status.lower() in {"completed", "succeeded"}
                    and (run_id is None or run.event_run_id == run_id)
                ),
                None,
            )
            if selected is None:
                return []
            timeline = self._engine.get_event_timeline_window(
                GetEventTimelineWindowRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    event_run_id=selected.event_run_id,
                    start_us=0,
                    duration_us=86_400_000_000,
                    max_sample_points=1,
                )
            )
            frame_times = self._event_frame_times(project_id, recording_id)
            frame_timestamps = tuple(item[1] for item in frame_times)
            return [
                EventItemView(
                    event_id=e.event_id,
                    event_type=e.event_type,
                    start_time_ms=e.start_us / 1000.0,
                    end_time_ms=e.end_us / 1000.0,
                    duration_ms=e.duration_ms,
                    start_frame=(
                        self._nearest_frame(frame_times, e.start_us, frame_timestamps)
                        if frame_times
                        else None
                    ),
                    end_frame=(
                        self._nearest_frame(frame_times, e.end_us, frame_timestamps)
                        if frame_times
                        else None
                    ),
                )
                for e in timeline.events
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    @staticmethod
    def _file_signature(path: Path | None) -> tuple[str, int, int] | None:
        if path is None:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        return (str(path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))

    def _native_events_paths(
        self,
        project_id: str,
        recording_id: str,
    ) -> tuple[Path | None, Path | None]:
        store = getattr(self._engine, "store", None)
        recording_path = getattr(store, "recording_path", None)
        if not callable(recording_path):
            return None, None
        try:
            rec_path = Path(recording_path(project_id, recording_id))
        except (OSError, TypeError, ValueError):
            return None, None
        gaze_path = rec_path / "gaze_samples.parquet"
        if not gaze_path.exists():
            canonical_path = rec_path / "canonical" / "gaze_samples.parquet"
            gaze_path = canonical_path if canonical_path.exists() else gaze_path
        return gaze_path, rec_path / "derived" / "aoi" / "frames.parquet"

    def _native_events_cache_key(
        self,
        project_id: str,
        recording_id: str,
    ) -> tuple[object, ...] | None:
        gaze_path, frame_path = self._native_events_paths(project_id, recording_id)
        gaze_signature = self._file_signature(gaze_path)
        if gaze_signature is None:
            return None
        return (project_id, recording_id, gaze_signature, self._file_signature(frame_path))

    def _native_events_lock(self, project_id: str, recording_id: str) -> threading.Lock:
        pair = (project_id, recording_id)
        with self._native_events_cache_guard:
            return self._native_events_locks.setdefault(pair, threading.Lock())

    def _get_native_events(
        self,
        project_id: str,
        recording_id: str,
    ) -> list[EventItemView]:
        """Return native events with stat-keyed caching and request coalescing."""
        cache_key = self._native_events_cache_key(project_id, recording_id)
        if cache_key is not None:
            with self._native_events_cache_guard:
                cached = self._native_events_cache.get(cache_key)
            if cached is not None:
                return list(cached)
            with self._native_events_lock(project_id, recording_id):
                cache_key = self._native_events_cache_key(project_id, recording_id)
                if cache_key is not None:
                    with self._native_events_cache_guard:
                        cached = self._native_events_cache.get(cache_key)
                    if cached is not None:
                        return list(cached)
                events = self._compute_native_events(project_id, recording_id)
                final_key = self._native_events_cache_key(project_id, recording_id)
                if final_key is not None:
                    with self._native_events_cache_guard:
                        # Keep one version per canonical gaze file path.
                        for old_key in tuple(self._native_events_cache):
                            if (
                                len(old_key) >= 3
                                and old_key[0] == project_id
                                and old_key[1] == recording_id
                                and old_key != final_key
                            ):
                                self._native_events_cache.pop(old_key, None)
                        self._native_events_cache[final_key] = tuple(events)
                return list(events)
        return self._compute_native_events(project_id, recording_id)

    def _compute_native_events(
        self,
        project_id: str,
        recording_id: str,
    ) -> list[EventItemView]:
        """Resolve vendor events without requiring a persisted converter run.

        Imported recordings retain the original event label and sequence
        columns in the canonical gaze table.  The event selector should be
        useful immediately after import, so read those columns through the
        public V01 page API and materialize the same interval DTO used by a
        persisted event run.  No GUI code needs to know the storage layout.
        """
        rows: list[dict[str, object]] = []
        columns = [
            "sample_id",
            "t_session_us",
            "vendor_event_type",
            "vendor_event_number_raw",
        ]
        # The native QA summary groups the identical canonical label columns
        # at the same moment this method runs; reuse its shared, single-flight
        # grouping and read only the timestamp columns here.  ``None`` (no
        # canonical file yet, fake engines in tests) keeps the legacy path.
        gaze_path, _frame_path = self._native_events_paths(project_id, recording_id)
        shared_groups = (
            read_shared_vendor_event_groups(gaze_path) if gaze_path is not None else None
        )
        if shared_groups is not None:
            columns = ["sample_id", "t_session_us"]
        iter_batches = getattr(self._engine, "iter_gaze_batches", None)
        if callable(iter_batches):
            for batch in iter_batches(
                project_id=project_id,
                recording_id=recording_id,
                columns=columns,
                batch_size=50_000,
            ):
                rows.extend(batch.to_pylist())
        else:
            # Compatibility path for lightweight/fake engines that only expose
            # the public page API used by older integrations.
            cursor = 0
            while True:
                response = self._engine.get_gaze_page(
                    GetGazePageRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        columns=columns,
                        start_sample_id=cursor,
                        limit=5000,
                    )
                )
                page_rows = list(response.rows)
                if not page_rows:
                    break
                rows.extend(page_rows)
                next_cursor = response.next_cursor
                if next_cursor is None or int(next_cursor) <= cursor:
                    break
                cursor = int(next_cursor)

        if not rows:
            return []

        frame_times = self._event_frame_times(project_id, recording_id)
        frame_timestamps = tuple(item[1] for item in frame_times)
        if shared_groups is not None:
            groups = shared_groups
        else:
            vendor_types = [row.get("vendor_event_type") for row in rows]
            vendor_numbers = [row.get("vendor_event_number_raw") for row in rows]
            groups = group_vendor_events(vendor_types, vendor_numbers)
        events: list[EventItemView] = []
        for sequence, group in enumerate(groups, start=1):
            start_row = rows[group.first_index]
            end_row = rows[group.last_index]
            start_us = int(float(start_row.get("t_session_us", 0) or 0))
            end_us = int(float(end_row.get("t_session_us", start_us) or start_us))
            events.append(
                EventItemView(
                    event_id=f"native_event_{sequence:06d}",
                    event_type=group.event_type,
                    start_time_ms=start_us / 1000.0,
                    end_time_ms=end_us / 1000.0,
                    duration_ms=max(0.0, (end_us - start_us) / 1000.0),
                    start_frame=(
                        self._nearest_frame(frame_times, start_us, frame_timestamps)
                        if frame_times
                        else None
                    ),
                    end_frame=(
                        self._nearest_frame(frame_times, end_us, frame_timestamps)
                        if frame_times
                        else None
                    ),
                )
            )
        return events

    def _event_frame_times(self, project_id: str, recording_id: str) -> list[tuple[int, int]]:
        try:
            frame_path = self._engine.aoi_frame_index_service.ensure_frame_index(
                project_id, recording_id
            )
            rows = pq.read_table(frame_path, columns=["frame_idx", "timestamp"]).to_pylist()
            return [(int(row["frame_idx"]), int(float(row["timestamp"]) * 1_000_000)) for row in rows]
        except Exception as error:
            # Native event start/end frame numbers degrade to None without a
            # signal elsewhere, so the index failure must be attributable.
            log_event(
                "review.event_frame_times_unavailable",
                "Event frame-time index could not be loaded; native event frame numbers are omitted",
                level="WARNING",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
            )
            return []

    @staticmethod
    def _nearest_frame(
        frame_times: list[tuple[int, int]],
        timestamp_us: int,
        timestamps: tuple[int, ...] | None = None,
    ) -> int | None:
        if not frame_times:
            return None
        ordered_timestamps = timestamps or tuple(item[1] for item in frame_times)
        position = bisect_left(ordered_timestamps, int(timestamp_us))
        if position <= 0:
            return frame_times[0][0]
        if position >= len(frame_times):
            return frame_times[-1][0]
        before = frame_times[position - 1]
        after = frame_times[position]
        return before[0] if abs(before[1] - timestamp_us) <= abs(after[1] - timestamp_us) else after[0]

    def list_mapping_runs(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str | None = None,
    ) -> list[str]:
        """Discover mapping identities, with the version-graph source last.

        Review's current-page compatibility path historically selected the
        last returned identity as its default source.  A recording can have
        several completed AOI matching attempts, however, and lexical order
        is not a provenance rule.  Keep every completed identity available to
        legacy callers, but place identities referenced by the persisted
        Review graph after the historical identities so that the default
        remains the graph-backed source.  The graph is the only source that
        can carry Review lineage and published-version state.
        ``analysis_source_id`` is an optional source pin for post-Sync Review.
        When present, an artifact without an exact source declaration is not
        selectable; this prevents an external video from displaying a
        scene-space mapping run merely because both live under one recording.
        """
        try:
            aoi_dir = self._engine.store.recording_path(project_id, recording_id) / "derived" / "aoi"
            run_ids: set[str] = set()
            run_created_at: dict[str, str] = {}
            run_source_ids: dict[str, set[str]] = {}
            graph_mapping_run_ids: set[str] = set()

            def register_run(run_id: str, run_json: Path) -> None:
                run_ids.add(run_id)
                try:
                    payload = json.loads(run_json.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    return
                if not isinstance(payload, dict):
                    return
                source_set = run_source_ids.setdefault(run_id, set())
                source_id = (
                    str(payload.get("analysis_source_id") or "original_scene").strip()
                    or "original_scene"
                )
                source_set.add(source_id)
                transfer_run_id = str(payload.get("transfer_run_id") or "").strip()
                if transfer_run_id:
                    source_set.add(transfer_run_id)
                    source_set.add(f"sync:{transfer_run_id}")
                    if transfer_run_id.startswith("sync_"):
                        source_set.add(f"sync:{transfer_run_id[5:]}")
                if source_id.startswith("sync:"):
                    source_set.add(source_id[5:])
                if "sources" in run_json.parts:
                    try:
                        sources_idx = run_json.parts.index("sources")
                        if sources_idx + 1 < len(run_json.parts):
                            source_dir_name = run_json.parts[sources_idx + 1]
                            source_set.add(source_dir_name)
                    except (ValueError, IndexError):
                        pass
                created_at = str(payload.get("created_at_utc") or "").strip()
                if created_at and created_at > run_created_at.get(run_id, ""):
                    run_created_at[run_id] = created_at

            for path in (aoi_dir / "runs").glob("*.json") if (aoi_dir / "runs").exists() else ():
                run_id = self._completed_mapping_run_id(path, path.stem)
                if run_id:
                    register_run(run_id, path)
            tracking_runs = aoi_dir / "tracking_runs"
            if tracking_runs.exists():
                for run_dir in tracking_runs.iterdir():
                    run_json = run_dir / "run.json"
                    if not run_json.is_file():
                        continue
                    run_id = self._completed_mapping_run_id(run_json, run_dir.name)
                    if run_id:
                        register_run(run_id, run_json)
            # Sync-derived tracking runs live in an isolated source namespace
            # so they cannot overwrite the original-scene flat artifacts.
            # They are still valid Review mapping identities and must remain
            # discoverable through the V01 port.  Do not infer a run from a
            # parquet file alone: require the completed run manifest just as
            # the legacy paths do.
            sources_root = aoi_dir / "sources"
            if sources_root.exists():
                for source_dir in sources_root.iterdir():
                    if not source_dir.is_dir():
                        continue
                    for path in (source_dir / "runs").glob("*.json") if (source_dir / "runs").exists() else ():
                        run_id = self._completed_mapping_run_id(path, path.stem)
                        if run_id:
                            register_run(run_id, path)
                    source_tracking_runs = source_dir / "tracking_runs"
                    if source_tracking_runs.exists():
                        for run_dir in source_tracking_runs.iterdir():
                            run_json = run_dir / "run.json"
                            if not run_json.is_file():
                                continue
                            run_id = self._completed_mapping_run_id(run_json, run_dir.name)
                            if run_id:
                                register_run(run_id, run_json)
                    # Source-pinned AOI Define runs share the same namespace
                    # as tracking.  Discover them here as well so the Review
                    # selector can pass an exact external mapping identity to
                    # the V01 revision service; never infer one from a flat
                    # original-scene directory.
                    for run_json in self._iter_weighted_mapping_run_manifests(source_dir):
                        run_id = self._completed_mapping_run_id(
                            run_json,
                            run_json.parent.name,
                        )
                        if run_id:
                            register_run(run_id, run_json)
                    for directory_name in (
                        "fixation_attribution",
                        "fixation_attribution_runs",
                        "aoi_matching",
                    ):
                        run_root = source_dir / directory_name
                        if not run_root.exists():
                            continue
                        for run_json in run_root.glob("*/run.json"):
                            run_id = self._completed_mapping_run_id(
                                run_json,
                                run_json.parent.name,
                            )
                            if run_id:
                                register_run(run_id, run_json)
            # Fixation attribution, AOI continuation, and weighted evidence fusion runs
            # are the current AOI Define mapping artifacts. Keep all eligible.
            for run_json in self._iter_weighted_mapping_run_manifests(aoi_dir):
                run_id = self._completed_mapping_run_id(run_json, run_json.parent.name)
                if run_id:
                    register_run(run_id, run_json)
            for directory_name in ("fixation_attribution", "fixation_attribution_runs", "aoi_matching"):
                run_root = aoi_dir / directory_name
                if not run_root.exists():
                    continue
                for run_json in run_root.glob("*/run.json"):
                    run_id = self._completed_mapping_run_id(run_json, run_json.parent.name)
                    if run_id:
                        register_run(run_id, run_json)
            graph_path = aoi_dir / "review" / "mapping_graph.json"
            if graph_path.exists():
                try:
                    payload = json.loads(graph_path.read_text(encoding="utf-8"))
                    graph_mapping_run_ids.update(
                        mapping_run_id
                        for item in payload.get("versions", [])
                        if isinstance(item, dict)
                        and (mapping_run_id := str(item.get("mapping_run_id") or "").strip())
                    )
                    graph_mapping_run_ids.update(
                        mapping_run_id
                        for item in payload.get("branches", [])
                        if isinstance(item, dict)
                        and (mapping_run_id := str(item.get("mapping_run_id") or "").strip())
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            if not run_ids and any((aoi_dir / name).exists() for name in ("track_state.parquet", "masks.parquet")):
                run_ids.add("LEGACY_MAPPING")
                run_source_ids["LEGACY_MAPPING"] = {"original_scene"}
            # A graph reference is provenance metadata, not proof that its
            # source artifacts are still readable.  Only reorder identities
            # already discovered from a completed run manifest; a graph-only
            # ID must not make an incomplete/missing source selectable.
            def sort_key(run_id: str) -> tuple[int, str, int, str]:
                # When several mapping attempts exist, the most recently
                # completed source is the compatibility default used by the
                # Review page.  Fixtures and older workspaces without
                # timestamps retain their deterministic lexical order.
                # Runs with recorded timestamps take priority by created_at.
                # When timestamps are absent or identical, graph-backed runs
                # come after historical runs to preserve the Review graph default.
                created_at = run_created_at.get(run_id, "")
                in_graph = int(run_id in graph_mapping_run_ids)
                if created_at:
                    return (1, created_at, in_graph, run_id)
                return (0, "", in_graph, run_id)

            ordered = sorted(run_ids, key=sort_key)
            if analysis_source_id is not None:
                requested_source = str(analysis_source_id or "original_scene").strip() or "original_scene"
                ordered = [
                    run_id
                    for run_id in ordered
                    if requested_source in run_source_ids.get(run_id, set())
                ]
            return ordered
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    @staticmethod
    def _completed_mapping_run_id(path, fallback: str) -> str | None:
        """Return a run id only when its persisted execution completed.

        The Define page leaves failed attribution metadata beside successful
        runs.  Review must not treat those failed artifacts as selectable
        mapping sources.  Older tracking artifacts have no explicit status,
        so their run id remains valid when the metadata is otherwise readable.
        """
        try:
            payload = _read_run_manifest(path)
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(payload, dict):
            return None

        # Child runs must not be selectable in Review
        run_role = str(payload.get("run_role") or "").strip().lower()
        if run_role == "child":
            return None

        status = str(payload.get("status") or "").strip().upper()
        if status and status not in {"COMPLETED", "SUCCEEDED", "SUCCESS"}:
            return None
        execution_state = str(payload.get("execution_state") or "").strip().upper()
        if execution_state and execution_state != "COMPLETED":
            return None

        run_id = str(payload.get("run_id") or fallback or "").strip()
        return run_id or None

    @staticmethod
    def _iter_weighted_mapping_run_manifests(aoi_root: Path) -> Iterator[Path]:
        """Yield compact V3, Composite parent, and historical weighted-mapping run manifests."""
        legacy_root = aoi_root / "weighted_evidence_fusion"
        if legacy_root.is_dir():
            yield from legacy_root.glob("*/run.json")
        if aoi_root.is_dir():
            yield from aoi_root.glob("v3_*/run.json")
            yield from aoi_root.glob("cmp_*/run.json")

    @staticmethod
    def _version_view(
        version,
        *,
        mapping_run_created_at_utc: str | None = None,
        mapping_run_node_id: str | None = None,
    ) -> MappingVersionView:
        return MappingVersionView(
            version_id=version.version_id,
            mapping_run_id=version.mapping_run_id,
            parent_version_id=version.parent_version_id,
            branch_name=version.branch_name,
            version_number=version.version_number,
            status=version.status.value,
            created_at_utc=version.created_at_utc,
            created_by=version.created_by,
            source=version.source,
            approved_for_statistics=version.approved_for_statistics,
            artifact_ref=version.artifact_ref,
            analysis_source_id=getattr(version, "analysis_source_id", "original_scene"),
            analysis_source_kind=getattr(version, "analysis_source_kind", "original_scene"),
            source_video_sha256=getattr(version, "source_video_sha256", None),
            transfer_run_id=getattr(version, "transfer_run_id", None),
            alignment_id=getattr(version, "alignment_id", None),
            event_projection_id=getattr(version, "event_projection_id", None),
            mapping_run_created_at_utc=mapping_run_created_at_utc,
            mapping_run_node_id=mapping_run_node_id,
        )

    @staticmethod
    def _branch_view(branch) -> MappingBranchView:
        return MappingBranchView(
            branch_id=branch.branch_id,
            mapping_run_id=branch.mapping_run_id,
            name=branch.name,
            base_version_id=branch.base_version_id,
            head_version_id=branch.head_version_id,
            created_at_utc=branch.created_at_utc,
            created_by=branch.created_by,
            archived=branch.archived,
        )

    @staticmethod
    def _session_view(session) -> ReviewSessionView:
        return ReviewSessionView(
            review_session_id=session.review_session_id,
            mapping_run_id=session.mapping_run_id,
            version_id=session.version_id,
            reviewer=session.reviewer,
            status=session.status.value,
            started_at_utc=session.started_at_utc,
            completed_at_utc=session.completed_at_utc,
        )

    @staticmethod
    def _issue_view(issue) -> ReviewIssueView:
        return ReviewIssueView(
            issue_id=issue.issue_id,
            review_session_id=issue.review_session_id,
            aoi_id=issue.aoi_id,
            start_frame=issue.start_frame,
            end_frame=issue.end_frame,
            anchor_frame=issue.anchor_frame,
            issue_type=issue.issue_type,
            severity=issue.severity,
            source=issue.source,
            confidence_min=issue.confidence_min,
            status=issue.status.value,
            note=issue.note,
            correction_request_id=issue.correction_request_id,
        )

    def list_mapping_versions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingVersionView]:
        try:
            versions = self._engine.mapping_version_service.list_versions(
                project_id, recording_id, mapping_run_id
            )
            metadata_getter = getattr(
                self._engine.mapping_version_service,
                "get_mapping_run_display_metadata",
                None,
            )
            run_metadata = (
                metadata_getter(project_id, recording_id, mapping_run_id)
                if callable(metadata_getter)
                else {}
            )
            run_created_at = str(
                (run_metadata or {}).get("created_at_utc") or ""
            ).strip() or None
            run_node_id = str(
                (run_metadata or {}).get("node_id") or ""
            ).strip() or None
            return [
                self._version_view(
                    version,
                    mapping_run_created_at_utc=run_created_at,
                    mapping_run_node_id=run_node_id,
                )
                for version in versions
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def list_mapping_branches(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingBranchView]:
        try:
            branches = self._engine.mapping_version_service.list_branches(
                project_id, recording_id, mapping_run_id
            )
            return [self._branch_view(branch) for branch in branches]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def start_review_session(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        version_id: str | None = None,
        reviewer: str | None = None,
    ) -> ReviewSessionView:
        try:
            self._engine.aoi_correction_request_service.recover_interrupted(
                project_id,
                recording_id,
            )
            self._engine.mapping_version_service.recover_staging(
                project_id,
                recording_id,
            )
            if self._review_revisions is not None:
                try:
                    # A Review process can exit after marking a batch running
                    # but before persisting its final item state.  Recover
                    # before loading the session so the Page7 queue never
                    # presents a stale running draft as an active job.
                    self._review_revisions.recover_interrupted_batches(project_id)
                except (ReviewRevisionValidationError, OSError, ValueError) as error:
                    raise UserError(
                        code="REVIEW_BATCH_RECOVERY_FAILED",
                        title="Review 批次恢复失败",
                        message=str(error),
                        retryable=True,
                    ) from error
            session = self._engine.aoi_review_service.start_review_session(
                project_id,
                recording_id,
                mapping_run_id,
                version_id=version_id,
                reviewer=reviewer,
            )
            intervals = self._engine.aoi_review_service.list_confidence_intervals(
                project_id, recording_id, session.version_id
            )
            self._engine.aoi_review_service.ensure_system_issues(
                project_id, recording_id, session.review_session_id, intervals
            )
            return self._session_view(session)
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def list_review_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
    ) -> list[ReviewIssueView]:
        try:
            issues = self._engine.aoi_review_service.list_review_issues(
                project_id, recording_id, review_session_id
            )
            return [self._issue_view(issue) for issue in issues]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_confidence_intervals(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> list[ConfidenceIntervalView]:
        try:
            intervals = self._engine.aoi_review_service.list_confidence_intervals(
                project_id, recording_id, version_id
            )
            return [
                ConfidenceIntervalView(
                    start_frame=interval.start_frame,
                    end_frame=interval.end_frame,
                    aoi_id=interval.aoi_id,
                    level=interval.level.value,
                    min_confidence=interval.min_confidence,
                )
                for interval in intervals
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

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
            path = self._engine.mapping_version_service.artifact_file(
                project_id,
                recording_id,
                version_id,
                "masks.parquet",
            )
            if not path.is_file():
                return []
            table = pq.read_table(
                path,
                columns=["frame_idx", "aoi_id", "is_active", "rle_counts", "mask_width", "mask_height"],
                filters=[("frame_idx", "=", int(frame_index))],
            )
            palette = ("#3B82F6", "#F97316", "#22C55E", "#A855F7", "#E11D48")
            masks: list[MappingMaskView] = []
            for row in table.to_pylist():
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
                title="Mapping mask unavailable",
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
            version = self._engine.mapping_version_service.get_version(project_id, recording_id, version_id)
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
                title="Review source unavailable",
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
                title="Review source unavailable",
                message=str(error),
                retryable=True,
            ) from error

    @staticmethod
    def _fixation_annotation_status(fixation, assignment) -> str | None:
        if fixation.effective_decision != "AUTO":
            return fixation.effective_decision
        if assignment is not None and assignment.source in {"AUTO_V3", "AUTO_COMPOSITE"}:
            return fixation.automatic_status
        if assignment is not None:
            return assignment.assignment_status.value
        return fixation.automatic_status

    @staticmethod
    def _review_draft_view(draft) -> ReviewDraftView:
        reference = getattr(draft, "reference", None)
        return ReviewDraftView(
            draft_id=draft.draft_id,
            operation=draft.operation.value,
            status=draft.status.value,
            project_id=draft.project_id,
            recording_id=draft.recording_id,
            mapping_run_id=draft.mapping_run_id,
            branch_id=draft.branch_id,
            parent_version_id=draft.parent_version_id,
            object_id=draft.object_id,
            fixation_id=getattr(draft, "fixation_id", None),
            source_aoi_id=draft.source_aoi_id,
            target_aoi_id=draft.target_aoi_id,
            fixation_ids=tuple(draft.fixation_ids),
            ranges=tuple(draft.selection.ranges),
            reason=draft.reason,
            operator=draft.operator,
            idempotency_key=draft.idempotency_key,
            error_message=draft.error_message,
            committed_version_id=draft.committed_version_id,
            reference=(
                V01ReviewAdapter._review_reference_view(reference)
                if reference is not None
                else None
            ),
            automatic_aoi_id=getattr(draft, "automatic_aoi_id", None),
            automatic_status=getattr(draft, "automatic_status", None),
        )

    @staticmethod
    def _review_reference_view(reference) -> ReviewReferenceView:
        return ReviewReferenceView(
            reference_id=reference.reference_id,
            target_aoi_id=reference.target_aoi_id,
            source_project_id=reference.source_project_id,
            source_recording_id=reference.source_recording_id,
            source_frame_index=reference.source_frame_index,
            source_video_sha256=reference.source_video_sha256,
            frame_width=reference.frame_width,
            frame_height=reference.frame_height,
            mask_rle=reference.mask_rle,
            mask_sha256=reference.mask_sha256,
            source_method=reference.source_method,
            model_name=reference.model_name,
            model_version=reference.model_version,
            checkpoint=reference.checkpoint,
            prompt_points=tuple(reference.prompt_points),
            point_labels=tuple(reference.point_labels),
            scope_recording_ids=tuple(reference.scope_recording_ids),
        )

    @staticmethod
    def _review_batch_view(batch) -> ReviewBatchView:
        return ReviewBatchView(
            batch_id=batch.batch_id,
            project_id=batch.project_id,
            draft_ids=tuple(batch.draft_ids),
            recording_parent_versions=tuple(sorted(batch.recording_parent_versions.items())),
            publish_for_statistics=bool(batch.publish_for_statistics),
            status=batch.status.value,
            job_id=batch.job_id,
            idempotency_key=batch.idempotency_key,
            item_statuses=tuple(sorted(batch.item_statuses.items())),
            committed_version_ids=tuple(sorted(batch.committed_version_ids.items())),
            errors=tuple(sorted(batch.errors.items())),
        )

    @staticmethod
    def _select_revision_version(versions, branches, version_id: str | None):
        if version_id:
            selected = next((item for item in versions if item.version_id == version_id), None)
            if selected is None:
                raise ReviewRevisionValidationError(
                    f"mapping version '{version_id}' was not found"
                )
            return selected
        heads = [
            item
            for branch in branches
            if not branch.archived
            for item in versions
            if item.version_id == branch.head_version_id
        ]
        if heads:
            return max(heads, key=lambda item: (item.version_number, item.created_at_utc))
        approved = next((item for item in versions if item.approved_for_statistics), None)
        if approved is not None:
            return approved
        return max(versions, key=lambda item: (item.version_number, item.created_at_utc))

    def get_review_fixation_context(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        version_id: str | None = None,
        aoi_id: str | None = None,
        object_id: str | None = None,
    ) -> ReviewFixationContextView:
        """Resolve one paused-frame context from the selected source lineage."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            versions = self._engine.mapping_version_service.list_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError(
                    "the selected mapping run has no version graph"
                )
            branches = self._engine.mapping_version_service.list_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            frame = int(frame_index)
            effective = self._review_revisions.get_effective_snapshot(
                source, version_id=selected.version_id
            )
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            active_fixations = [
                item
                for item in fixations
                if item.start_frame <= frame <= item.end_frame
            ]
            if object_id:
                active_fixations = [
                    item for item in active_fixations if object_id in item.object_ids
                ]
            if aoi_id:
                aoi_fixations = [
                    item
                    for item in active_fixations
                    if any(
                        assignment.aoi_id == aoi_id
                        for assignment in item.assignments
                        if assignment.frame_index == frame
                    )
                ]
                # An already-unassigned object still belongs to the fixation.
                # Keep that fixation visible when the selected AOI is only the
                # operator's target card and no current assignment carries the
                # card ID anymore.
                if aoi_fixations:
                    active_fixations = aoi_fixations
            # Multiple overlapping fixations/objects must remain explicit.  A
            # context can still be shown, but no object is selected implicitly.
            fixation = active_fixations[0] if len(active_fixations) == 1 else None
            frame_assignments = [
                item
                for item in effective.assignments
                if item.frame_index == frame
            ]
            if object_id:
                frame_assignments = [
                    item for item in frame_assignments if item.object_id == object_id
                ]
            candidate_object_ids = tuple(
                dict.fromkeys(
                    item.object_id
                    for item in frame_assignments
                    if item.object_id
                )
            )
            # Matching artifacts may persist only a representative frame for
            # an ambiguous/unmatched fixation.  The fixation still has a
            # stable object identity, and Review must keep that paused frame
            # actionable so the operator can delete or rebuild the mapping.
            # Falling back to the active fixation membership also prevents a
            # valid AOI match from turning into the misleading “无对象” UI
            # state simply because the current frame has no AOI PNG row.
            if not candidate_object_ids:
                candidate_object_ids = tuple(
                    dict.fromkeys(
                        object_id
                        for fixation_item in active_fixations
                        for object_id in fixation_item.object_ids
                        if object_id
                    )
                )
            selected_object_id = object_id if object_id in candidate_object_ids else None
            if selected_object_id is None and len(candidate_object_ids) == 1:
                selected_object_id = candidate_object_ids[0]
            selected_assignment = next(
                (
                    item
                    for item in frame_assignments
                    if item.object_id == selected_object_id
                    and (not aoi_id or item.aoi_id == aoi_id)
                ),
                None,
            )
            if selected_assignment is None and selected_object_id is not None:
                # For a MANUAL_UNASSIGNED row, there is no AOI ID to match.
                # Prefer the selected object's effective row so the context
                # remains actionable for a later REBUILD.
                selected_assignment = next(
                    (
                        item
                        for item in frame_assignments
                        if item.object_id == selected_object_id
                    ),
                    None,
                )
            if selected_assignment is None and selected_object_id is not None:
                # The current frame can be outside the persisted representative
                # assignment rows while remaining inside the fixation.  Use
                # the fixation's object assignment as context metadata; the
                # actual range/rebuild operation still controls the frames
                # that will be written.
                selected_assignment = next(
                    (
                        item
                        for fixation_item in active_fixations
                        for item in fixation_item.assignments
                        if item.object_id == selected_object_id
                    ),
                    None,
                )
            candidate_aoi_ids = tuple(
                dict.fromkeys(
                    item.aoi_id
                    for item in effective.assignments
                    if item.frame_index == frame and item.aoi_id
                )
            )
            return ReviewFixationContextView(
                project_id=project_id,
                recording_id=recording_id,
                mapping_run_id=selected.mapping_run_id,
                version_id=selected.version_id,
                event_run_id=source.event_run_id,
                base_fixation_run_id=source.base_fixation_run_id,
                source_snapshot_hash=source.snapshot_hash,
                video_sha256=source.video_sha256,
                frame_index=frame,
                fixation_id=fixation.fixation_id if fixation is not None else None,
                fixation_start_frame=fixation.start_frame if fixation is not None else None,
                fixation_end_frame=fixation.end_frame if fixation is not None else None,
                object_ids=candidate_object_ids,
                selected_object_id=selected_object_id,
                selected_aoi_id=(
                    (
                        selected_assignment.aoi_id
                        if selected_assignment is not None and selected_assignment.aoi_id
                        else aoi_id
                    )
                ),
                candidate_aoi_ids=candidate_aoi_ids,
                paused=True,
                automatic_aoi_id=(
                    getattr(fixation, "automatic_aoi_id", None)
                    if fixation is not None
                    else None
                ),
                automatic_status=(
                    getattr(fixation, "automatic_status", None)
                    if fixation is not None
                    else None
                ),
                automatic_confidence=(
                    getattr(fixation, "automatic_confidence", None)
                    if fixation is not None
                    else None
                ),
                automatic_reason=(
                    getattr(fixation, "automatic_reason", None)
                    if fixation is not None
                    else None
                ),
                effective_decision=(
                    getattr(fixation, "effective_decision", "AUTO")
                    if fixation is not None
                    else "AUTO"
                ),
                effective_aoi_id=(
                    getattr(fixation, "effective_aoi_id", None)
                    if fixation is not None
                    else None
                ),
                effective_reason=(
                    getattr(fixation, "effective_reason", None)
                    if fixation is not None
                    else None
                ),
                decision_source=(
                    getattr(fixation, "decision_source", "AUTO_V3")
                    if fixation is not None
                    else "AUTO_V3"
                ),
                decision_version_id=selected.version_id,
            )
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATION_CONTEXT_INVALID",
                title="暂停帧无法用于 Review 修订",
                message=str(error),
                retryable=True,
            ) from error

    def get_review_fixations(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        version_id: str | None = None,
    ) -> list[ReviewFixationView]:
        """Return complete fixation membership from the selected lineage."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            try:
                versions = self._engine.mapping_version_service.list_versions(
                    project_id, recording_id, mapping_run_id
                )
            except Exception:
                versions = []
            if not versions:
                fallback_fixations = self._fallback_review_fixations(
                    project_id, recording_id, mapping_run_id
                )
                if fallback_fixations is not None:
                    return fallback_fixations
                raise ReviewRevisionValidationError(
                    "the selected mapping run has no version graph"
                )
            branches = self._engine.mapping_version_service.list_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            result: list[ReviewFixationView] = []
            for fixation in fixations:
                assignments = tuple(
                    MappingAssignmentView(
                        object_id=item.object_id,
                        frame_index=item.frame_index,
                        aoi_id=item.aoi_id,
                        assignment_status=item.assignment_status.value,
                        fixation_id=item.fixation_id,
                        event_run_id=item.event_run_id,
                        candidate_aoi_ids=tuple(item.candidate_aoi_ids),
                        semantic_label=item.semantic_label,
                        source=item.source,
                    )
                    for item in fixation.assignments
                )
                result.append(
                    ReviewFixationView(
                        fixation_id=fixation.fixation_id,
                        event_run_id=fixation.event_run_id,
                        start_frame=fixation.start_frame,
                        end_frame=fixation.end_frame,
                        onset_us=fixation.onset_us,
                        offset_us=fixation.offset_us,
                        x_px=fixation.x_px,
                        y_px=fixation.y_px,
                        object_ids=tuple(fixation.object_ids),
                        assignments=assignments,
                        automatic_aoi_id=getattr(fixation, "automatic_aoi_id", None),
                        automatic_status=getattr(fixation, "automatic_status", None),
                        automatic_confidence=getattr(fixation, "automatic_confidence", None),
                        automatic_confidence_class=getattr(
                            fixation, "automatic_confidence_class", None
                        ),
                        automatic_reason=getattr(fixation, "automatic_reason", None),
                        effective_decision=getattr(fixation, "effective_decision", "AUTO"),
                        effective_aoi_id=getattr(fixation, "effective_aoi_id", None),
                        effective_reason=getattr(fixation, "effective_reason", None),
                        decision_source=getattr(fixation, "decision_source", "AUTO_V3"),
                        decision_version_id=selected.version_id,
                    )
                )
            return result
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATIONS_LOAD_FAILED",
                title="Review fixation 读取失败",
                message=str(error),
                retryable=True,
            ) from error

    def _fallback_review_fixations(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[ReviewFixationView] | None:
        """Load fixation rows directly from artifacts when no version graph exists."""
        try:
            recording_path = self._engine.store.recording_path(project_id, recording_id)
            aoi_dir = recording_path / "derived" / "aoi"
            entries = self._mapping_artifact_entries(aoi_dir, (mapping_run_id,))
            if not entries:
                return None

            matching_by_aoi: dict[str, dict[str, object]] = {}
            base_entry: dict[str, object] | None = None
            for entry in sorted(
                entries,
                key=lambda item: (str(item.get("created_at") or ""), int(item.get("priority", 0))),
                reverse=True,
            ):
                kind = str(entry.get("kind") or "")
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                if kind == "aoi_matching":
                    aoi_key = str(payload.get("aoi_id") or entry.get("run_id") or "").strip()
                    if aoi_key and aoi_key not in matching_by_aoi:
                        matching_by_aoi[aoi_key] = entry
                elif kind == "weighted_evidence_fusion":
                    if base_entry is None:
                        base_entry = entry
                    matching_by_aoi[str(entry.get("run_id"))] = entry
                elif kind == "fixation_attribution" and base_entry is None:
                    base_entry = entry

            if base_entry is None:
                return None

            base_run_dir = Path(str(base_entry["run_dir"]))
            base_payload = base_entry.get("payload")
            base_payload = base_payload if isinstance(base_payload, dict) else {}
            pipeline_name = str(base_payload.get("pipeline") or "")
            is_composite_run = pipeline_name in {"composite_aoi_mapping", "aoi_composite_v1"}
            is_v3_run = pipeline_name == "weighted_evidence_fusion_v3"
            if is_composite_run:
                labels_file = base_run_dir / "fixation_aoi_labels.csv"
                if labels_file.is_file():
                    base_rows = self._read_mapping_csv(labels_file)
                else:
                    results_file = base_run_dir / "fixation_results.json"
                    if results_file.is_file():
                        try:
                            raw_decisions = json.loads(results_file.read_text(encoding="utf-8"))
                            base_rows = [
                                {
                                    "fixation_id": d.get("fixation_id"),
                                    "primary_aoi_id": d.get("primary_aoi_id"),
                                    "assignment_status": d.get("assignment_status"),
                                    "primary_score": d.get("primary_score"),
                                    "unmapped_reason": d.get("unmapped_reason"),
                                    "winning_strategy": d.get("winning_strategy"),
                                }
                                for d in raw_decisions
                            ]
                        except Exception:
                            base_rows = []
                    else:
                        base_rows = []
            elif is_v3_run:
                base_rows = self._read_v3_indexed_attributions(
                    base_run_dir,
                    expected_run_id=str(base_entry.get("run_id") or mapping_run_id),
                )
                if base_rows is None:
                    return None
            else:
                base_rows = self._read_mapping_csv(base_run_dir / "fixation_attributions.csv")
            if not base_rows:
                artifacts = base_payload.get("artifacts")
                raw = artifacts.get("attributions") if isinstance(artifacts, dict) else None
                if raw and not is_v3_run and not is_composite_run:
                    base_rows = self._read_mapping_csv(Path(str(raw)))
            if not base_rows and not is_v3_run and not is_composite_run:
                base_rows = self._read_mapping_csv(base_run_dir / "fixation_events.csv")
            if not base_rows:
                return None

            # Check for transferred action fixations with true start/end frame boundaries
            views_fixation_csv = recording_path / "views" / "action_external" / "fixations.csv"
            views_rows = self._read_mapping_csv(views_fixation_csv) if views_fixation_csv.is_file() else []
            views_by_fixation: dict[str, dict[str, object]] = {}
            for row in views_rows:
                f_idx = self._mapping_csv_text(row, "fixation_index")
                f_id = self._mapping_csv_text(row, "event_id")
                if f_idx:
                    views_by_fixation[f_idx] = row
                if f_id:
                    views_by_fixation[f_id] = row

            matching_rows: list[dict[str, object]] = []
            for entry in matching_by_aoi.values():
                m_run_dir = Path(str(entry["run_dir"]))
                m_payload = entry.get("payload")
                m_payload = m_payload if isinstance(m_payload, dict) else {}
                m_pipeline = str(m_payload.get("pipeline") or "")
                if m_pipeline in {"composite_aoi_mapping", "aoi_composite_v1"}:
                    labels_csv = m_run_dir / "fixation_aoi_labels.csv"
                    m_rows = self._read_mapping_csv(labels_csv) if labels_csv.is_file() else []
                elif m_pipeline == "weighted_evidence_fusion_v3":
                    m_rows = self._read_v3_indexed_csv(
                        m_run_dir,
                        "fixation_aoi_matches.csv",
                        expected_run_id=str(entry.get("run_id") or mapping_run_id),
                    )
                else:
                    m_rows = self._read_mapping_csv(m_run_dir / "fixation_aoi_matches.csv")
                if not m_rows and m_pipeline not in {"weighted_evidence_fusion_v3", "composite_aoi_mapping", "aoi_composite_v1"}:
                    m_raw = m_payload.get("matches_csv_path")
                    if m_raw:
                        m_rows = self._read_mapping_csv(Path(str(m_raw)))
                matching_rows.extend(m_rows)

            matching_by_fixation: dict[str, list[dict[str, object]]] = {}
            for row in matching_rows:
                f_idx = self._mapping_csv_text(row, "fixation_index")
                if f_idx:
                    matching_by_fixation.setdefault(f_idx, []).append(row)

            base_payload = base_entry.get("payload")
            base_payload = base_payload if isinstance(base_payload, dict) else {}
            event_run_id = str(base_payload.get("event_run_id") or "").strip()
            if not is_v3_run and not event_run_id:
                event_run_id = str(base_entry.get("run_id") or mapping_run_id)
            result: list[ReviewFixationView] = []
            for row in base_rows:
                fix_idx_text = self._mapping_csv_text(row, "fixation_index") or "0"
                fix_id = (
                    self._mapping_csv_text(row, "fixation_id")
                    or self._mapping_csv_text(row, "event_id")
                    or f"fixation_{int(fix_idx_text) + 1:04d}"
                )
                start_frame = self._mapping_csv_int(row, "frame_start")
                end_frame = self._mapping_csv_int(row, "frame_end")
                v_row = views_by_fixation.get(fix_idx_text) or views_by_fixation.get(str(int(fix_idx_text) + 1)) or views_by_fixation.get(fix_id)
                if v_row:
                    v_start = self._mapping_csv_int(v_row, "action_frame_start")
                    v_end = self._mapping_csv_int(v_row, "action_frame_end")
                    if v_start is not None:
                        start_frame = v_start
                    if v_end is not None:
                        end_frame = v_end

                start_frame = start_frame if start_frame is not None else 0
                end_frame = max(start_frame, end_frame if end_frame is not None else start_frame)
                selection_kind = self._mapping_csv_text(row, "selection_kind")
                onset_us = self._mapping_csv_int(row, "onset_us")
                offset_us = self._mapping_csv_int(row, "offset_us")
                mean_x = self._mapping_csv_float(row, "mean_x")
                mean_y = self._mapping_csv_float(row, "mean_y")
                if selection_kind != "fixation_result":
                    onset_us = onset_us or 0
                    offset_us = offset_us or 0
                    mean_x = mean_x or 0.0
                    mean_y = mean_y or 0.0
                selected_candidate_id = self._mapping_csv_text(row, "selected_candidate_id")
                if not selected_candidate_id and selection_kind != "fixation_result":
                    selected_candidate_id = "track_000"
                semantic_label = (
                    self._mapping_csv_text(row, "semantic_target_label")
                    or self._mapping_csv_text(row, "attribution_label")
                    or self._mapping_csv_text(row, "aoi_name")
                    or None
                )
                aoi_id = self._mapping_csv_text(row, "aoi_id") or None
                aoi_match_status = self._mapping_csv_text(row, "aoi_match_status") or "AUTO"
                # V3 writes both a confidence category (HIGH/MEDIUM/LOW) and a
                # numeric match score.  Keep the category for Review's
                # confidence lane and the score for the numeric field; a row
                # without a category stays "no confidence data".
                related_matching = matching_by_fixation.get(fix_idx_text, [])
                confidence_class = self._v3_confidence_class(row, related_matching)
                confidence_text = self._mapping_csv_text(row, "confidence")
                if confidence_class:
                    confidence_text = self._mapping_csv_text(row, "match_score")
                if not confidence_text and related_matching:
                    confidence_text = self._mapping_csv_text(related_matching[0], "match_score")
                try:
                    automatic_confidence = float(confidence_text) if confidence_text else None
                except (TypeError, ValueError):
                    automatic_confidence = None
                automatic_reason = (
                    (self._mapping_csv_text(related_matching[0], "reason") if related_matching else "")
                    or self._mapping_csv_text(row, "reason")
                    or self._mapping_csv_text(row, "match_reason")
                    or None
                )

                # Check if matching rows provide specific AOI matches
                assignments: list[MappingAssignmentView] = []
                if related_matching:
                    for m_row in related_matching:
                        m_aoi_id = self._mapping_csv_text(m_row, "aoi_id") or aoi_id
                        m_status = self._mapping_csv_text(m_row, "aoi_match_status") or "AUTO"
                        m_cand_ids = tuple(
                            x.strip()
                            for x in (self._mapping_csv_text(m_row, "candidate_aoi_ids") or "").split(";")
                            if x.strip()
                        )
                        assignments.append(
                            MappingAssignmentView(
                                object_id=selected_candidate_id,
                                frame_index=start_frame,
                                aoi_id=m_aoi_id,
                                assignment_status=m_status,
                                fixation_id=fix_id,
                                event_run_id=event_run_id or None,
                                candidate_aoi_ids=m_cand_ids,
                                semantic_label=semantic_label,
                                source="AUTO",
                            )
                        )
                else:
                    assignments.append(
                        MappingAssignmentView(
                            object_id=selected_candidate_id,
                            frame_index=start_frame,
                            aoi_id=aoi_id,
                            assignment_status=aoi_match_status,
                            fixation_id=fix_id,
                            event_run_id=event_run_id or None,
                            candidate_aoi_ids=(),
                            semantic_label=semantic_label,
                            source="AUTO",
                        )
                    )

                result.append(
                    ReviewFixationView(
                        fixation_id=fix_id,
                        event_run_id=event_run_id,
                        start_frame=start_frame,
                        end_frame=end_frame,
                        onset_us=onset_us,
                        offset_us=offset_us,
                        x_px=mean_x,
                        y_px=mean_y,
                        object_ids=(selected_candidate_id,) if selected_candidate_id else (),
                        assignments=tuple(assignments),
                        automatic_aoi_id=aoi_id,
                        automatic_status=aoi_match_status,
                        automatic_confidence=automatic_confidence,
                        automatic_confidence_class=confidence_class,
                        automatic_reason=automatic_reason,
                        effective_decision="AUTO",
                        effective_aoi_id=aoi_id,
                        decision_source="AUTO_COMPOSITE" if is_composite_run else ("AUTO_V3" if is_v3_run else "AUTO"),
                    )
                )
            return result
        except Exception:
            return None

    def accept_review_reference(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        target_aoi_id: str,
        candidate: object,
        version_id: str | None = None,
        scope_recording_ids: tuple[str, ...] = (),
    ) -> ReviewReferenceView:
        """Persist one accepted SAM2 candidate outside the AOI Library."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            versions = self._engine.mapping_version_service.list_versions(
                project_id, recording_id, mapping_run_id
            )
            branches = self._engine.mapping_version_service.list_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            if bool(getattr(candidate, "is_fallback", False)):
                raise ReviewRevisionValidationError(
                    "fallback masks cannot be accepted as a Review reference"
                )
            candidate_frame = int(getattr(candidate, "frame_idx", -1))
            if candidate_frame != int(frame_index):
                raise ReviewRevisionValidationError(
                    "accepted reference frame does not match the paused frame"
                )
            mask_rle = str(getattr(candidate, "mask_rle", "") or "").strip()
            if not mask_rle:
                raise ReviewRevisionValidationError("accepted Review reference requires a non-empty mask")
            reference = self._review_revisions.save_reference(
                source,
                target_aoi_id=str(target_aoi_id).strip(),
                source_frame_index=candidate_frame,
                mask_rle=mask_rle,
                frame_width=int(getattr(candidate, "mask_width", None) or source.video_width),
                frame_height=int(getattr(candidate, "mask_height", None) or source.video_height),
                source_method=str(getattr(candidate, "backend", None) or "SAM2"),
                model_name=str(getattr(candidate, "model_name", None) or "SAM2"),
                model_version=str(getattr(candidate, "model_version", None) or ""),
                checkpoint=str(getattr(candidate, "checkpoint", None) or ""),
                prompt_points=tuple(getattr(candidate, "points", ()) or ()),
                point_labels=tuple(getattr(candidate, "point_labels", ()) or ()),
                scope_recording_ids=tuple(scope_recording_ids),
            )
            return self._review_reference_view(reference)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_REFERENCE_ACCEPT_FAILED",
                title="无法保存 Review reference",
                message=str(error),
                retryable=False,
            ) from error

    def create_unassign_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        aoi_id: str | None = None,
        object_id: str | None = None,
        version_id: str | None = None,
        selection_ranges: tuple[tuple[int, int], ...] = (),
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewDraftView:
        """Create a fixation-scoped UNASSIGN tombstone for Page7."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            versions = self._engine.mapping_version_service.list_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError("the selected mapping run has no version graph")
            branches = self._engine.mapping_version_service.list_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            effective = self._review_revisions.get_effective_snapshot(
                source, version_id=selected.version_id
            )
            frame = int(frame_index)
            assignments = [
                item
                for item in effective.assignments
                if item.frame_index == frame
                and item.aoi_id is not None
                and (not aoi_id or item.aoi_id == aoi_id)
                and (not object_id or item.object_id == object_id)
            ]
            object_ids = tuple(dict.fromkeys(item.object_id for item in assignments))
            if not object_ids:
                raise ReviewRevisionValidationError(
                    "the paused frame has no active AOI assignment for the selected card"
                )
            if len(object_ids) > 1:
                raise ReviewRevisionValidationError(
                    "the paused frame has multiple mapped objects; select one object before unassigning"
                )
            selected_object_id = object_ids[0]
            selected_assignment = assignments[0]
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            matching_fixations = [
                item
                for item in fixations
                if selected_object_id in item.object_ids
                and item.start_frame <= frame <= item.end_frame
            ]
            if len(matching_fixations) != 1:
                raise ReviewRevisionValidationError(
                    "the paused frame does not resolve to exactly one fixation"
                )
            fixation = matching_fixations[0]
            ranges = tuple(selection_ranges) or (
                (fixation.start_frame, fixation.end_frame),
            )
            fixation_ids = tuple(
                dict.fromkeys(
                    item.fixation_id
                    for item in fixations
                    if any(
                        not (item.end_frame < start or item.start_frame > end)
                        for start, end in ranges
                    )
                )
            ) or (fixation.fixation_id,)
            selection = FrameRangeSelection(
                ranges=ranges,
                fixation_ids=fixation_ids,
                event_run_id=source.event_run_id,
                source_fingerprint=source.snapshot_hash,
                total_frames=source.total_frames,
            )
            # A historical version is a valid immutable review base even when
            # its original branch has advanced.  Ensure a writable fork whose
            # head is exactly the selected version so the commit CAS remains
            # strict and the historical branch is never overwritten.
            branch = self._engine.mapping_version_service.ensure_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            key = str(idempotency_key or "").strip() or (
                f"review-unassign:{selected.version_id}:{selected_object_id}:"
                f"{selection.ranges}:{aoi_id or selected_assignment.aoi_id}"
            )
            draft = self._review_revisions.create_unassign_draft(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                object_id=selected_object_id,
                selection=selection,
                source_aoi_id=aoi_id or selected_assignment.aoi_id,
                reason=reason,
                operator=operator,
                idempotency_key=key,
            )
            return self._review_draft_view(draft)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_UNASSIGN_INVALID",
                title="无法暂存解除 AOI 关联",
                message=str(error),
                retryable=False,
            ) from error

    def create_rebuild_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        target_aoi_id: str,
        reference_id: str,
        aoi_id: str | None = None,
        object_id: str | None = None,
        version_id: str | None = None,
        selection_ranges: tuple[tuple[int, int], ...] = (),
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewDraftView:
        """Persist a REBUILD draft tied to an accepted Review reference."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            versions = self._engine.mapping_version_service.list_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError("the selected mapping run has no version graph")
            branches = self._engine.mapping_version_service.list_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            reference = self._review_revisions.load_reference(
                project_id, recording_id, reference_id
            )
            if reference.target_aoi_id != str(target_aoi_id).strip():
                raise ReviewRevisionValidationError(
                    "accepted reference target AOI does not match the rebuild target"
                )
            effective = self._review_revisions.get_effective_snapshot(
                source, version_id=selected.version_id
            )
            frame = int(frame_index)
            # A REBUILD changes a fixation's AOI assignment. It must be
            # anchored to the frozen tracking object, not to a pre-existing
            # assignment for the *target* AOI: requiring the latter made the
            # correction path unusable precisely when the original mapping
            # was wrong or had already been unassigned. Effective snapshots
            # retain tombstone rows for this purpose, so an explicit frozen
            # object remains a valid anchor even with ``aoi_id=None``.
            assignments = [
                item
                for item in effective.assignments
                if item.frame_index == frame
                and (not object_id or item.object_id == object_id)
            ]
            object_ids = tuple(dict.fromkeys(item.object_id for item in assignments))
            if len(object_ids) != 1:
                raise ReviewRevisionValidationError(
                    "the paused frame must resolve to exactly one tracked object before rebuilding; "
                    "freeze the fixation again and select its object"
                )
            selected_object_id = object_ids[0]
            selected_assignment = assignments[0]
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            matching_fixations = [
                item
                for item in fixations
                if selected_object_id in item.object_ids
                and item.start_frame <= frame <= item.end_frame
            ]
            if len(matching_fixations) != 1:
                raise ReviewRevisionValidationError(
                    "the paused frame does not resolve to exactly one fixation"
                )
            fixation = matching_fixations[0]
            ranges = tuple(selection_ranges) or (
                (fixation.start_frame, fixation.end_frame),
            )
            fixation_ids = tuple(
                dict.fromkeys(
                    item.fixation_id
                    for item in fixations
                    if any(
                        not (item.end_frame < start or item.start_frame > end)
                        for start, end in ranges
                    )
                )
            ) or (fixation.fixation_id,)
            selection = FrameRangeSelection(
                ranges=ranges,
                fixation_ids=fixation_ids,
                event_run_id=source.event_run_id,
                source_fingerprint=source.snapshot_hash,
                total_frames=source.total_frames,
            )
            # The selected version can be historical.  Fork it at the
            # immutable parent instead of requiring the selected version's
            # original branch to still be its active head.
            branch = self._engine.mapping_version_service.ensure_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            key = str(idempotency_key or "").strip() or (
                f"review-rebuild:{selected.version_id}:{selected_object_id}:"
                f"{reference.reference_id}:{selection.ranges}:{target_aoi_id}"
            )
            draft = self._review_revisions.create_rebuild_draft(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                object_id=selected_object_id,
                target_aoi_id=str(target_aoi_id).strip(),
                selection=selection,
                reference=reference,
                source_aoi_id=selected_assignment.aoi_id,
                reason=reason,
                operator=operator,
                idempotency_key=key,
            )
            return self._review_draft_view(draft)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_REBUILD_INVALID",
                title="无法暂存 AOI 重建",
                message=str(error),
                retryable=False,
            ) from error

    def create_fixation_decision_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        fixation_id: str,
        operation: str,
        target_aoi_id: str | None = None,
        version_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewDraftView:
        """Create a fixation keyed Page7 decision draft.

        This boundary deliberately does not accept object IDs or frame ranges;
        the selected immutable fixation supplies both after lineage validation.
        """
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            try:
                edit_type = ReviewEditType(str(operation).strip().upper())
            except ValueError as error:
                raise ReviewRevisionValidationError(
                    f"unsupported fixation decision operation: {operation}"
                ) from error
            versions = self._engine.mapping_version_service.list_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError(
                    "the selected mapping run has no version graph"
                )
            branches = self._engine.mapping_version_service.list_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(
                project_id, recording_id, selected
            )
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            branch = self._engine.mapping_version_service.ensure_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            normalized_fixation_id = str(fixation_id or "").strip()
            if not normalized_fixation_id:
                raise ReviewRevisionValidationError("fixation_id is required")
            key = str(idempotency_key or "").strip() or (
                f"review-fixation:{edit_type.value}:{selected.version_id}:"
                f"{normalized_fixation_id}:{str(target_aoi_id or '').strip()}"
            )
            draft = self._review_revisions.create_fixation_decision_draft(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                fixation_id=normalized_fixation_id,
                operation=edit_type,
                target_aoi_id=(
                    str(target_aoi_id).strip()
                    if target_aoi_id is not None
                    else None
                ),
                reason=reason,
                operator=operator,
                idempotency_key=key,
            )
            return self._review_draft_view(draft)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATION_DECISION_INVALID",
                title="无法暂存 fixation 修订",
                message=str(error),
                retryable=False,
            ) from error

    def list_review_drafts(
        self,
        project_id: str,
        recording_id: str,
        statuses: tuple[str, ...] = (),
    ) -> list[ReviewDraftView]:
        if self._review_revisions is None:
            return []
        try:
            parsed = {ReviewDraftStatus(value) for value in statuses if str(value).strip()}
            drafts = self._review_revisions.list_drafts(
                project_id,
                recording_id,
                statuses=parsed or None,
            )
            return [self._review_draft_view(item) for item in drafts]
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_DRAFTS_LOAD_FAILED",
                title="Review 待处理项读取失败",
                message=str(error),
                retryable=True,
            ) from error

    def withdraw_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewDraftView:
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            return self._review_draft_view(
                self._review_revisions.withdraw_draft(project_id, recording_id, draft_id)
            )
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_DRAFT_WITHDRAW_FAILED",
                title="Review 待处理项撤回失败",
                message=str(error),
                retryable=False,
            ) from error

    def retry_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewDraftView:
        """Return a failed/cancelled Review intent to the pending queue."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            return self._review_draft_view(
                self._review_revisions.retry_draft(project_id, recording_id, draft_id)
            )
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_DRAFT_RETRY_FAILED",
                title="Review 待处理项重试失败",
                message=str(error),
                retryable=False,
            ) from error

    def create_review_batch(
        self,
        project_id: str,
        draft_ids: tuple[str, ...],
        publish_for_statistics: bool = True,
        idempotency_key: str | None = None,
    ) -> ReviewBatchView:
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            batch = self._review_revisions.create_batch(
                project_id,
                draft_ids,
                publish_for_statistics=publish_for_statistics,
                idempotency_key=idempotency_key,
            )
            return self._review_batch_view(batch)
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_BATCH_INVALID",
                title="Review 批次无效",
                message=str(error),
                retryable=False,
            ) from error

    def _run_review_rebuild_executor(
        self,
        source,
        parent,
        drafts,
        *,
        progress=None,
        cancellation=None,
    ) -> ReviewRebuildResult:
        """Run Review rebuild drafts through the existing Cutie backend.

        This method is an artifact projector, not a second tracking pipeline:
        frame propagation is delegated to ``CutiePropagationBackend`` and the
        returned masks/states are merged into one complete child snapshot.
        Non-contiguous selections are executed one closed interval at a time.
        The accepted SAM2 reference is the anchor for the interval that
        contains it; every other interval must provide a real local anchor
        from the parent object's mask.  This prevents Cutie from silently
        propagating through an unselected fixation gap.
        """
        if self._review_revisions is None:
            raise ReviewRevisionValidationError("Review revision service is unavailable")
        rebuild_drafts = tuple(
            draft for draft in drafts if draft.operation is ReviewEditType.REBUILD
        )
        if not rebuild_drafts:
            raise ReviewRevisionValidationError("Review rebuild executor received no REBUILD draft")

        backend = CutiePropagationBackend(
            self._engine.aoi_tracking_service,
            self._engine.aoi_frame_index_service,
        )
        # ReviewRevisionService validates these fields at its commit boundary;
        # carry the frozen source snapshot onto every newly propagated row so
        # an external child cannot be mistaken for scene-space output.
        source_provenance = {
            "analysis_source_id": str(
                getattr(source, "analysis_source_id", "original_scene")
                or "original_scene"
            ),
            "analysis_source_kind": str(
                getattr(source, "analysis_source_kind", "original_scene")
                or "original_scene"
            ),
            "source_video_sha256": getattr(source, "video_sha256", None),
            "transfer_run_id": getattr(source, "transfer_run_id", None) or None,
            "alignment_id": getattr(source, "alignment_id", None) or None,
            "event_projection_id": getattr(source, "event_projection_id", None) or None,
        }
        rebuild_video_path = None
        if str(getattr(source, "analysis_source_id", "original_scene")) != "original_scene":
            source_service = getattr(self._engine, "analysis_source_service", None)
            if source_service is None:
                raise ReviewRevisionValidationError(
                    "external Review rebuild requires the AnalysisSource resolver"
                )
            try:
                resolved_source = source_service.resolve_source(
                    ResolveAnalysisSourceRequest(
                        project_id=source.project_id,
                        recording_id=source.recording_id,
                        source_id=source.analysis_source_id,
                    )
                )
            except Exception as error:
                raise ReviewRevisionValidationError(
                    "the selected external Review source is unavailable"
                ) from error
            rebuild_video_path = str(getattr(resolved_source, "video_path", "") or "")
            if (
                not bool(getattr(resolved_source, "available", False))
                or str(getattr(resolved_source, "kind", "")) != "synced_external"
                or not rebuild_video_path
                or not Path(rebuild_video_path).is_file()
            ):
                raise ReviewRevisionValidationError(
                    "the selected external Review source video is unavailable"
                )
        masks = list(
            self._review_revisions.materialize_effective_masks(
                source,
                version_id=parent.version_id,
            )
        )
        track_states = list(parent.track_states)

        total_frames = sum(draft.selection.frame_count for draft in rebuild_drafts)
        completed_frames = 0
        for draft in rebuild_drafts:
            reference = draft.reference
            target_aoi_id = str(draft.target_aoi_id or "").strip()
            if reference is None or not target_aoi_id:
                raise ReviewRevisionValidationError(
                    f"REBUILD draft '{draft.draft_id}' has no accepted reference"
                )
            if reference.target_aoi_id != target_aoi_id:
                raise ReviewRevisionValidationError(
                    f"REBUILD draft '{draft.draft_id}' reference target does not match"
                )
            if not draft.selection.ranges:
                raise ReviewRevisionValidationError(
                    f"REBUILD draft '{draft.draft_id}' has no selected frames"
                )

            reference_mask = self._decode_review_reference_mask(reference)
            object_masks = [
                item
                for item in masks
                if item.aoi_id != "__fixation__"
                and (
                    item.object_id == draft.object_id
                    or (
                        item.object_id is None
                        and draft.source_aoi_id is not None
                        and item.aoi_id == draft.source_aoi_id
                    )
                )
                and item.is_active
            ]
            for range_start, range_end in draft.selection.ranges:
                self._check_review_cancellation(cancellation)
                selected_frames = set(range(range_start, range_end + 1))
                if range_start <= reference.source_frame_index <= range_end:
                    anchor_frame = reference.source_frame_index
                    seed_mask = reference_mask
                else:
                    # A different fixation must be seeded by a mask that was
                    # actually observed inside that interval.  Reusing the
                    # reference pixels at another location would be a silent
                    # coordinate-space error, so fail with an actionable
                    # validation message when no local anchor exists.
                    local_candidates = [
                        item
                        for item in object_masks
                        if range_start <= item.frame_idx <= range_end
                    ]
                    if not local_candidates:
                        raise ReviewRevisionValidationError(
                            "REBUILD selection range "
                            f"[{range_start}, {range_end}] has no local anchor mask; "
                            "select a reference in this fixation or provide local anchor data"
                        )
                    local_anchor = min(
                        local_candidates,
                        key=lambda item: (
                            abs(item.frame_idx - (range_start + range_end) / 2),
                            item.frame_idx,
                        ),
                    )
                    try:
                        seed_mask = decode_mask(local_anchor.rle_counts)
                    except (TypeError, ValueError, OverflowError) as error:
                        raise ReviewRevisionValidationError(
                            f"local anchor mask at frame {local_anchor.frame_idx} is invalid"
                        ) from error
                    anchor_frame = int(local_anchor.frame_idx)

                if seed_mask.shape != (reference.frame_height, reference.frame_width):
                    raise ReviewRevisionValidationError(
                        f"REBUILD anchor frame {anchor_frame} has unexpected mask dimensions"
                    )
                request = CorrectionRequest(
                    correction_id=f"{draft.draft_id}:{range_start}-{range_end}",
                    mapping_run_id=source.mapping_run_id,
                    branch_id=draft.branch_id,
                    base_version_id=parent.version_id,
                    aoi_id=target_aoi_id,
                    start_frame=range_start,
                    anchor_frame=anchor_frame,
                    end_frame=range_end,
                    method="REVIEW_SAM2",
                    seed_mask_reference=reference.reference_id,
                )

                def on_frame_progress(current: int, start: int, end: int) -> None:
                    if progress is None:
                        return
                    span = max(1, end - start + 1)
                    local = max(0, min(span, current - start + 1))
                    fraction = (completed_frames + local) / max(1, total_frames)
                    progress(fraction, current, start, end, draft)

                results = backend.propagate_for_recording(
                    source.project_id,
                    source.recording_id,
                    request,
                    seed_mask,
                    progress=on_frame_progress,
                    cancellation=cancellation,
                    video_path=(
                        rebuild_video_path
                        if rebuild_video_path is not None
                        else None
                    ),
                )

                masks = [
                    item
                    for item in masks
                    if not (
                        item.frame_idx in selected_frames
                        and item.aoi_id != "__fixation__"
                        and (
                            item.object_id == draft.object_id
                            or (
                                item.object_id is None
                                and draft.source_aoi_id is not None
                                and item.aoi_id == draft.source_aoi_id
                            )
                        )
                    )
                ]
                if draft.source_aoi_id:
                    track_states = [
                        item
                        for item in track_states
                        if not (
                            item.frame_idx in selected_frames
                            and item.aoi_id == draft.source_aoi_id
                        )
                    ]

                emitted_frames: set[int] = set()
                for result in results:
                    if not isinstance(result, TrackedFrameResult):
                        raise TypeError(
                            "Cutie propagation backend must yield TrackedFrameResult values"
                        )
                    frame_idx = int(result.frame_idx)
                    if frame_idx not in selected_frames:
                        continue
                    emitted_frames.add(frame_idx)
                    mask = result.aoi_masks.get(target_aoi_id)
                    score = result.model_scores.get(target_aoi_id)
                    visible = mask is not None and bool(np.any(mask > 0))
                    track_states.append(
                        AoiTrackState(
                            recording_id=source.recording_id,
                            frame_idx=frame_idx,
                            aoi_id=target_aoi_id,
                            run_id=f"review_rebuild:{draft.draft_id}",
                            frame_time_us=result.frame_time_us,
                            frame_pts=result.frame_pts,
                            state=TrackState.VISIBLE if visible else TrackState.NOT_VISIBLE,
                            active_revision=0 if visible else None,
                            model_score_raw=score,
                            quality_score=score,
                            review_priority=0.0 if score is not None and score >= 0.8 else 0.8,
                            **source_provenance,
                        )
                    )
                    if not visible or mask is None:
                        continue
                    binary_mask = (np.asarray(mask) > 0).astype(np.uint8)
                    if binary_mask.shape != (reference.frame_height, reference.frame_width):
                        raise ReviewRevisionValidationError(
                            f"REBUILD result frame {frame_idx} has unexpected mask dimensions"
                        )
                    bbox = mask_to_bbox(binary_mask)
                    centroid = mask_to_centroid(binary_mask)
                    masks.append(
                        AoiMaskRevision(
                            recording_id=source.recording_id,
                            frame_idx=frame_idx,
                            aoi_id=target_aoi_id,
                            object_id=draft.object_id,
                            frame_time_us=result.frame_time_us,
                            frame_pts=result.frame_pts,
                            revision=0,
                            is_active=True,
                            source=(
                                MaskSource.SAM_REFINED
                                if frame_idx == reference.source_frame_index
                                else MaskSource.RETRACKED
                            ),
                            mask_height=int(binary_mask.shape[0]),
                            mask_width=int(binary_mask.shape[1]),
                            rle_counts=encode_mask(binary_mask),
                            bbox_x=bbox[0],
                            bbox_y=bbox[1],
                            bbox_w=bbox[2],
                            bbox_h=bbox[3],
                            centroid_x=centroid[0],
                            centroid_y=centroid[1],
                            area=mask_area(binary_mask),
                            model_score_raw=score,
                            run_id=f"review_rebuild:{draft.draft_id}",
                            **source_provenance,
                        )
                    )
                missing = selected_frames - emitted_frames
                if missing:
                    raise ReviewRevisionValidationError(
                        f"REBUILD propagation returned no result for selected frames: "
                        f"{sorted(missing)[:5]}"
                    )
                completed_frames += len(selected_frames)

        return ReviewRebuildResult(
            masks=tuple(
                sorted(masks, key=lambda item: (item.frame_idx, item.aoi_id, item.object_id or ""))
            ),
            track_states=tuple(
                sorted(track_states, key=lambda item: (item.frame_idx, item.aoi_id))
            ),
        )

    @staticmethod
    def _decode_review_reference_mask(reference):
        from headgaze_v01.application.aoi.rle import decode_mask

        try:
            mask = decode_mask(reference.mask_rle)
        except (TypeError, ValueError, OverflowError) as error:
            raise ReviewRevisionValidationError(
                f"accepted Review reference '{reference.reference_id}' is invalid"
            ) from error
        if mask.shape != (reference.frame_height, reference.frame_width) or not np.any(mask):
            raise ReviewRevisionValidationError(
                f"accepted Review reference '{reference.reference_id}' has invalid dimensions"
            )
        return mask

    @staticmethod
    def _check_review_cancellation(cancellation) -> None:
        """Raise before starting another local propagation interval."""
        token = getattr(cancellation, "token", cancellation)
        if token is None:
            return
        checker = getattr(token, "is_cancel_requested", None)
        if callable(checker) and checker():
            raise RuntimeError("Review batch cancelled")
        legacy_checker = getattr(token, "is_cancelled", None)
        if callable(legacy_checker) and legacy_checker():
            raise RuntimeError("Review batch cancelled")

    def execute_review_batch(
        self,
        project_id: str,
        recording_id: str,
        batch_id: str,
        created_by: str | None = None,
        progress=None,
        cancellation=None,
    ) -> ReviewBatchResultView:
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            batch = self._review_revisions.get_batch(project_id, recording_id, batch_id)
            parent_version_id = batch.recording_parent_versions.get(recording_id)
            if not parent_version_id:
                raise ReviewRevisionValidationError(
                    "review batch does not contain the selected recording"
                )
            parent = self._engine.mapping_version_service.get_version(
                project_id, recording_id, parent_version_id
            )
            source = self._revision_source_for_version(project_id, recording_id, parent)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the batch parent has no fixation/matching source"
                )
            def rebuild_executor(received_source, received_parent, received_drafts):
                return self._run_review_rebuild_executor(
                    received_source,
                    received_parent,
                    received_drafts,
                    progress=(
                        self._review_batch_progress_callback(
                            batch,
                            recording_id,
                            progress,
                        )
                        if progress is not None
                        else None
                    ),
                    cancellation=cancellation,
                )

            result = self._review_revisions.execute_batch(
                project_id,
                batch_id,
                source=source,
                created_by=created_by,
                rebuild_executor=rebuild_executor,
                progress=(
                    self._review_batch_progress_callback(
                        batch,
                        recording_id,
                        progress,
                    )
                    if progress is not None
                    else None
                ),
                cancellation=cancellation,
            )
            return ReviewBatchResultView(
                batch=self._review_batch_view(result.batch),
                versions=tuple(self._version_view(item) for item in result.versions),
            )
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, OSError, RuntimeError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_BATCH_EXECUTION_FAILED",
                title="Review 批次执行失败",
                message=str(error),
                retryable=True,
            ) from error

    @staticmethod
    def _review_batch_progress_callback(batch, recording_id: str, callback):
        def report(fraction: float, current: int, start: int, end: int, draft) -> None:
            callback(
                ReviewBatchProgressView(
                    batch_id=batch.batch_id,
                    recording_id=recording_id,
                    draft_id=draft.draft_id,
                    current_frame=int(current),
                    range_start=int(start),
                    range_end=int(end),
                    overall_fraction=max(0.0, min(1.0, float(fraction))),
                    status="running",
                    message=f"{draft.operation.value} · frame {current}/{end}",
                )
            )
        return report

    @staticmethod
    def _mapping_csv_text(row: dict[str, object], name: str) -> str:
        value = row.get(name)
        text = str(value or "").strip()
        return "" if text.casefold() in {"nan", "none", "null"} else text

    @classmethod
    def _v3_confidence_class(
        cls,
        row: dict[str, object],
        related_matching: list[dict[str, object]],
    ) -> str | None:
        """Return the V3 confidence category recorded next to the match score.

        V3 writes ``confidence`` as HIGH/MEDIUM/LOW and ``match_score`` as a
        number.  Legacy rows may carry a numeric ``confidence`` instead; those
        stay "no confidence data" rather than being converted into a category.
        """
        for candidate in (row, *(related_matching or ())):
            text = cls._mapping_csv_text(candidate, "confidence").upper()
            if text in {"HIGH", "MEDIUM", "LOW"}:
                return text
        return None

    @classmethod
    def _mapping_csv_int(
        cls,
        row: dict[str, object],
        name: str,
        default: int | None = None,
    ) -> int | None:
        text = cls._mapping_csv_text(row, name)
        if not text:
            return default
        try:
            return int(float(text))
        except (TypeError, ValueError, OverflowError):
            return default

    @classmethod
    def _mapping_csv_float(
        cls,
        row: dict[str, object],
        name: str,
        default: float | None = None,
    ) -> float | None:
        text = cls._mapping_csv_text(row, name)
        if not text:
            return default
        try:
            return float(text)
        except (TypeError, ValueError, OverflowError):
            return default

    @classmethod
    def _read_mapping_csv(cls, path: Path) -> list[dict[str, object]]:
        """Return fresh row dicts, parsing each file version at most once.

        Callers mutate rows in place (the Composite alias backfill does), so
        the cache keeps its own rows and every call receives copies.
        """
        rows = cached_read(
            path,
            _MAPPING_CSV_KIND,
            lambda: cls._parse_mapping_csv(path),
            size_factor=3,
        )
        return copy_rows(rows)

    @staticmethod
    def _parse_mapping_csv(path: Path) -> list[dict[str, object]]:
        if not path.is_file():
            return []
        with path.open("r", encoding="utf-8", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]

    @classmethod
    def _read_v3_indexed_attributions(
        cls,
        run_dir: Path,
        *,
        expected_run_id: str | None = None,
    ) -> list[dict[str, object]] | None:
        """Read a V3 Review CSV only when its run artifact index validates it."""
        try:
            return cls._read_v3_indexed_csv(
                run_dir,
                "fixation_attributions.csv",
                expected_run_id=expected_run_id,
            )
        except (V3ReviewArtifactError, OSError, ValueError, TypeError, KeyError):
            return None

    @staticmethod
    def _read_v3_indexed_csv(
        run_dir: Path,
        artifact_name: str,
        *,
        expected_run_id: str | None = None,
    ) -> list[dict[str, object]]:
        """Read a V3 CSV through the shared index, containment and digest gate.

        The index is parsed once per index file version (keyed on its
        mtime/size and run id).  The digest-verified CSV rows are cached on the
        CSV's own mtime/size plus the index's content digest, so a rewritten
        index or CSV is re-verified.  Structural checks run on every call
        because they are cheap and depend on the caller's run id.
        """
        run_root = Path(run_dir).resolve()
        index, index_sha256 = cached_read(
            run_root / "artifact_index.json",
            f"{_V3_INDEX_KIND}|{expected_run_id or ''}",
            lambda: read_v3_artifact_index(run_root, expected_run_id=expected_run_id),
        )
        csv_path, expected_sha256 = locate_v3_indexed_artifact(
            run_root,
            artifact_name,
            index_payload=index,
            expected_run_id=expected_run_id,
        )
        rows = cached_read(
            csv_path,
            f"{_V3_VERIFIED_CSV_KIND}|{artifact_name}|{expected_sha256}|{index_sha256}",
            lambda: read_v3_verified_csv(csv_path, expected_sha256),
            size_factor=3,
        )
        return copy_rows(rows)

    @classmethod
    def _mapping_artifact_entries(
        cls,
        aoi_dir: Path,
        mapping_run_ids: tuple[str, ...],
    ) -> list[dict[str, object]]:
        """Resolve completed mapping artifacts without exposing V01 paths to the UI."""
        requested = {
            str(value).strip()
            for value in mapping_run_ids
            if str(value).strip()
        }
        roots = [
            ("aoi_matching", 3, aoi_dir / "aoi_matching"),
            ("fixation_attribution", 2, aoi_dir / "fixation_attribution"),
            ("fixation_attribution", 2, aoi_dir / "fixation_attribution_runs"),
            ("tracking", 1, aoi_dir / "tracking_runs"),
            ("legacy", 0, aoi_dir / "runs"),
        ]
        # TrackingResultWriter isolates non-original outputs below a source
        # fingerprint namespace.  Review must discover those manifests from
        # the namespace itself; looking only at the historical flat roots
        # would make an external mapping appear to have no artifact and
        # invite a caller to reuse the original-scene run.
        sources_root = aoi_dir / "sources"
        weighted_mapping_roots = [aoi_dir]
        if sources_root.is_dir():
            try:
                source_dirs = tuple(path for path in sources_root.iterdir() if path.is_dir())
            except OSError:
                source_dirs = ()
            for source_dir in source_dirs:
                weighted_mapping_roots.append(source_dir)
                roots.extend(
                    (
                        ("aoi_matching", 3, source_dir / "aoi_matching"),
                        ("fixation_attribution", 2, source_dir / "fixation_attribution"),
                        ("fixation_attribution", 2, source_dir / "fixation_attribution_runs"),
                        ("tracking", 1, source_dir / "tracking_runs"),
                        ("legacy", 0, source_dir / "runs"),
                    )
                )
        discovered: list[dict[str, object]] = []
        manifest_candidates: list[tuple[str, int, Path]] = []
        for kind, priority, root in roots:
            if not root.is_dir():
                continue
            paths = root.glob("*.json") if kind == "legacy" else root.glob("*/run.json")
            manifest_candidates.extend((kind, priority, run_json) for run_json in paths)
        for mapping_root in weighted_mapping_roots:
            manifest_candidates.extend(
                ("weighted_evidence_fusion", 4, run_json)
                for run_json in cls._iter_weighted_mapping_run_manifests(mapping_root)
            )
        for kind, priority, run_json in manifest_candidates:
            try:
                payload = _read_run_manifest(run_json)
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(payload, dict):
                continue
            run_id = cls._completed_mapping_run_id(run_json, run_json.parent.name)
            if not run_id:
                continue
            base_run_id = str(payload.get("base_run_id") or "").strip()
            discovered.append(
                {
                    "kind": kind,
                    "priority": priority,
                    "run_id": run_id,
                    "base_run_id": base_run_id,
                    "run_dir": run_json.parent,
                    "payload": payload,
                    "created_at": str(payload.get("created_at_utc") or ""),
                }
            )
        if not requested:
            return discovered

        selected_ids = {
            id(entry)
            for entry in discovered
            if str(entry.get("run_id") or "") in requested
            or str(entry.get("base_run_id") or "") in requested
        }
        # A continuation run may be the only identity supplied by an older
        # caller. Include its completed base artifact so fixation coordinates
        # and semantic rows can still be joined without a second UI lookup.
        requested_base_ids = {
            str(entry.get("base_run_id") or "")
            for entry in discovered
            if str(entry.get("kind") or "") == "aoi_matching"
            and str(entry.get("run_id") or "") in requested
            and str(entry.get("base_run_id") or "")
        }
        selected_ids.update(
            id(entry)
            for entry in discovered
            if str(entry.get("run_id") or "") in requested_base_ids
        )
        return [entry for entry in discovered if id(entry) in selected_ids]

    @staticmethod
    def _mapping_entry_source_provenance(
        entry: dict[str, object] | None,
    ) -> dict[str, object]:
        """Project one persisted mapping run's immutable source pin.

        Mapping frame data crosses into Qt as a DTO, so it must carry the
        same source identity as the run manifest that produced its masks and
        annotations.  Missing fields intentionally retain the original-scene
        defaults; an external page then rejects the payload instead of
        guessing which source it belongs to.
        """
        payload = entry.get("payload") if isinstance(entry, dict) else None
        payload = payload if isinstance(payload, dict) else {}
        return {
            "analysis_source_id": str(
                payload.get("analysis_source_id") or "original_scene"
            ).strip()
            or "original_scene",
            "analysis_source_kind": str(
                payload.get("analysis_source_kind") or "original_scene"
            ).strip()
            or "original_scene",
            "source_video_sha256": (
                str(payload.get("source_video_sha256") or "").strip() or None
            ),
            "transfer_run_id": (
                str(payload.get("transfer_run_id") or "").strip() or None
            ),
            "alignment_id": (
                str(payload.get("alignment_id") or "").strip() or None
            ),
            "event_projection_id": (
                str(payload.get("event_projection_id") or "").strip() or None
            ),
            "source_manifest_sha256": (
                str(payload.get("source_manifest_sha256") or "").strip() or None
            ),
        }

    @staticmethod
    def _mapping_mask_from_png(
        path: Path,
        *,
        aoi_id: str,
        label: str | None,
        color_hex: str,
    ) -> MappingMaskView | None:
        if not path.is_file():
            return None
        try:
            from PIL import Image

            with Image.open(path) as image:
                mask = np.asarray(image.convert("L"), dtype=np.uint8)
        except (ImportError, OSError, ValueError):
            return None
        if mask.ndim != 2 or not bool(np.any(mask > 0)):
            return None
        height, width = (int(value) for value in mask.shape[:2])
        return MappingMaskView(
            aoi_id=str(aoi_id),
            mask_rle=encode_mask((mask > 0).astype(np.uint8)),
            mask_width=width,
            mask_height=height,
            label=label,
            color_hex=str(color_hex or "#3B82F6"),
        )

    @classmethod
    def _mapping_canonical_path(
        cls,
        entry: dict[str, object],
        key: str,
        filename: str,
    ) -> Path | None:
        """Resolve one canonical artifact while keeping it run-local."""

        run_dir = Path(str(entry.get("run_dir") or "")).resolve()
        if not run_dir.is_dir():
            return None
        payload = entry.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        canonical = payload.get("canonical_artifacts")
        canonical = canonical if isinstance(canonical, dict) else {}
        artifacts = payload.get("artifacts")
        artifacts = artifacts if isinstance(artifacts, dict) else {}
        raw = canonical.get(key) or artifacts.get(key)
        candidate = Path(str(raw)) if raw else run_dir / filename
        if not candidate.is_absolute():
            candidate = run_dir / candidate
        candidate = candidate.resolve()
        if not cls._path_is_under(candidate, run_dir):
            return None
        return candidate

    @staticmethod
    def _mapping_row_text(row: dict[str, object], name: str) -> str:
        value = row.get(name)
        if value is None:
            return ""
        return str(value).strip()

    @staticmethod
    def _mapping_row_float(row: dict[str, object], name: str) -> float | None:
        value = row.get(name)
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if np.isfinite(result) else None

    @staticmethod
    def _mapping_row_bool(row: dict[str, object], name: str, default: bool = False) -> bool:
        value = row.get(name)
        if isinstance(value, bool):
            return value
        if value is None:
            return default
        return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}

    @classmethod
    def _mapping_canonical_rows(
        cls,
        path: Path | None,
        frame_index: int,
    ) -> list[dict[str, object]] | None:
        """Read one frame from a canonical Parquet file.

        ``None`` means the canonical artifact is absent/unreadable, allowing
        the compatibility PNG path.  An empty list means the artifact was
        valid but contains no row for this frame; callers must preserve that
        distinction so a persisted UNAVAILABLE row blocks PNG fallback.
        """

        if path is None or not path.is_file():
            return None
        try:
            schema_names = set(pq.read_schema(path).names)
            if "frame_idx" not in schema_names:
                return None
            columns = [
                name
                for name in (
                    "frame_idx",
                    "aoi_id",
                    "mask_ref",
                    "mask_available",
                    "overlay_state",
                    "mask_source",
                    "propagation_confidence",
                    "reason",
                    "propagation_reason",
                    "rle_counts",
                    "mask_width",
                    "mask_height",
                )
                if name in schema_names
            ]
            table = pq.read_table(
                path,
                columns=columns,
                filters=[("frame_idx", "=", int(frame_index))],
            )
            return [dict(row) for row in table.to_pylist()]
        except Exception:  # pyarrow exception classes vary by supported version.
            return None

    @classmethod
    def _mapping_canonical_frame(
        cls,
        entry: dict[str, object],
        frame_index: int,
        *,
        aoi_id: str,
        label: str | None,
        color_hex: str,
    ) -> tuple[MappingFrameStateView, MappingMaskView | None, bool]:
        """Return canonical state/mask for one frame, if the state exists."""

        frame_path = cls._mapping_canonical_path(
            entry,
            "propagation_frames_parquet",
            "propagation_frames.parquet",
        )
        state_rows = cls._mapping_canonical_rows(frame_path, frame_index)
        if state_rows is None:
            return MappingFrameStateView(aoi_id=aoi_id), None, False
        requested_aoi = str(aoi_id or "").strip()
        matching_rows = [
            row
            for row in state_rows
            if not requested_aoi
            or not cls._mapping_row_text(row, "aoi_id")
            or cls._mapping_row_text(row, "aoi_id") == requested_aoi
        ]
        if not matching_rows:
            # A valid canonical file with no row for this AOI/frame is still
            # authoritative: treat the missing row as an unavailable state
            # instead of reviving a stale compatibility PNG.
            return (
                MappingFrameStateView(
                    aoi_id=requested_aoi or "__aoi__",
                    overlay_state="UNAVAILABLE",
                    reason="canonical_state_row_missing",
                    mask_available=False,
                    mask_source="canonical",
                ),
                None,
                True,
            )
        state_row = matching_rows[0]
        state = cls._mapping_row_text(state_row, "overlay_state").upper() or "UNAVAILABLE"
        mask_available = cls._mapping_row_bool(state_row, "mask_available")
        confidence = cls._mapping_row_float(state_row, "propagation_confidence")
        reason = (
            cls._mapping_row_text(state_row, "reason")
            or cls._mapping_row_text(state_row, "propagation_reason")
            or None
        )
        mask_source = cls._mapping_row_text(state_row, "mask_source") or None
        reference = cls._mapping_row_text(state_row, "mask_ref")

        mask: MappingMaskView | None = None
        if mask_available and reference and state != "UNAVAILABLE":
            mask_path = cls._mapping_canonical_path(entry, "masks_parquet", "masks.parquet")
            mask_rows = cls._mapping_canonical_rows(mask_path, frame_index)
            if mask_rows is not None:
                mask_row = next(
                    (
                        row
                        for row in mask_rows
                        if cls._mapping_row_text(row, "mask_ref") == reference
                    ),
                    None,
                )
                if mask_row is None:
                    mask_row = next(
                        (
                            row
                            for row in mask_rows
                            if cls._mapping_row_text(row, "aoi_id") == requested_aoi
                        ),
                        None,
                    )
                if mask_row is not None:
                    rle = cls._mapping_row_text(mask_row, "rle_counts")
                    try:
                        width = int(mask_row.get("mask_width") or 0)
                        height = int(mask_row.get("mask_height") or 0)
                    except (TypeError, ValueError):
                        width = height = 0
                    if rle and width > 0 and height > 0:
                        mask = MappingMaskView(
                            aoi_id=requested_aoi or cls._mapping_row_text(mask_row, "aoi_id") or "__aoi__",
                            mask_rle=rle,
                            mask_width=width,
                            mask_height=height,
                            label=label,
                            color_hex=color_hex,
                            overlay_state=state,
                            propagation_confidence=(
                                confidence
                                if confidence is not None
                                else cls._mapping_row_float(mask_row, "propagation_confidence")
                            ),
                            reason=reason
                            or cls._mapping_row_text(mask_row, "propagation_reason")
                            or None,
                            mask_source=mask_source
                            or cls._mapping_row_text(mask_row, "mask_source")
                            or None,
                        )
        if mask_available and mask is None:
            mask_available = False
            reason = reason or "canonical_mask_row_missing"
        return (
            MappingFrameStateView(
                aoi_id=requested_aoi or "__aoi__",
                overlay_state=state,
                propagation_confidence=confidence,
                reason=reason,
                mask_available=mask_available,
                mask_source=mask_source,
            ),
            mask,
            True,
        )

    @staticmethod
    def _mapping_mask_dir(
        entry: dict[str, object],
        name: str,
        payload_key: str,
    ) -> Path:
        run_dir = Path(str(entry["run_dir"]))
        local = run_dir / name
        if local.is_dir():
            return local
        payload = entry.get("payload")
        if isinstance(payload, dict):
            raw = payload.get(payload_key)
            if raw:
                candidate = Path(str(raw))
                if candidate.is_dir():
                    return candidate
            artifacts = payload.get("artifacts")
            if isinstance(artifacts, dict):
                raw = artifacts.get(payload_key)
                if raw:
                    candidate = Path(str(raw))
                    if candidate.is_dir():
                        return candidate
        return local

    @classmethod
    def _mapping_annotation(
        cls,
        base_row: dict[str, object],
        matching_row: dict[str, object] | None = None,
        *,
        fallback_point: tuple[float, float] = (0.0, 0.0),
    ) -> MappingAnnotationView | None:
        row = matching_row or base_row
        fixation_index = cls._mapping_csv_int(base_row, "fixation_index")
        frame_start = cls._mapping_csv_int(base_row, "frame_start")
        frame_end = cls._mapping_csv_int(base_row, "frame_end")
        if fixation_index is None:
            fixation_index = cls._mapping_csv_int(row, "fixation_index")
        if frame_start is None:
            frame_start = cls._mapping_csv_int(row, "frame_start")
        if frame_end is None:
            frame_end = cls._mapping_csv_int(row, "frame_end")
        if fixation_index is None or frame_start is None:
            return None
        frame_end = max(frame_start, frame_end if frame_end is not None else frame_start)
        x_px = cls._mapping_csv_float(base_row, "mean_x", fallback_point[0])
        y_px = cls._mapping_csv_float(base_row, "mean_y", fallback_point[1])
        semantic_label = (
            cls._mapping_csv_text(row, "semantic_target_label")
            or cls._mapping_csv_text(base_row, "semantic_target_label")
            or cls._mapping_csv_text(base_row, "attribution_label")
        )
        observed_label = (
            cls._mapping_csv_text(row, "semantic_observed_label")
            or cls._mapping_csv_text(row, "visible_content_label")
            or cls._mapping_csv_text(base_row, "visible_content_label")
        )
        semantic_status = (
            cls._mapping_csv_text(row, "semantic_status")
            or cls._mapping_csv_text(base_row, "semantic_status")
        )
        semantic_confidence = cls._mapping_csv_float(row, "semantic_confidence")
        aoi_id = cls._mapping_csv_text(row, "aoi_id") or cls._mapping_csv_text(base_row, "aoi_id")
        aoi_name = cls._mapping_csv_text(row, "aoi_name")
        aoi_status = (
            cls._mapping_csv_text(row, "aoi_match_status")
            or cls._mapping_csv_text(base_row, "aoi_match_status")
        )
        return MappingAnnotationView(
            fixation_index=int(fixation_index),
            frame_start=int(frame_start),
            frame_end=int(frame_end),
            x_px=float(x_px if x_px is not None else fallback_point[0]),
            y_px=float(y_px if y_px is not None else fallback_point[1]),
            semantic_label=semantic_label or None,
            observed_label=observed_label or None,
            semantic_status=semantic_status or None,
            semantic_confidence=semantic_confidence,
            aoi_id=aoi_id or None,
            aoi_name=aoi_name or None,
            aoi_status=aoi_status or None,
            fixation_id=(
                cls._mapping_csv_text(row, "fixation_id")
                or cls._mapping_csv_text(row, "event_id")
                or cls._mapping_csv_text(base_row, "fixation_id")
                or cls._mapping_csv_text(base_row, "event_id")
                or None
            ),
            match_confidence=(
                cls._mapping_csv_float(row, "match_score")
                if cls._mapping_csv_float(row, "match_score") is not None
                else cls._mapping_csv_float(base_row, "match_score")
            ),
            match_reason=(
                cls._mapping_csv_text(row, "reason")
                or cls._mapping_csv_text(base_row, "reason")
                or cls._mapping_csv_text(base_row, "match_reason")
                or None
            ),
        )

    @classmethod
    def _mapping_summary(
        cls,
        entry: dict[str, object],
        rows: list[dict[str, object]],
    ) -> AoiMappingSummaryView | None:
        payload = entry.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        aoi_id = str(payload.get("aoi_id") or "").strip()
        aoi_name = str(payload.get("aoi_name") or "").strip()
        if rows:
            aoi_id = aoi_id or cls._mapping_csv_text(rows[0], "aoi_id")
            aoi_name = aoi_name or cls._mapping_csv_text(rows[0], "aoi_name")
        if not aoi_id:
            return None
        statuses = [
            cls._mapping_csv_text(row, "aoi_match_status").upper()
            for row in rows
        ]
        semantic_statuses = [
            cls._mapping_csv_text(row, "semantic_status").upper()
            for row in rows
        ]
        frame_starts = [
            value
            for value in (cls._mapping_csv_int(row, "frame_start") for row in rows)
            if value is not None
        ]
        frame_ends = [
            value
            for value in (cls._mapping_csv_int(row, "frame_end") for row in rows)
            if value is not None
        ]
        return AoiMappingSummaryView(
            aoi_id=aoi_id,
            aoi_name=aoi_name or aoi_id,
            matched_count=sum(status in {"MATCHED", "MATCHED_LOW"} for status in statuses),
            ambiguous_count=sum(status == "AMBIGUOUS" for status in statuses),
            unmatched_count=sum(
                status in {"NOT_MATCHED", "UNMATCHED", "UNMAPPED", "UNAVAILABLE"}
                for status in statuses
            ),
            semantic_ok_count=sum(status in {"OK", "CONFIRMED"} for status in semantic_statuses),
            frame_start=min(frame_starts) if frame_starts else None,
            frame_end=max(frame_ends) if frame_ends else None,
        )

    def _weighted_v3_mapping_summaries(
        self,
        entry: dict[str, object],
        rows: list[dict[str, object]],
        project_id: str,
    ) -> tuple[AoiMappingSummaryView, ...]:
        """Project one V3 all-AOI match table into per-library AOI summaries."""
        by_aoi: dict[str, list[dict[str, object]]] = {}
        for row in rows:
            aoi_id = self._mapping_csv_text(row, "aoi_id")
            if aoi_id:
                by_aoi.setdefault(aoi_id, []).append(row)

        names: dict[str, str] = {}
        library = getattr(self._engine, "aoi_library_service", None)
        if library is not None:
            try:
                for item in library.list_aois(project_id):
                    aoi_id = str(getattr(item, "aoi_id", "") or "").strip()
                    if aoi_id:
                        names[aoi_id] = str(
                            getattr(item, "display_name", None)
                            or getattr(item, "name", None)
                            or aoi_id
                        ).strip()
            except (AttributeError, TypeError, ValueError):
                pass
        for aoi_id, aoi_rows in by_aoi.items():
            if aoi_id not in names:
                names[aoi_id] = next(
                    (
                        self._mapping_csv_text(row, "aoi_name")
                        for row in aoi_rows
                        if self._mapping_csv_text(row, "aoi_name")
                    ),
                    aoi_id,
                )

        result: list[AoiMappingSummaryView] = []
        for aoi_id in sorted(names):
            aoi_rows = by_aoi.get(aoi_id, [])
            statuses = [
                self._mapping_csv_text(row, "aoi_match_status").upper()
                for row in aoi_rows
            ]
            semantic_statuses = [
                self._mapping_csv_text(row, "semantic_status").upper()
                for row in aoi_rows
            ]
            starts = [
                value
                for value in (self._mapping_csv_int(row, "frame_start") for row in aoi_rows)
                if value is not None
            ]
            ends = [
                value
                for value in (self._mapping_csv_int(row, "frame_end") for row in aoi_rows)
                if value is not None
            ]
            result.append(
                AoiMappingSummaryView(
                    aoi_id=aoi_id,
                    aoi_name=names[aoi_id] or aoi_id,
                    matched_count=sum(status in {"MATCHED", "MATCHED_LOW"} for status in statuses),
                    ambiguous_count=sum(status == "AMBIGUOUS" for status in statuses),
                    unmatched_count=sum(
                        status in {"NOT_MATCHED", "UNMATCHED", "UNMAPPED", "UNAVAILABLE"}
                        for status in statuses
                    ),
                    semantic_ok_count=sum(
                        status in {"OK", "CONFIRMED"} for status in semantic_statuses
                    ),
                    frame_start=min(starts) if starts else None,
                    frame_end=max(ends) if ends else None,
                )
            )
        return tuple(result)

    @classmethod
    def _weighted_v3_mapping_statistics(
        cls,
        rows: list[dict[str, object]],
    ) -> MappingRunStatisticsView | None:
        """Summarize one V3 fixation table without assigning counts to an AOI."""
        if not rows:
            return None
        by_fixation: dict[str, dict[str, object]] = {}
        for index, row in enumerate(rows):
            fixation_key = (
                cls._mapping_csv_text(row, "fixation_id")
                or cls._mapping_csv_text(row, "fixation_index")
                or f"row:{index}"
            )
            by_fixation.setdefault(fixation_key, row)
        statuses = [
            cls._mapping_csv_text(row, "aoi_match_status").upper()
            for row in by_fixation.values()
        ]
        return MappingRunStatisticsView(
            fixation_count=len(by_fixation),
            matched_count=sum(status in {"MATCHED", "MATCHED_LOW"} for status in statuses),
            ambiguous_count=sum(status == "AMBIGUOUS" for status in statuses),
            unmatched_count=sum(
                status in {"NOT_MATCHED", "UNMATCHED", "UNMAPPED", "UNAVAILABLE"}
                for status in statuses
            ),
        )

    def _source_mapping_review_data(
        self,
        source,
    ) -> tuple[tuple[AoiMappingSummaryView, ...], MappingRunStatisticsView | None]:
        """Read truthful status counts for a versioned legacy source.

        The effective Review snapshot intentionally stores only actionable
        assignment rows.  That is enough for editing, but it would turn the
        original matching run's AMBIGUOUS/NOT_MATCHED rows into zeroes in the
        operation card.  Keep the source run's summary metadata visible while
        the versioned masks/assignments remain governed by the immutable
        snapshot.
        """
        cache_key = (
            str(source.project_id),
            str(source.recording_id),
            tuple(str(r) for r in getattr(source, "matching_run_ids", ()) or ()),
            str(getattr(source, "mapping_run_id", "") or ""),
            str(getattr(source, "snapshot_hash", "") or getattr(source, "source_bundle_hash", "") or ""),
            str(getattr(source, "mapping_artifact_index_sha256", "") or ""),
        )
        if hasattr(self, "_source_review_data_cache") and cache_key in self._source_review_data_cache:
            return self._source_review_data_cache[cache_key]

        aoi_dir = self._engine.store.recording_path(
            source.project_id,
            source.recording_id,
        ) / "derived" / "aoi"
        entries = self._mapping_artifact_entries(
            aoi_dir,
            tuple(source.matching_run_ids),
        )
        latest_by_aoi: dict[str, tuple[dict[str, object], list[dict[str, object]] | None]] = {}
        summaries: list[AoiMappingSummaryView] = []
        run_statistics: MappingRunStatisticsView | None = None
        for entry in sorted(
            entries,
            key=lambda item: (
                str(item.get("created_at") or ""),
                int(item.get("priority", 0)),
            ),
            reverse=True,
        ):
            kind = str(entry.get("kind") or "")
            if kind not in ("aoi_matching", "weighted_evidence_fusion"):
                continue
            if kind == "weighted_evidence_fusion":
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                pipeline_name = str(payload.get("pipeline") or "")
                if pipeline_name in {"composite_aoi_mapping", "aoi_composite_v1"}:
                    labels_csv = Path(str(entry["run_dir"])) / "fixation_aoi_labels.csv"
                    rows = self._read_mapping_csv(labels_csv) if labels_csv.is_file() else []
                    for r in rows:
                        if "primary_aoi_id" in r and "aoi_id" not in r:
                            r["aoi_id"] = r["primary_aoi_id"]
                        if "assignment_status" in r and "aoi_match_status" not in r:
                            r["aoi_match_status"] = r["assignment_status"]
                else:
                    rows = self._read_v3_indexed_csv(
                        Path(str(entry["run_dir"])),
                        "fixation_aoi_matches.csv",
                        expected_run_id=str(entry.get("run_id") or source.mapping_run_id),
                    )
                if run_statistics is None:
                    run_statistics = self._weighted_v3_mapping_statistics(rows)
                summaries.extend(
                    self._weighted_v3_mapping_summaries(
                        entry,
                        rows,
                        source.project_id,
                    )
                )
            else:
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                aoi_id = str(payload.get("aoi_id") or "").strip()
                if not aoi_id:
                    rows = self._read_mapping_csv(
                        Path(str(entry["run_dir"])) / "fixation_aoi_matches.csv"
                    )
                    if rows:
                        aoi_id = self._mapping_csv_text(rows[0], "aoi_id")
                if aoi_id and aoi_id not in latest_by_aoi:
                    latest_by_aoi[aoi_id] = (entry, None)

        for entry, preloaded_rows in latest_by_aoi.values():
            if preloaded_rows is not None:
                rows = preloaded_rows
            else:
                run_dir = Path(str(entry["run_dir"]))
                rows = self._read_mapping_csv(run_dir / "fixation_aoi_matches.csv")
                if not rows:
                    payload = entry.get("payload")
                    payload = payload if isinstance(payload, dict) else {}
                    raw = payload.get("matches_csv_path")
                    if raw:
                        rows = self._read_mapping_csv(Path(str(raw)))
            summary = self._mapping_summary(entry, rows)
            if summary is not None:
                summaries.append(summary)
        result = (tuple(sorted(summaries, key=lambda item: item.aoi_id)), run_statistics)
        if not hasattr(self, "_source_review_data_cache"):
            self._source_review_data_cache = {}
        self._source_review_data_cache[cache_key] = result
        return result

    @classmethod
    def _legacy_tracking_masks(
        cls,
        entries: list[dict[str, object]],
        frame_index: int,
        fallback_path: Path | None = None,
    ) -> list[MappingMaskView]:
        paths: list[Path] = []
        for entry in entries:
            if entry.get("kind") != "tracking":
                continue
            paths.append(Path(str(entry["run_dir"])) / "masks.parquet")
        if fallback_path is not None:
            paths.append(fallback_path)

        for path in paths:
            if not path.is_file():
                continue
            try:
                table = pq.read_table(
                    path,
                    columns=[
                        "frame_idx",
                        "aoi_id",
                        "is_active",
                        "rle_counts",
                        "mask_width",
                        "mask_height",
                    ],
                    filters=[("frame_idx", "=", int(frame_index))],
                )
            except (OSError, ValueError, RuntimeError):
                continue
            masks: list[MappingMaskView] = []
            for row in table.to_pylist():
                if not bool(row.get("is_active", True)):
                    continue
                aoi_id = str(row.get("aoi_id") or "").strip()
                rle = str(row.get("rle_counts") or "").strip()
                width = int(row.get("mask_width") or 0)
                height = int(row.get("mask_height") or 0)
                if not aoi_id or not rle or width <= 0 or height <= 0:
                    continue
                masks.append(
                    MappingMaskView(
                        aoi_id=aoi_id,
                        mask_rle=rle,
                        mask_width=width,
                        mask_height=height,
                        label=None,
                        color_hex="#3B82F6",
                    )
                )
            if masks:
                return masks
        return []

    @staticmethod
    def _path_is_under(path: Path, root: Path) -> bool:
        """Return whether a discovered artifact path belongs to one root."""
        try:
            path.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            return False
        return True

    def get_mapping_frame_data(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        frame_index: int,
    ) -> MappingFrameDataView:
        """Read the completed fixation/AOI artifacts needed by Page7."""
        try:
            aoi_dir = self._engine.store.recording_path(project_id, recording_id) / "derived" / "aoi"
            entries = self._mapping_artifact_entries(aoi_dir, tuple(mapping_run_ids or ()))
            if not entries:
                # A missing source-pinned run must not make the compatibility
                # loader fall through to the original-scene flat masks.  The
                # flat fallback remains only for the explicit legacy marker
                # (and for an unpinned legacy caller).
                allow_flat_fallback = not mapping_run_ids or all(
                    str(value).strip() == "LEGACY_MAPPING"
                    for value in tuple(mapping_run_ids or ())
                )
                legacy_masks = self._legacy_tracking_masks(
                    [],
                    int(frame_index),
                    fallback_path=(aoi_dir / "masks.parquet") if allow_flat_fallback else None,
                )
                return MappingFrameDataView(
                    project_id=str(project_id),
                    recording_id=str(recording_id),
                    mapping_run_id="",
                    frame_index=int(frame_index),
                    masks=tuple(legacy_masks),
                    frame_states=tuple(
                        MappingFrameStateView(
                            aoi_id=mask.aoi_id,
                            overlay_state="AVAILABLE",
                            reason="legacy_tracking_fallback",
                            mask_available=True,
                            mask_source="legacy_tracking",
                        )
                        for mask in legacy_masks
                    ),
                )

            matching_by_aoi: dict[str, dict[str, object]] = {}
            base_entry: dict[str, object] | None = None
            for entry in sorted(
                entries,
                key=lambda item: (str(item.get("created_at") or ""), int(item.get("priority", 0))),
                reverse=True,
            ):
                kind = str(entry.get("kind") or "")
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                if kind == "aoi_matching":
                    aoi_key = str(payload.get("aoi_id") or entry.get("run_id") or "").strip()
                    if aoi_key and aoi_key not in matching_by_aoi:
                        matching_by_aoi[aoi_key] = entry
                elif kind == "weighted_evidence_fusion":
                    if base_entry is None:
                        base_entry = entry
                    matching_by_aoi[str(entry.get("run_id") or "v3")] = entry
                elif kind == "fixation_attribution" and base_entry is None:
                    base_entry = entry

            matching_entries = list(matching_by_aoi.values())
            base_rows: list[dict[str, object]] = []
            if base_entry is not None:
                base_run_dir = Path(str(base_entry["run_dir"]))
                base_payload = base_entry.get("payload")
                base_payload = base_payload if isinstance(base_payload, dict) else {}
                if str(base_payload.get("pipeline") or "") == "weighted_evidence_fusion_v3":
                    base_rows = self._read_v3_indexed_csv(
                        base_run_dir,
                        "fixation_attributions.csv",
                        expected_run_id=str(base_entry.get("run_id") or ""),
                    )
                else:
                    base_rows = self._read_mapping_csv(
                        base_run_dir / "fixation_attributions.csv"
                    )
            if (
                base_entry is not None
                and not base_rows
                and str(base_payload.get("pipeline") or "") != "weighted_evidence_fusion_v3"
            ):
                payload = base_entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                artifacts = payload.get("artifacts")
                raw = artifacts.get("attributions") if isinstance(artifacts, dict) else None
                if raw:
                    base_rows = self._read_mapping_csv(Path(str(raw)))

            matching_rows: list[tuple[dict[str, object], dict[str, object]]] = []
            summaries: list[AoiMappingSummaryView] = []
            run_statistics: MappingRunStatisticsView | None = None
            for entry in matching_entries:
                run_dir = Path(str(entry["run_dir"]))
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                is_v3 = str(payload.get("pipeline") or "") == "weighted_evidence_fusion_v3"
                is_composite = str(payload.get("pipeline") or "") in {"composite_aoi_mapping", "aoi_composite_v1"}
                if is_composite:
                    labels_csv = run_dir / "fixation_aoi_labels.csv"
                    if labels_csv.is_file():
                        rows = self._read_mapping_csv(labels_csv)
                        for r in rows:
                            if "primary_aoi_id" in r and "aoi_id" not in r:
                                r["aoi_id"] = r["primary_aoi_id"]
                            if "assignment_status" in r and "aoi_match_status" not in r:
                                r["aoi_match_status"] = r["assignment_status"]
                    else:
                        rows = []
                elif is_v3:
                    rows = self._read_v3_indexed_csv(
                        run_dir,
                        "fixation_aoi_matches.csv",
                        expected_run_id=str(entry.get("run_id") or ""),
                    )
                else:
                    rows = self._read_mapping_csv(run_dir / "fixation_aoi_matches.csv")
                if not rows and not is_v3 and not is_composite:
                    raw = payload.get("matches_csv_path")
                    if raw:
                        rows = self._read_mapping_csv(Path(str(raw)))
                if is_v3 or is_composite:
                    if run_statistics is None:
                        run_statistics = self._weighted_v3_mapping_statistics(rows)
                    summaries.extend(
                        self._weighted_v3_mapping_summaries(
                            entry,
                            rows,
                            str(project_id),
                        )
                    )
                else:
                    summary = self._mapping_summary(entry, rows)
                    if summary is not None:
                        summaries.append(summary)
                for row in rows:
                    matching_rows.append((row, entry))

            matching_by_fixation: dict[str, list[dict[str, object]]] = {}
            for row, _entry in matching_rows:
                key = self._mapping_csv_text(row, "fixation_index")
                if key:
                    matching_by_fixation.setdefault(key, []).append(row)

            annotations: list[MappingAnnotationView] = []
            if base_rows:
                for row in base_rows:
                    start = self._mapping_csv_int(row, "frame_start")
                    end = self._mapping_csv_int(row, "frame_end")
                    if start is None or end is None or not int(start) <= int(frame_index) <= int(end):
                        continue
                    key = self._mapping_csv_text(row, "fixation_index")
                    related = matching_by_fixation.get(key, ())
                    rows_to_render = related or (None,)
                    for matching_row in rows_to_render:
                        annotation = self._mapping_annotation(row, matching_row)
                        if annotation is not None:
                            annotations.append(annotation)
            else:
                for row, _entry in matching_rows:
                    start = self._mapping_csv_int(row, "frame_start")
                    end = self._mapping_csv_int(row, "frame_end")
                    if start is None or end is None or not int(start) <= int(frame_index) <= int(end):
                        continue
                    annotation = self._mapping_annotation(row, row)
                    if annotation is not None:
                        annotations.append(annotation)

            masks: list[MappingMaskView] = []
            frame_states: list[MappingFrameStateView] = []
            seen_paths: set[str] = set()
            if base_entry is not None:
                mask_dir = self._mapping_mask_dir(
                    base_entry,
                    "overlay_masks",
                    "mask_overlay_masks",
                )
                path = mask_dir / f"frame_{int(frame_index):06d}.png"
                mask = self._mapping_mask_from_png(
                    path,
                    aoi_id="__fixation__",
                    label=None,
                    color_hex="#8B5CF6",
                )
                if mask is not None:
                    masks.append(mask)
                    seen_paths.add(str(path.resolve()))

            for entry in matching_entries:
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                aoi_id = str(payload.get("aoi_id") or "").strip() or "__aoi__"
                color = str(payload.get("aoi_color_hex") or "#3B82F6")

                canonical_state, canonical_mask, has_canonical_state = (
                    self._mapping_canonical_frame(
                        entry,
                        int(frame_index),
                        aoi_id=aoi_id,
                        label=(str(payload.get("aoi_name") or "").strip() or None),
                        color_hex=color,
                    )
                )
                if has_canonical_state:
                    # A canonical row is authoritative, including an
                    # UNAVAILABLE row.  Never replace it with an older PNG or
                    # a tracking artifact for the same frame.
                    frame_states.append(canonical_state)
                    if canonical_mask is not None:
                        masks.append(canonical_mask)
                    continue

                mask_dir = self._mapping_mask_dir(entry, "aoi_masks", "mask_dir_path")
                path = mask_dir / f"frame_{int(frame_index):06d}.png"
                resolved_path = str(path.resolve())
                if resolved_path in seen_paths:
                    continue
                mask = self._mapping_mask_from_png(
                    path,
                    aoi_id=aoi_id,
                    label=None,
                    color_hex=color,
                )
                if mask is not None:
                    masks.append(mask)
                    seen_paths.add(resolved_path)
                    frame_states.append(
                        MappingFrameStateView(
                            aoi_id=aoi_id,
                            overlay_state="AVAILABLE",
                            reason="legacy_png_fallback",
                            mask_available=True,
                            mask_source="legacy_png",
                        )
                    )
                else:
                    frame_states.append(
                        MappingFrameStateView(
                            aoi_id=aoi_id,
                            overlay_state="UNAVAILABLE",
                            reason="legacy_png_missing",
                            mask_available=False,
                            mask_source="legacy_png",
                        )
                    )

            has_external_entry = any(
                self._path_is_under(
                    Path(str(entry.get("run_dir") or "")),
                    aoi_dir / "sources",
                )
                for entry in entries
            )
            # A canonical state row is authoritative even when its mask is
            # unavailable.  Only an entirely legacy payload can use the old
            # tracking/flat-mask fallback.
            if not masks and not frame_states:
                masks = self._legacy_tracking_masks(
                    entries,
                    int(frame_index),
                    fallback_path=None if has_external_entry else aoi_dir / "masks.parquet",
                )
                frame_states.extend(
                    MappingFrameStateView(
                        aoi_id=mask.aoi_id,
                        overlay_state="AVAILABLE",
                        reason="legacy_tracking_fallback",
                        mask_available=True,
                        mask_source="legacy_tracking",
                    )
                    for mask in masks
                )

            primary_entry = (
                matching_entries[0]
                if matching_entries
                else base_entry
                or (entries[0] if entries else None)
            )
            primary_run_id = str(primary_entry.get("run_id") or "") if primary_entry else ""
            source_provenance = self._mapping_entry_source_provenance(primary_entry)
            return MappingFrameDataView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                mapping_run_id=primary_run_id,
                frame_index=int(frame_index),
                masks=tuple(masks),
                frame_states=tuple(frame_states),
                annotations=tuple(annotations),
                aoi_summaries=tuple(summaries),
                run_statistics=run_statistics,
                **source_provenance,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (OSError, ValueError, RuntimeError) as e:
            raise UserError(
                code="REVIEW_MAPPING_FRAME_LOAD_FAILED",
                title="Mapping overlay unavailable",
                message=str(e),
                retryable=True,
            ) from e

    def get_mapping_frame_data_range(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        frame_start: int,
        frame_end: int,
    ) -> tuple[MappingFrameDataView, ...]:
        """Read one bounded compatibility mapping range in one worker call.

        The range is assembled behind one port boundary so Review can warm an
        active fixation without submitting one task per decoded video frame.
        Each DTO still uses the existing source-pinned single-frame reader,
        preserving its lineage and frame/source identity checks.
        """
        start = max(0, int(frame_start))
        end = min(max(start, int(frame_end)), start + 511)
        return tuple(
            self.get_mapping_frame_data(
                project_id,
                recording_id,
                tuple(mapping_run_ids or ()),
                frame_index,
            )
            for frame_index in range(start, end + 1)
        )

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
                self._engine.store.recording_path(project_id, recording_id)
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
                    title="Mapping overlay export unavailable",
                    message="No completed source-pinned mapping run was found.",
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
                    title="Mapping source video unavailable",
                    message="The mapping manifest has no source video path.",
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
            result = export_canonical_overlay_video(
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
                title="Mapping overlay export failed",
                message=str(e),
                retryable=True,
            ) from e

    def get_mapping_frame_data_for_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
    ) -> MappingFrameDataView:
        """Render one frame from the versioned effective Review snapshot."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_UNAVAILABLE",
                title="Versioned Review overlay unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            version = self._engine.mapping_version_service.get_version(
                project_id, recording_id, version_id
            )
            source = self._revision_source_for_version(project_id, recording_id, version)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            snapshot = self._review_revisions.get_effective_snapshot(
                source, version_id=version_id
            )
            masks = self._revision_frame_masks(
                project_id, recording_id, version_id, int(frame_index), source=source
            ) or []
            fixations = self._review_revisions.get_fixations(
                source, version_id=version_id
            )
            annotations: list[MappingAnnotationView] = []
            for fixation_index, fixation in enumerate(fixations):
                frame = int(frame_index)
                if not fixation.start_frame <= frame <= fixation.end_frame:
                    continue
                assignment = next(
                    (
                        item
                        for item in fixation.assignments
                        if item.frame_index == frame
                    ),
                    None,
                )
                if assignment is None:
                    # Legacy matching stores PNGs only for representative
                    # frames.  The fixation still has one final semantic/AOI
                    # result, so carry that metadata across the fixation for
                    # the Review annotation while keeping masks frame-scoped.
                    assignment = next(
                        (
                            item
                            for item in fixation.assignments
                            if item.aoi_id or item.semantic_label
                        ),
                        None,
                    )
                annotations.append(
                    MappingAnnotationView(
                        fixation_index=fixation_index,
                        frame_start=fixation.start_frame,
                        frame_end=fixation.end_frame,
                        x_px=float(fixation.x_px) if fixation.x_px is not None else None,
                        y_px=float(fixation.y_px) if fixation.y_px is not None else None,
                        semantic_label=(
                            assignment.semantic_label if assignment is not None else None
                        ),
                        aoi_id=(assignment.aoi_id if assignment is not None else None),
                        aoi_status=self._fixation_annotation_status(
                            fixation,
                            assignment,
                        ),
                        fixation_id=fixation.fixation_id,
                        match_confidence=fixation.automatic_confidence,
                        match_reason=fixation.automatic_reason,
                    )
                )
            summaries, run_statistics = self._source_mapping_review_data(source)
            if not summaries:
                # Versioned synthetic fixtures and tracking-only sources may
                # not have a CSV summary.  Preserve their effective assignment
                # fallback instead of hiding a valid AOI card.
                grouped: dict[str, list[object]] = {}
                for assignment in snapshot.assignments:
                    if assignment.aoi_id:
                        grouped.setdefault(assignment.aoi_id, []).append(assignment)
                summaries = tuple(
                    AoiMappingSummaryView(
                        aoi_id=aoi_id,
                        aoi_name=aoi_id,
                        matched_count=len(
                            {
                                item.fixation_id or f"{item.object_id}:{item.frame_index}"
                                for item in assignments
                            }
                        ),
                        frame_start=min(item.frame_index for item in assignments),
                        frame_end=max(item.frame_index for item in assignments),
                    )
                    for aoi_id, assignments in sorted(grouped.items())
                    if assignments
                )
            source_provenance = {
                "analysis_source_id": str(
                    getattr(source, "analysis_source_id", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "analysis_source_kind": str(
                    getattr(source, "analysis_source_kind", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "source_video_sha256": str(
                    getattr(source, "video_sha256", "") or ""
                ).strip()
                or None,
                "transfer_run_id": str(
                    getattr(source, "transfer_run_id", "") or ""
                ).strip()
                or None,
                "alignment_id": str(
                    getattr(source, "alignment_id", "") or ""
                ).strip()
                or None,
                "event_projection_id": str(
                    getattr(source, "event_projection_id", "") or ""
                ).strip()
                or None,
                "source_manifest_sha256": str(
                    getattr(source, "source_manifest_sha256", "") or ""
                ).strip()
                or None,
            }
            return MappingFrameDataView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                mapping_run_id=version.mapping_run_id,
                frame_index=int(frame_index),
                masks=tuple(masks),
                annotations=tuple(annotations),
                aoi_summaries=summaries,
                version_id=version.version_id,
                run_statistics=run_statistics,
                **source_provenance,
            )
        except UserError:
            raise
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        except (ReviewRevisionValidationError, OSError, TypeError, ValueError) as error:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_LOAD_FAILED",
                title="版本化 Mapping overlay unavailable",
                message=str(error),
                retryable=True,
            ) from error

    def get_mapping_frame_data_for_version_range(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_start: int,
        frame_end: int,
    ) -> tuple[MappingFrameDataView, ...]:
        """Read one bounded immutable-version mapping range in one call.

        Resolve the immutable version, effective fixation snapshot and mapping
        summaries once.  Only the frame-local mask artifact is queried per
        frame; repeatedly rebuilding the full fixation snapshot here was the
        main source of playback starvation in the former one-frame loop.
        """
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_UNAVAILABLE",
                title="Versioned Review overlay unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        start = max(0, int(frame_start))
        end = min(max(start, int(frame_end)), start + 511)
        try:
            version = self._engine.mapping_version_service.get_version(
                project_id, recording_id, version_id
            )
            source = self._revision_source_for_version(project_id, recording_id, version)
            if source is None:
                raise ReviewRevisionValidationError(
                    "the selected mapping version has no fixation/matching source"
                )
            snapshot = self._review_revisions.get_effective_snapshot(
                source, version_id=version_id
            )
            fixations = tuple(
                self._review_revisions.get_fixations(source, version_id=version_id)
            )
            range_fixations = [
                (idx, fix)
                for idx, fix in enumerate(fixations)
                if fix.end_frame >= start and fix.start_frame <= end
            ]
            summaries, run_statistics = self._source_mapping_review_data(source)
            if not summaries:
                grouped: dict[str, list[object]] = {}
                for assignment in snapshot.assignments:
                    if assignment.aoi_id:
                        grouped.setdefault(assignment.aoi_id, []).append(assignment)
                summaries = tuple(
                    AoiMappingSummaryView(
                        aoi_id=aoi_id,
                        aoi_name=aoi_id,
                        matched_count=len(
                            {
                                item.fixation_id or f"{item.object_id}:{item.frame_index}"
                                for item in assignments
                            }
                        ),
                        frame_start=min(item.frame_index for item in assignments),
                        frame_end=max(item.frame_index for item in assignments),
                    )
                    for aoi_id, assignments in sorted(grouped.items())
                    if assignments
                )
            source_provenance = {
                "analysis_source_id": str(
                    getattr(source, "analysis_source_id", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "analysis_source_kind": str(
                    getattr(source, "analysis_source_kind", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "source_video_sha256": str(
                    getattr(source, "video_sha256", "") or ""
                ).strip()
                or None,
                "transfer_run_id": str(
                    getattr(source, "transfer_run_id", "") or ""
                ).strip()
                or None,
                "alignment_id": str(
                    getattr(source, "alignment_id", "") or ""
                ).strip()
                or None,
                "event_projection_id": str(
                    getattr(source, "event_projection_id", "") or ""
                ).strip()
                or None,
                "source_manifest_sha256": str(
                    getattr(source, "source_manifest_sha256", "") or ""
                ).strip()
                or None,
            }

            def build_frame(frame_index: int) -> MappingFrameDataView:
                masks = self._revision_frame_masks(
                    project_id, recording_id, version_id, int(frame_index), source=source
                ) or []
                annotations: list[MappingAnnotationView] = []
                for fixation_index, fixation in range_fixations:
                    frame = int(frame_index)
                    if not fixation.start_frame <= frame <= fixation.end_frame:
                        continue
                    assignment = next(
                        (
                            item
                            for item in fixation.assignments
                            if item.frame_index == frame
                        ),
                        None,
                    )
                    if assignment is None:
                        assignment = next(
                            (
                                item
                                for item in fixation.assignments
                                if item.aoi_id or item.semantic_label
                            ),
                            None,
                        )
                    annotations.append(
                        MappingAnnotationView(
                            fixation_index=fixation_index,
                            frame_start=fixation.start_frame,
                            frame_end=fixation.end_frame,
                            x_px=float(fixation.x_px) if fixation.x_px is not None else None,
                            y_px=float(fixation.y_px) if fixation.y_px is not None else None,
                            semantic_label=(
                                assignment.semantic_label if assignment is not None else None
                            ),
                            aoi_id=(assignment.aoi_id if assignment is not None else None),
                            aoi_status=self._fixation_annotation_status(
                                fixation,
                                assignment,
                            ),
                            fixation_id=fixation.fixation_id,
                            match_confidence=fixation.automatic_confidence,
                            match_reason=fixation.automatic_reason,
                        )
                    )
                return MappingFrameDataView(
                    project_id=str(project_id),
                    recording_id=str(recording_id),
                    mapping_run_id=version.mapping_run_id,
                    frame_index=int(frame_index),
                    masks=tuple(masks),
                    annotations=tuple(annotations),
                    aoi_summaries=summaries,
                    version_id=version.version_id,
                    run_statistics=run_statistics,
                    **source_provenance,
                )

            return tuple(build_frame(frame_index) for frame_index in range(start, end + 1))
        except UserError:
            raise
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        except (ReviewRevisionValidationError, OSError, TypeError, ValueError) as error:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_LOAD_FAILED",
                title="版本化 Mapping overlay unavailable",
                message=str(error),
                retryable=True,
            ) from error

    def create_manual_issue(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
        start_frame: int,
        end_frame: int,
        aoi_id: str | None = None,
        note: str | None = None,
    ) -> ReviewIssueView:
        try:
            issue = self._engine.aoi_review_service.create_review_issue(
                project_id,
                recording_id,
                review_session_id,
                aoi_id=aoi_id,
                start_frame=start_frame,
                end_frame=end_frame,
                anchor_frame=start_frame,
                issue_type="manual",
                severity="info",
                source="manual",
                note=note,
            )
            return self._issue_view(issue)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_INVALID",
                title="Review issue 无效",
                message=str(e),
                retryable=False,
            ) from e

    def update_review_issue(
        self,
        project_id: str,
        recording_id: str,
        issue_id: str,
        status: str | None = None,
        correction_request_id: str | None = None,
    ) -> ReviewIssueView:
        try:
            issue = self._engine.aoi_review_service.update_review_issue(
                project_id,
                recording_id,
                issue_id,
                status=ReviewIssueStatus(status) if status is not None else None,
                correction_request_id=correction_request_id,
            )
            return self._issue_view(issue)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_INVALID",
                title="Review issue 状态无效",
                message=str(e),
                retryable=False,
            ) from e

    def approve_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> MappingVersionView:
        try:
            version = self._engine.aoi_review_service.approve_mapping_version(
                project_id,
                recording_id,
                version_id,
            )
            return self._version_view(version)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_INVALID",
                title="Mapping version 无法批准",
                message=str(e),
                retryable=False,
            ) from e

    def delete_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> None:
        try:
            self._engine.mapping_version_service.delete_version(
                project_id,
                recording_id,
                version_id,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_VERSION_DELETE_FAILED",
                title="无法删除 Mapping 版本",
                message=str(e),
                retryable=False,
            ) from e

    @staticmethod
    def _seed_view(seed) -> EditedSeedMaskView:
        return EditedSeedMaskView(
            seed_id=seed.seed_id,
            frame_index=seed.frame_index,
            aoi_id=seed.aoi_id,
            mask_rle=seed.mask_rle,
            mask_width=seed.mask_width,
            mask_height=seed.mask_height,
            source_method=seed.source_method,
            accepted=seed.accepted,
        )

    def preview_mask(
        self,
        project_id: str,
        recording_id: str,
        frame_index: int,
        aoi_id: str,
        image_rgb,
        points: tuple[tuple[float, float], ...],
        point_labels: tuple[int, ...],
        source_method: str,
    ) -> EditedSeedMaskView:
        try:
            seed = self._engine.aoi_mask_editor_service.preview(
                image_rgb,
                frame_index=frame_index,
                aoi_id=aoi_id,
                points=points,
                point_labels=point_labels,
                source_method=source_method,
            )
            return self._seed_view(seed)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (TypeError, ValueError, RuntimeError) as e:
            raise UserError(
                code="MASK_PREVIEW_FAILED",
                title="Mask preview failed",
                message=str(e),
                retryable=True,
            ) from e

    def accept_mask(
        self,
        project_id: str,
        recording_id: str,
        seed: EditedSeedMaskView,
    ) -> str:
        try:
            accepted = EditedSeedMask.model_validate(seed.__dict__).model_copy(
                update={"accepted": True}
            )
            return self._engine.aoi_mask_editor_service.accept_seed(
                project_id, recording_id, accepted
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (TypeError, ValueError, RuntimeError) as e:
            raise UserError(
                code="MASK_ACCEPT_FAILED",
                title="Mask acceptance failed",
                message=str(e),
                retryable=False,
            ) from e

    @staticmethod
    def _correction_view(request) -> CorrectionRequestView:
        return CorrectionRequestView(
            correction_id=request.correction_id,
            mapping_run_id=request.mapping_run_id,
            branch_id=request.branch_id,
            base_version_id=request.base_version_id,
            issue_id=request.issue_id,
            aoi_id=request.aoi_id,
            start_frame=request.start_frame,
            anchor_frame=request.anchor_frame,
            end_frame=request.end_frame,
            method=request.method,
            seed_mask_reference=request.seed_mask_reference,
            status=request.status.value,
            error_message=request.error_message,
            new_version_id=request.new_version_id,
        )

    def list_correction_requests(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str | None = None,
    ) -> list[CorrectionRequestView]:
        try:
            requests = self._engine.aoi_correction_request_service.list_requests(
                project_id,
                recording_id,
                branch_id=branch_id,
            )
            return [self._correction_view(request) for request in requests]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def create_correction_request(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        branch_id: str,
        base_version_id: str,
        aoi_id: str,
        start_frame: int,
        anchor_frame: int,
        end_frame: int,
        method: str,
        seed_mask_reference: str,
        issue_id: str | None = None,
    ) -> CorrectionRequestView:
        try:
            branch = self._engine.mapping_version_service.get_branch(
                project_id, recording_id, branch_id
            )
            if branch.name == "main":
                branch = self._engine.mapping_version_service.create_branch(
                    project_id,
                    recording_id,
                    mapping_run_id,
                    base_version_id,
                    f"review-{uuid.uuid4().hex[:8]}",
                )
                branch_id = branch.branch_id
            request = self._engine.aoi_correction_request_service.create_request(
                project_id,
                recording_id,
                mapping_run_id,
                branch_id,
                base_version_id,
                issue_id,
                aoi_id,
                start_frame,
                anchor_frame,
                end_frame,
                method,
                seed_mask_reference,
            )
            if issue_id:
                self._engine.aoi_review_service.update_review_issue(
                    project_id,
                    recording_id,
                    issue_id,
                    status=ReviewIssueStatus.CORRECTION_CREATED,
                    correction_request_id=request.correction_id,
                )
            return self._correction_view(request)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="CORRECTION_INVALID",
                title="Correction request 无效",
                message=str(e),
                retryable=False,
            ) from e

    def delete_correction_request(
        self,
        project_id: str,
        recording_id: str,
        correction_id: str,
    ) -> None:
        try:
            self._engine.aoi_correction_request_service.delete_request(
                project_id,
                recording_id,
                correction_id,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="CORRECTION_INVALID",
                title="Correction request 无法删除",
                message=str(e),
                retryable=False,
            ) from e

    def run_revisions(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str,
        base_version_id: str,
        correction_ids: list[str],
        progress=None,
        cancellation=None,
        cutie_runtime_options=None,
    ) -> RecomputeResultView:
        """Run pending requests off the GUI thread and commit one child version."""
        backend = CutiePropagationBackend(
            self._engine.aoi_tracking_service,
            self._engine.aoi_frame_index_service,
            runtime_options=cutie_runtime_options,
        )

        def source_video_path_resolver(
            source_project_id: str,
            source_recording_id: str,
            source_id: str,
        ) -> str | None:
            source_service = getattr(self._engine, "analysis_source_service", None)
            if source_service is None:
                raise ReviewRevisionValidationError(
                    "external recompute requires the AnalysisSource resolver"
                )
            resolved_source = source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=source_project_id,
                    recording_id=source_recording_id,
                    source_id=source_id,
                )
            )
            path = str(getattr(resolved_source, "video_path", "") or "")
            if (
                not bool(getattr(resolved_source, "available", False))
                or str(getattr(resolved_source, "kind", "")) != "synced_external"
                or not path
                or not Path(path).is_file()
            ):
                raise ReviewRevisionValidationError(
                    "selected external recompute source video is unavailable"
                )
            return path

        service = RecomputeService(
            self._engine.store,
            self._engine.mapping_version_service,
            self._engine.aoi_correction_request_service,
            backend,
            seed_loader=self._engine.aoi_mask_editor_service.load_seed,
            source_video_path_resolver=source_video_path_resolver,
        )

        def emit_progress(item: RecomputeProgress) -> None:
            if progress is not None:
                progress(
                    RecomputeProgressView(
                        job_id=item.job_id,
                        current_correction=item.current_correction,
                        total_corrections=item.total_corrections,
                        aoi_id=item.aoi_id,
                        current_frame=item.current_frame,
                        range_start=item.range_start,
                        range_end=item.range_end,
                        overall_fraction=item.overall_fraction,
                        status=item.status,
                        message=item.message,
                    )
                )

        token = getattr(cancellation, "token", cancellation)
        try:
            result = service.run(
                project_id,
                recording_id,
                branch_id,
                base_version_id,
                correction_ids,
                progress=emit_progress,
                cancellation=token,
            )
            child = self._engine.mapping_version_service.commit_recomputed_version(
                project_id,
                recording_id,
                branch_id,
                base_version_id,
                result.staging_path,
                analysis_source_id=result.analysis_source_id,
                analysis_source_kind=result.analysis_source_kind,
                source_video_sha256=result.source_video_sha256,
                transfer_run_id=result.transfer_run_id,
                alignment_id=result.alignment_id,
                event_projection_id=result.event_projection_id,
            )
            for correction_id in result.correction_ids:
                self._engine.aoi_correction_request_service.set_status(
                    project_id,
                    recording_id,
                    correction_id,
                    CorrectionStatus.COMPLETED,
                    new_version_id=child.version_id,
                )
            return RecomputeResultView(
                job_id=result.job_id,
                branch_id=branch_id,
                base_version_id=base_version_id,
                correction_ids=result.correction_ids,
                child_version_id=child.version_id,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (OSError, RuntimeError, TypeError, ValueError) as e:
            raise UserError(
                code="RECOMPUTE_FAILED",
                title="AOI revision recompute failed",
                message=str(e),
                retryable=True,
            ) from e

    # ------------------------------------------------------------------
    # Two-tier confirmation: L1 single fixation, L2 recording publish
    # ------------------------------------------------------------------

    def _revision_commit_context(
        self, project_id, recording_id, mapping_run_id, version_id, operator, *, create_branch=True
    ):
        """Resolve the frozen (version, source, branch) triple for a commit.

        Both the per-fixation confirmation and the recording publish need the
        same lineage validation, so it lives here instead of being copied.
        Read-only callers pass ``create_branch=False`` so summarizing progress
        never mutates the version graph.
        """
        versions = self._engine.mapping_version_service.list_versions(
            project_id, recording_id, mapping_run_id
        )
        if not versions:
            raise ReviewRevisionValidationError(
                "the selected mapping run has no version graph"
            )
        branches = self._engine.mapping_version_service.list_branches(
            project_id, recording_id, mapping_run_id
        )
        selected = self._select_revision_version(versions, branches, version_id)
        source = self._revision_source_for_version(project_id, recording_id, selected)
        if source is None:
            raise ReviewRevisionValidationError(
                "the selected mapping version has no fixation/matching source"
            )
        branch = (
            self._engine.mapping_version_service.ensure_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            if create_branch
            else None
        )
        # The run's newest edit head is what a confirmation must be compared
        # against: ``ensure_edit_branch`` returns a fresh fork whose own head is
        # the parent, so it cannot detect that another session advanced the run.
        latest = self._select_revision_version(versions, branches, None)
        return selected, source, branch, latest

    def get_published_mapping(
        self,
        project_id: str,
        recording_id: str,
    ) -> PublishedMappingView | None:
        """Resolve the recording-level published mapping record, if any.

        A missing or unreadable record never fails a caller: consumers fall
        back to their own latest-run resolution instead.
        """
        service = getattr(self._engine, "mapping_version_service", None)
        reader = getattr(service, "get_published_mapping", None)
        if not callable(reader):
            return None
        try:
            pointer = reader(project_id, recording_id)
        except (ValueError, OSError, TypeError):
            return None
        if pointer is None:
            return None
        return PublishedMappingView(
            mapping_run_id=str(getattr(pointer, "mapping_run_id", "") or ""),
            version_id=str(getattr(pointer, "version_id", "") or ""),
            parent_version_id=getattr(pointer, "parent_version_id", None),
            review_session_id=getattr(pointer, "review_session_id", None),
            published_at_utc=getattr(pointer, "published_at_utc", None),
            analysis_source_id=str(
                getattr(pointer, "analysis_source_id", "original_scene")
                or "original_scene"
            ),
            analysis_source_kind=str(
                getattr(pointer, "analysis_source_kind", "original_scene")
                or "original_scene"
            ),
            total_fixation_count=int(getattr(pointer, "total_fixation_count", 0) or 0),
            confirmed_fixation_count=int(
                getattr(pointer, "confirmed_fixation_count", 0) or 0
            ),
            effective_fixation_count=int(
                getattr(pointer, "effective_fixation_count", 0) or 0
            ),
        )

    def commit_fixation_review(
        self,
        request: FixationReviewCommitRequest,
        progress=None,
        cancellation=None,
    ) -> FixationReviewCommitResult:
        """Stage one fixation confirmation without generating a version (L1)."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            selected, source, branch, latest = self._revision_commit_context(
                request.project_id,
                request.recording_id,
                request.mapping_run_id,
                str(request.parent_version_id or "").strip() or None,
                request.operator,
            )
            expected_head = str(request.expected_branch_head_id or "").strip()
            if expected_head and latest.version_id != expected_head:
                raise UserError(
                    code="REVIEW_FIXATION_COMMIT_CONFLICT",
                    title="Review head 已变化",
                    message=(
                        "当前 head 已不再是确认时的版本，请刷新后重新确认该 fixation。"
                    ),
                    retryable=True,
                )
            commit = self._review_revisions.commit_fixation_review(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                fixation_id=request.fixation_id,
                operation=request.operation,
                target_aoi_id=(
                    str(request.target_aoi_id).strip()
                    if request.target_aoi_id is not None
                    else None
                ),
                reason=request.reason or "",
                operator=request.operator,
                idempotency_key=request.idempotency_key or None,
                progress=progress,
                cancellation=cancellation,
            )
            fixation = commit.fixation
            # L1 stages a draft and never writes a version: an empty
            # ``version_id`` keeps the page from switching to a new head.
            return FixationReviewCommitResult(
                request_id=request.idempotency_key or commit.draft_id or fixation.fixation_id,
                fixation_id=fixation.fixation_id,
                version_id=commit.version_id,
                parent_version_id=commit.parent_version_id,
                effective_aoi_id=fixation.effective_aoi_id,
                effective_decision=fixation.effective_decision,
                decision_source=fixation.decision_source,
                commit_status="DUPLICATE" if commit.duplicate else "STAGED",
                message=(
                    "该确认已提交过，返回既有暂存结果。"
                    if commit.duplicate
                    else "已记录人工确认（尚未生成版本）；"
                    "点击确认 review 完成后统一生成一个新版本。"
                ),
            )
        except UserError:
            raise
        except ReviewRevisionConflict as error:
            raise UserError(
                code="REVIEW_FIXATION_COMMIT_CONFLICT",
                title="Review head 已变化",
                message=str(error) or "当前 head 已变化，请刷新后重新确认。",
                retryable=True,
            ) from error
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATION_COMMIT_FAILED",
                title="无法保存 fixation 修订",
                message=str(error),
                retryable=False,
            ) from error

    def get_review_session_summary(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        analysis_source_id: str = "original_scene",
        version_id: str | None = None,
    ) -> ReviewSessionSummaryView:
        """Return Review progress for the operation settlement area."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            selected, source, _branch, _latest = self._revision_commit_context(
                project_id,
                recording_id,
                mapping_run_id,
                version_id,
                None,
                create_branch=False,
            )
            summary = self._review_revisions.get_review_session_summary(
                source, version_id=selected.version_id
            )
            return ReviewSessionSummaryView(
                mapping_run_id=mapping_run_id,
                analysis_source_id=str(
                    analysis_source_id or "original_scene"
                ),
                head_version_id=summary.head_version_id,
                published_version_id=summary.published_version_id,
                review_session_id=summary.review_session_id,
                published_at_utc=summary.published_at_utc,
                total_fixations=summary.total_fixations,
                confirmed_fixations=summary.confirmed_fixations,
                unreviewed_fixations=summary.unreviewed_fixations,
                pending_draft_count=summary.pending_draft_count,
                staged_fixation_count=summary.staged_fixation_count,
                can_publish=summary.can_publish,
                blocking_reason=summary.blocking_reason,
            )
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_SESSION_SUMMARY_FAILED",
                title="无法读取 Review 进度",
                message=str(error),
                retryable=True,
            ) from error

    def publish_review_session(
        self,
        request: PublishReviewSessionRequest,
    ) -> PublishReviewSessionResult:
        """Publish the reviewed head as this recording's mapping record."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title="Review revision unavailable",
                message="The versioned Review service is not available in this engine.",
                retryable=False,
            )
        try:
            selected, source, branch, _latest = self._revision_commit_context(
                request.project_id,
                request.recording_id,
                request.mapping_run_id,
                str(request.head_version_id or "").strip() or None,
                request.operator,
            )
            version, pointer, summary, duplicate = (
                self._review_revisions.publish_review_session(
                    source,
                    branch_id=branch.branch_id,
                    head_version_id=selected.version_id,
                    review_session_id=request.review_session_id,
                    accept_auto_for_unreviewed=request.accept_auto_for_unreviewed,
                    operator=request.operator,
                )
            )
            pointer_path = self._engine.mapping_version_service.published_mapping_path(
                request.project_id, request.recording_id
            )
            return PublishReviewSessionResult(
                request_id=request.idempotency_key or pointer.version_id,
                published_version_id=pointer.version_id,
                parent_version_id=pointer.parent_version_id,
                review_session_id=pointer.review_session_id,
                pointer_path=str(pointer_path),
                published_at_utc=pointer.published_at_utc,
                total_fixation_count=pointer.total_fixation_count,
                confirmed_fixation_count=pointer.confirmed_fixation_count,
                status="DUPLICATE" if duplicate else "PUBLISHED",
                message=(
                    "该版本已是当前已发布的 mapping 记录。"
                    if duplicate
                    else "已发布为新的 mapping 记录；Epoch、统计与默认载入将使用该版本。"
                ),
            )
        except UserError:
            raise
        except ReviewRevisionConflict as error:
            raise UserError(
                code="REVIEW_PUBLISH_CONFLICT",
                title="发布冲突",
                message=str(error) or "当前 head 已变化，请刷新后重新发布。",
                retryable=True,
            ) from error
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_PUBLISH_BLOCKED",
                title="无法发布 review 结果",
                message=str(error),
                retryable=False,
            ) from error
