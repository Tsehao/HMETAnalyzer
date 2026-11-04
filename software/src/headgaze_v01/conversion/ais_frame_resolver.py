from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional

import numpy as np

from headgaze_v01.conversion.frame_mapper import (
    FrameTimeline,
    map_gaze_timestamps_to_frames,
)
from headgaze_v01.conversion.gaze_field_reader import NormalizedGazeSample
from headgaze_v01.domain.enums import FrameMappingMethod


@dataclass(frozen=True)
class _SceneFrame:
    segment_id: str
    scene_frame_id: Optional[int]
    scene_timestamp_ns: Optional[int]
    video_frame_index: Optional[int]
    writable: bool


class AisFrameResolver:
    """Resolve AIS gaze rows to the recorder's original scene-frame links.

    ``samples.csv`` links take priority when their target can be validated
    against ``scene_frames.csv`` and the canonical video timeline. New exports
    identify samples by gaze_timestamp_ns + sample_id; historical exports use
    eye_timestamp_ns + sample_id. nearest_eye_timestamp_ns is not a gaze-time
    identity. Otherwise, the SDK scene identity must resolve uniquely within
    its segment. Eye-clock interval mapping is reserved for rows with no SDK
    scene identity at all.
    """

    def __init__(self, source_dir: Path, timeline: FrameTimeline) -> None:
        self._scene_frames_present = (source_dir / "scene_frames.csv").is_file()
        self._samples_by_key: dict[tuple[str, int], list[dict[str, str]]] = {}
        self._frames_by_index: dict[int, list[_SceneFrame]] = {}
        self._frames_by_segment_id: dict[tuple[str, int], list[_SceneFrame]] = {}
        self._frames_by_segment_timestamp: dict[tuple[str, int], list[_SceneFrame]] = {}
        self._timeline_by_index: dict[int, Optional[tuple[int, int]]] = {}
        self.unmapped_reasons: dict[str, int] = {}
        for position, raw_index in enumerate(timeline.frame_indices):
            frame_index = int(raw_index)
            if frame_index in self._timeline_by_index:
                self._timeline_by_index[frame_index] = None
            else:
                self._timeline_by_index[frame_index] = (
                    position,
                    int(timeline.timestamps_ms[position]),
                )

        if self._scene_frames_present:
            with (source_dir / "scene_frames.csv").open(
                "r", encoding="utf-8-sig", newline=""
            ) as fh:
                for row in csv.DictReader(fh):
                    segment_id = (row.get("segment_id") or "").strip()
                    frame = _SceneFrame(
                        segment_id=segment_id,
                        scene_frame_id=_int(row.get("scene_frame_id")),
                        scene_timestamp_ns=_int(row.get("scene_timestamp_ns")),
                        video_frame_index=_int(row.get("video_frame_index")),
                        writable=(
                            _source_status_group(
                                row, "video_written", "written"
                            )
                            and _source_status_group(
                                row, "write_ok", "video_available"
                            )
                        ),
                    )
                    if frame.video_frame_index is not None:
                        self._frames_by_index.setdefault(
                            frame.video_frame_index, []
                        ).append(frame)
                    if segment_id and frame.scene_frame_id is not None:
                        self._frames_by_segment_id.setdefault(
                            (segment_id, frame.scene_frame_id), []
                        ).append(frame)
                    if segment_id and frame.scene_timestamp_ns is not None:
                        self._frames_by_segment_timestamp.setdefault(
                            (segment_id, frame.scene_timestamp_ns), []
                        ).append(frame)

        samples_path = source_dir / "samples.csv"
        if samples_path.is_file():
            with samples_path.open("r", encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    segment_id = (row.get("segment_id") or "").strip()
                    sample_id = _int(row.get("sample_id"))
                    if segment_id and sample_id is not None:
                        self._samples_by_key.setdefault(
                            (segment_id, sample_id), []
                        ).append(row)

    def resolve(
        self,
        samples: list[NormalizedGazeSample],
        eye_timestamps_ms: np.ndarray,
        timeline: FrameTimeline,
    ) -> tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]:
        """Return canonical frame columns with AIS recorder provenance."""
        mapped = list(
            map_gaze_timestamps_to_frames(eye_timestamps_ms, timeline)
        )
        indices, timestamps, times_us, methods, residuals = mapped

        for i, sample in enumerate(samples):
            if sample.scene_identity_invalid:
                self._mark_unmapped(
                    "invalid_sdk_scene_identity", i, indices, timestamps, times_us, methods, residuals
                )
                continue

            sample_key = (
                (sample.source_segment_id, sample.source_sample_id)
                if sample.source_segment_id is not None
                and sample.source_sample_id is not None
                else None
            )
            links = self._samples_by_key.get(sample_key, []) if sample_key else []

            # A duplicate recorder key is ambiguous even when the duplicate
            # rows happen to carry the same target.
            if len(links) > 1:
                self._mark_unmapped(
                    "duplicate_sample_link", i, indices, timestamps, times_us, methods, residuals
                )
                continue
            if links:
                link = links[0]
                frame_index_raw = link.get("scene_video_frame_index")
                frame_index = _int(frame_index_raw)
                found = _flag_or_none(
                    link.get("scene_frame_found")
                    if "scene_frame_found" in link
                    else link.get("scene_valid")
                )
                has_link_status = bool((link.get("scene_link_method") or "").strip())
                if frame_index is not None or bool((frame_index_raw or "").strip()) or found is not None or has_link_status:
                    if not _explicit_sample_identity_matches(link, sample):
                        self._mark_unmapped(
                            "explicit_sample_identity_conflict", i, indices, timestamps, times_us, methods, residuals
                        )
                        continue
                    if frame_index is None or found is False:
                        self._mark_unmapped(
                            "invalid_explicit_sample_link", i, indices, timestamps, times_us, methods, residuals
                        )
                        continue
                    frame = self._validated_frame_index(frame_index, sample.source_segment_id)
                    if frame is None:
                        self._mark_unmapped(
                            "explicit_target_unresolved", i, indices, timestamps, times_us, methods, residuals
                        )
                        continue
                    link_method = (link.get("scene_link_method") or "").strip()
                    methods[i] = link_method or "recorder_sample_link_unverified"
                    try:
                        indices[i], timestamps[i], times_us[i] = self._canonical_frame(
                            frame, timeline
                        )
                    except ValueError:
                        self._mark_unmapped(
                            "canonical_timeline_conflict", i, indices, timestamps, times_us, methods, residuals
                        )
                        continue
                    delta_ns = _int(link.get("scene_link_delta_ns"))
                    if delta_ns is None and sample.scene_timestamp_ns_sdk is not None and frame.scene_timestamp_ns is not None:
                        delta_ns = sample.scene_timestamp_ns_sdk - frame.scene_timestamp_ns
                    residuals[i] = delta_ns // 1000 if delta_ns is not None else None
                    continue

            has_sdk_id = sample.scene_frame_id_sdk is not None
            has_sdk_timestamp = sample.scene_timestamp_ns_sdk is not None
            if has_sdk_id or has_sdk_timestamp:
                frame, method = self._resolve_sdk_identity(sample)
                if (
                    frame is None
                    or frame.video_frame_index is None
                    or self._validated_frame_index(
                        frame.video_frame_index, sample.source_segment_id
                    ) != frame
                ):
                    self._mark_unmapped(
                        "sdk_identity_unresolved", i, indices, timestamps, times_us, methods, residuals
                    )
                    continue
                try:
                    indices[i], timestamps[i], times_us[i] = self._canonical_frame(
                        frame, timeline
                    )
                except ValueError:
                    self._mark_unmapped(
                        "canonical_timeline_conflict", i, indices, timestamps, times_us, methods, residuals
                    )
                    continue
                methods[i] = method
                residuals[i] = (
                    0
                    if has_sdk_timestamp
                    and frame.scene_timestamp_ns == sample.scene_timestamp_ns_sdk
                    else None
                )
                continue

            # A row with a missing scene identity may use the legacy clock
            # interval mapping, explicitly labeled as a fallback. When source
            # frame status exists, the fallback candidate must be writable.
            if indices[i] is None:
                continue
            frame_index = int(indices[i])
            if self._scene_frames_present:
                if not sample.source_segment_id:
                    self._mark_unmapped(
                        "fallback_segment_unresolved", i, indices, timestamps, times_us, methods, residuals
                    )
                    continue
                frame = self._validated_frame_index(frame_index, sample.source_segment_id)
                if frame is None:
                    self._mark_unmapped(
                        "fallback_target_unresolved", i, indices, timestamps, times_us, methods, residuals
                    )
                    continue
            methods[i] = FrameMappingMethod.AIS_TIMESTAMP_FALLBACK.value

        return indices, timestamps, times_us, methods, residuals

    def _resolve_sdk_identity(
        self, sample: NormalizedGazeSample
    ) -> tuple[Optional[_SceneFrame], str]:
        segment_id = sample.source_segment_id
        if not segment_id:
            return None, "unmapped"

        id_frames: Optional[list[_SceneFrame]] = None
        timestamp_frames: Optional[list[_SceneFrame]] = None
        if sample.scene_frame_id_sdk is not None:
            id_frames = self._frames_by_segment_id.get(
                (segment_id, sample.scene_frame_id_sdk), []
            )
        if sample.scene_timestamp_ns_sdk is not None:
            timestamp_frames = self._frames_by_segment_timestamp.get(
                (segment_id, sample.scene_timestamp_ns_sdk), []
            )

        if id_frames is not None and timestamp_frames is not None:
            matches = [frame for frame in id_frames if frame in timestamp_frames]
            if len(matches) != 1:
                return None, "unmapped"
            return (matches[0], "sdk_scene_frame_identity")
        candidates = id_frames if id_frames is not None else timestamp_frames
        if candidates is None or len(candidates) != 1:
            return None, "unmapped"
        method = (
            "sdk_scene_frame_id"
            if id_frames is not None
            else "sdk_scene_timestamp_exact"
        )
        return candidates[0], method

    def _validated_frame_index(
        self, frame_index: int, expected_segment: Optional[str]
    ) -> Optional[_SceneFrame]:
        frames = self._frames_by_index.get(frame_index, [])
        if len(frames) != 1:
            return None
        frame = frames[0]
        if not frame.writable:
            return None
        if expected_segment is not None and frame.segment_id != expected_segment:
            return None
        return frame

    def _mark_unmapped(
        self,
        reason: str,
        i: int,
        indices: np.ndarray,
        timestamps: np.ndarray,
        times_us: np.ndarray,
        methods: np.ndarray,
        residuals: np.ndarray,
    ) -> None:
        self.unmapped_reasons[reason] = self.unmapped_reasons.get(reason, 0) + 1
        _clear_mapping(i, indices, timestamps, times_us, methods, residuals)

    def _canonical_frame(
        self, frame: _SceneFrame, timeline: FrameTimeline
    ) -> tuple[int, int, int]:
        frame_index = frame.video_frame_index
        assert frame_index is not None
        timeline_entry = self._timeline_by_index.get(frame_index)
        if timeline_entry is None:
            raise ValueError(f"AIS video frame index {frame_index} is not unique in timeline")
        _position, timestamp_ms = timeline_entry
        if (
            frame.scene_timestamp_ns is not None
            and frame.scene_timestamp_ns // 1_000_000 != timestamp_ms
        ):
            raise ValueError(
                f"AIS scene frame {frame_index} timestamp conflicts with canonical timeline"
            )
        time_us = (timestamp_ms - timeline.scene_frame_0_ms) * 1000
        return frame_index, timestamp_ms, time_us


