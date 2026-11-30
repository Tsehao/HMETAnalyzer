"""Gaze batch and window reads with their bounded caches and per-key locks.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

import threading
from headgaze_v01.api.contracts import GetGazePageRequest, GetGazeWindowPageRequest
from headgaze_v01.api.errors import HeadGazeError
from hmet_analyzer.application.dto.review import GazeSampleView
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class GazeAccessMixin:
    """Gaze batch and window reads with their bounded caches and per-key locks."""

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
                raise ValueError(QCoreApplication.translate("GazeAccessMixin", "end_us must be greater than or equal to start_us"))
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
                            QCoreApplication.translate("GazeAccessMixin", "gaze playback window exceeded the bounded {MAX_GAZE_WINDOW_SAMPLES:,}-sample limit").format(MAX_GAZE_WINDOW_SAMPLES=self.MAX_GAZE_WINDOW_SAMPLES)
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
                        QCoreApplication.translate("GazeAccessMixin", "V01 gaze time-window pagination did not advance")
                    )
                offset = next_offset
            return samples
        except HeadGazeError as error:
            raise map_v01_error(error) from error
