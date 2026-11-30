"""Native and vendor event reads, their caches, and frame-time lookups.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from bisect import bisect_left
from pathlib import Path
import threading
from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import GetEventTimelineWindowRequest, GetGazePageRequest, ListEventRunsRequest
from headgaze_v01.api.errors import HeadGazeError
from hmet_analyzer.application.dto.review import EventItemView
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class NativeEventsMixin:
    """Native and vendor event reads, their caches, and frame-time lookups."""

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
        recording_path = getattr(self._engine, "recording_path", None)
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
            HeadGazeEngine.read_native_vendor_event_groups(gaze_path)
            if gaze_path is not None
            else None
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
            groups = HeadGazeEngine.group_vendor_event_rows(vendor_types, vendor_numbers)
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
            frame_path = self._engine.ensure_frame_index(
                project_id, recording_id
            )
            rows = HeadGazeEngine.read_review_frame_index_rows(frame_path)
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