def _clear_mapping(
    i: int,
    indices: np.ndarray,
    timestamps: np.ndarray,
    times_us: np.ndarray,
    methods: np.ndarray,
    residuals: np.ndarray,
) -> None:
    indices[i] = None
    timestamps[i] = None
    times_us[i] = None
    methods[i] = "unmapped"
    residuals[i] = None


def _int(value: Optional[str]) -> Optional[int]:
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        # Accept CSV writers that render integral numbers as ``123.0`` while
        # avoiding float conversion of nanosecond timestamps.
        match = re.fullmatch(r"([+-]?\d+)\.0+", text)
        return int(match.group(1)) if match else None


def _flag_or_none(value: Optional[str]) -> Optional[bool]:
    if value is None or not value.strip():
        return None
    return value.strip().lower() in {"1", "1.0", "true", "yes", "y"}


def _source_status_group(
    row: dict[str, str], *columns: str
) -> bool:
    present = [column for column in columns if column in row]
    if not present:
        return True
    return all(_flag_or_none(row.get(column)) is True for column in present)


def _explicit_sample_identity_matches(
    link: dict[str, str], sample: NormalizedGazeSample
) -> bool:
    """Guard recorder key collisions without rejecting nearest-frame links."""
    timestamp_column = (
        "gaze_timestamp_ns"
        if "gaze_timestamp_ns" in link
        else "eye_timestamp_ns"
        if "eye_timestamp_ns" in link
        else None
    )
    if timestamp_column is not None:
        if _int(link.get(timestamp_column)) != sample.occurrence_key:
            return False

    identity_fields = (
        ("scene_frame_id_sdk", sample.scene_frame_id_sdk),
        ("scene_timestamp_ns_sdk", sample.scene_timestamp_ns_sdk),
    )
    for column, gaze_value in identity_fields:
        raw_value = link.get(column)
        if gaze_value is not None and raw_value is not None and raw_value.strip():
            if _int(raw_value) != gaze_value:
                return False
    return True
