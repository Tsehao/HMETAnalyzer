"""Source-pinned run-scoped P0 context loading for stable AOI Mapping V3.

The loader receives fixation/gaze rows and a resolved video from the caller;
it never discovers test fixtures or substitutes another recording. One OpenCV
capture is reused across fixation intervals, while frames are retained only
for the fixation currently being processed.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

import cv2
import numpy as np


V3_WORKING_MAX_SIDE_PX = 960
V3_MAX_SEQUENTIAL_GAP_FRAMES = 120


class WeightedMappingV3ContextFailure(RuntimeError):
    """Structured P0 input or video decoding failure."""

    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "details": dict(self.details)}


@dataclass(frozen=True, slots=True)
class WeightedMappingV3FixationContext:
    """P0 context with the same frame/gaze coordinates as the V3 reference."""

    fixation_id: str
    short_id: str
    frame_start: int
    frame_end: int
    frame_indices: tuple[int, ...]
    frames: Mapping[int, np.ndarray]
    gaze_by_frame: Mapping[int, tuple[float, float]]
    source_width: int
    source_height: int
    working_width: int
    working_height: int
    working_gaze_by_frame: Mapping[int, tuple[float, float]]

    @property
    def source_gaze_by_frame(self) -> Mapping[int, tuple[float, float]]:
        return self.gaze_by_frame

    @property
    def duration_frames(self) -> int:
        return self.frame_end - self.frame_start + 1


def _short_fixation_id(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    match = re.search(r"(\d+)$", raw)
    if match:
        return match.group(1).zfill(6)
    return raw.split(":")[-1]


def _normalize_gaze_map(
    value: object,
    *,
    fixation_id: str,
    frame_start: int,
    frame_end: int,
) -> dict[int, tuple[float, float]]:
    if not isinstance(value, Mapping):
        raise WeightedMappingV3ContextFailure(
            "FIXATION_GAZE_UNAVAILABLE",
            f"Fixation {fixation_id} has no source-pinned per-frame gaze mapping.",
            details={"fixation_id": fixation_id},
        )
    normalized: dict[int, tuple[float, float]] = {}
    for raw_index, point in value.items():
        try:
            index = int(raw_index)
            if not isinstance(point, (tuple, list, np.ndarray)) or len(point) != 2:
                raise ValueError("gaze point must contain x and y")
            x, y = float(point[0]), float(point[1])
        except (TypeError, ValueError, OverflowError) as exc:
            raise WeightedMappingV3ContextFailure(
                "FIXATION_GAZE_INVALID",
                f"Fixation {fixation_id} has an invalid gaze point for frame {raw_index!r}.",
                details={"fixation_id": fixation_id, "frame_index": str(raw_index)},
            ) from exc
        if not math.isfinite(x) or not math.isfinite(y):
            raise WeightedMappingV3ContextFailure(
                "FIXATION_GAZE_INVALID",
                f"Fixation {fixation_id} has non-finite gaze coordinates for frame {index}.",
                details={"fixation_id": fixation_id, "frame_index": index},
            )
        normalized[index] = (x, y)

    missing = [index for index in range(frame_start, frame_end + 1) if index not in normalized]
    if missing:
        raise WeightedMappingV3ContextFailure(
            "FIXATION_GAZE_FRAME_MISSING",
            f"Fixation {fixation_id} is missing gaze samples for {len(missing)} frame(s).",
            details={"fixation_id": fixation_id, "missing_frame_indices": missing},
        )
    return {index: normalized[index] for index in range(frame_start, frame_end + 1)}


class WeightedMappingV3ContextLoader:
    """One-video-reader loader that preserves stable V3 P0 seek semantics."""

    def __init__(
        self,
        video_path: str | Path,
        fixation_items: Sequence[Mapping[str, Any]],
        *,
        selected_fixation_ids: Sequence[str | int] | None = None,
        expected_source_size: tuple[int, int] | None = None,
        working_max_side_px: int = V3_WORKING_MAX_SIDE_PX,
        max_sequential_gap_frames: int = V3_MAX_SEQUENTIAL_GAP_FRAMES,
    ) -> None:
        self.video_path = Path(video_path).expanduser().resolve()
        self.working_max_side_px = int(working_max_side_px)
        self.max_sequential_gap_frames = max(0, int(max_sequential_gap_frames))
        if self.working_max_side_px < 1:
            raise ValueError("working_max_side_px must be positive")
        if not self.video_path.is_file():
            raise WeightedMappingV3ContextFailure(
                "SOURCE_VIDEO_MISSING",
                f"Resolved V3 source video is missing: {self.video_path}",
                details={"video_path": str(self.video_path)},
            )

        requested_order: list[str] | None = None
        selected_raw: set[str] | None = None
        selected_short: set[str] | None = None
        if selected_fixation_ids is not None:
            requested_order = [str(value).strip() for value in selected_fixation_ids]
            if not requested_order or any(not value for value in requested_order):
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_SCOPE_INVALID", "Selected fixation IDs must not be empty."
                )
            if any(not _short_fixation_id(value) for value in requested_order):
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_SCOPE_INVALID", "Selected fixation IDs must have a stable short ID."
                )
            # Match the stable loader: duplicate short IDs represent one requested
            # fixation, while the first occurrence determines processing order.
            requested_order = list(dict.fromkeys(requested_order))
            selected_raw = set(requested_order)
            selected_short = {_short_fixation_id(value) for value in requested_order}

        by_short_id: dict[str, dict[str, Any]] = {}
        ordered: list[dict[str, Any]] = []
        for row in fixation_items:
            full_id = str(
                row.get("fixation_id") or row.get("event_id") or row.get("id") or ""
            ).strip()
            short_id = str(row.get("short_id") or _short_fixation_id(full_id)).strip()
            if not full_id or not short_id:
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_ID_INVALID", "A source fixation row has no stable fixation ID."
                )
            try:
                frame_start = int(row.get("frame_start", row.get("start_frame")))
                frame_end = int(row.get("frame_end", row.get("end_frame")))
            except (TypeError, ValueError, OverflowError) as exc:
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_FRAME_RANGE_INVALID",
                    f"Fixation {full_id} has an invalid inclusive frame range.",
                    details={"fixation_id": full_id},
                ) from exc
            if frame_start < 0 or frame_end < frame_start:
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_FRAME_RANGE_INVALID",
                    f"Fixation {full_id} has an invalid inclusive frame range {frame_start}..{frame_end}.",
                    details={"fixation_id": full_id, "frame_start": frame_start, "frame_end": frame_end},
                )
            if selected_raw is not None and short_id not in selected_short and full_id not in selected_raw:
                continue
            if short_id in by_short_id:
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_ID_AMBIGUOUS",
                    f"Multiple source fixations share short ID {short_id}.",
                    details={"short_id": short_id},
                )
            gaze = _normalize_gaze_map(
                row.get("gaze_by_frame"),
                fixation_id=full_id,
                frame_start=frame_start,
                frame_end=frame_end,
            )
            item = {
                "fixation_id": full_id,
                "short_id": short_id,
                "frame_start": frame_start,
                "frame_end": frame_end,
                "gaze_by_frame": gaze,
            }
            by_short_id[short_id] = item
            ordered.append(item)

        if selected_raw is not None and requested_order is not None:
            resolved_order: list[dict[str, Any]] = []
            seen_short_ids: set[str] = set()
            missing_ids: list[str] = []
            for requested_id in requested_order:
                item = by_short_id.get(_short_fixation_id(requested_id))
                if item is None:
                    item = next(
                        (row for row in ordered if row["fixation_id"] == requested_id),
                        None,
                    )
                if item is None:
                    missing_ids.append(requested_id)
                elif item["short_id"] not in seen_short_ids:
                    resolved_order.append(item)
                    seen_short_ids.add(item["short_id"])
            if missing_ids:
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_NOT_FOUND",
                    "One or more requested fixation IDs are absent from the resolved source.",
                    details={"missing_fixation_ids": missing_ids},
                )
            # Preserve the caller's fixation order, as the stable batch runner
            # loops over its supplied IDs and exposes that order in its outputs.
            ordered = resolved_order
        if not ordered:
            raise WeightedMappingV3ContextFailure(
                "FIXATION_SCOPE_EMPTY", "No source fixations remain in the requested V3 scope."
            )

        self.fixations = tuple(ordered)
        self._fixation_by_short_id = by_short_id
        self._requested_frame_indices = {
            frame
            for item in ordered
            for frame in range(item["frame_start"], item["frame_end"] + 1)
        }
        self._capture: cv2.VideoCapture | None = None
        self._next_decode_frame: int | None = None
        self._source_size: tuple[int, int] | None = None
        self._working_size: tuple[int, int] | None = None
        self._total_frames = 0
        self._expected_source_size = expected_source_size
        self._counters = {
            # These source artifacts are resolved and loaded by the service,
            # outside this video reader. Do not report assumed reads here.
            "source_initialization_count": 0,
            "manifest_load_count": 0,
            "fixations_csv_load_count": 0,
            "gaze_parquet_read_count": 0,
            "capture_open_count": 0,
            "seek_count": 0,
            "decoded_frame_count": 0,
            "requested_frame_count": 0,
            "skipped_gap_frame_count": 0,
        }
        self.last_fixation_diagnostics: dict[str, Any] = {}

    @property
    def source_size(self) -> tuple[int, int]:
        self._open_capture()
        assert self._source_size is not None
        return self._source_size

    @property
    def total_frames(self) -> int:
        self._open_capture()
        return self._total_frames

    def _open_capture(self) -> cv2.VideoCapture:
        if self._capture is not None:
            return self._capture
        capture = cv2.VideoCapture(str(self.video_path))
        self._counters["capture_open_count"] += 1
        if not capture.isOpened():
            capture.release()
            raise WeightedMappingV3ContextFailure(
                "SOURCE_VIDEO_UNREADABLE",
                f"Could not open the resolved V3 source video: {self.video_path}",
                details={"video_path": str(self.video_path)},
            )
        source_width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        source_height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if source_width < 1 or source_height < 1 or total_frames < 1:
            capture.release()
            raise WeightedMappingV3ContextFailure(
                "SOURCE_VIDEO_METADATA_INVALID",
                f"The resolved V3 source video has invalid dimensions or frame count: {self.video_path}",
                details={
                    "video_path": str(self.video_path),
                    "width": source_width,
                    "height": source_height,
                    "total_frames": total_frames,
                },
            )
        actual_source_size = (source_width, source_height)
        if self._expected_source_size is not None and tuple(self._expected_source_size) != actual_source_size:
            capture.release()
            raise WeightedMappingV3ContextFailure(
                "SOURCE_VIDEO_DIMENSION_MISMATCH",
                "The resolved video dimensions do not match the selected analysis-source metadata.",
                details={
                    "expected_source_size": list(self._expected_source_size),
                    "actual_source_size": list(actual_source_size),
                },
            )
        scale = min(
            1.0,
            self.working_max_side_px / max(source_width, source_height),
        )
        working_width = max(1, int(round(source_width * scale)))
        working_height = max(1, int(round(source_height * scale)))
        for index in self._requested_frame_indices:
            if index >= total_frames:
                capture.release()
                raise WeightedMappingV3ContextFailure(
                    "FIXATION_FRAME_OUT_OF_RANGE",
                    f"Requested fixation frame {index} exceeds the resolved source video.",
                    details={"frame_index": index, "total_frames": total_frames},
                )
        self._capture = capture
        self._source_size = actual_source_size
        self._working_size = (working_width, working_height)
        self._total_frames = total_frames
        return capture

    def _read_decoded_frame(self, frame_index: int) -> np.ndarray:
        assert self._capture is not None
        ok, bgr = self._capture.read()
        if not ok or bgr is None:
            raise WeightedMappingV3ContextFailure(
                "SOURCE_FRAME_DECODE_FAILED",
                f"Could not decode source frame {frame_index} from {self.video_path}.",
                details={"video_path": str(self.video_path), "frame_index": frame_index},
            )
        self._next_decode_frame = frame_index + 1
        self._counters["decoded_frame_count"] += 1
        self._counters["requested_frame_count"] += 1
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

    def _grab_gap_frame(self, frame_index: int) -> None:
        """Advance past a frame that is not requested without converting its pixels.

        ``grab()`` demuxes and decodes the next frame but skips the BGR
        retrieval copy that ``read()`` performs; the pixels are discarded.
        """
        assert self._capture is not None
        if not self._capture.grab():
            raise WeightedMappingV3ContextFailure(
                "SOURCE_FRAME_DECODE_FAILED",
                f"Could not decode source frame {frame_index} from {self.video_path}.",
                details={"video_path": str(self.video_path), "frame_index": frame_index},
            )
        self._next_decode_frame = frame_index + 1
        self._counters["decoded_frame_count"] += 1
        self._counters["skipped_gap_frame_count"] += 1

    def _load_frames(self, frame_indices: Sequence[int]) -> dict[int, np.ndarray]:
        capture = self._open_capture()
        del capture  # reader state lives on self._capture
        assert self._working_size is not None
        frames: dict[int, np.ndarray] = {}
        for raw_index in frame_indices:
            frame_index = int(raw_index)
            should_seek = self._next_decode_frame is None or frame_index < self._next_decode_frame
            if self._next_decode_frame is not None and frame_index > self._next_decode_frame:
                gap = frame_index - self._next_decode_frame
                if gap > self.max_sequential_gap_frames:
                    should_seek = True
            if should_seek:
                assert self._capture is not None
                self._capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
                self._next_decode_frame = frame_index
                self._counters["seek_count"] += 1
            while self._next_decode_frame is not None and self._next_decode_frame < frame_index:
                skipped_index = self._next_decode_frame
                self._grab_gap_frame(skipped_index)
            rgb = self._read_decoded_frame(frame_index)
            working_width, working_height = self._working_size
            frames[frame_index] = cv2.resize(
                rgb, (working_width, working_height), interpolation=cv2.INTER_AREA
            )
        return frames

    def build_fixation_context(self, fixation_id: str | int) -> WeightedMappingV3FixationContext:
        short_id = _short_fixation_id(fixation_id)
        item = self._fixation_by_short_id.get(short_id)
        if item is None:
            # Full event IDs may have a nonnumeric short component. Keep an
            # exact-match path for those IDs while numeric UI IDs use six digits.
            item = next(
                (row for row in self.fixations if row["fixation_id"] == str(fixation_id)),
                None,
            )
        if item is None:
            raise WeightedMappingV3ContextFailure(
                "FIXATION_NOT_FOUND",
                f"Fixation {fixation_id!r} is outside the initialized source scope.",
                details={"fixation_id": str(fixation_id)},
            )

        before = dict(self._counters)
        frame_start = int(item["frame_start"])
        frame_end = int(item["frame_end"])
        frame_indices = tuple(range(frame_start, frame_end + 1))
        source_gaze = {index: item["gaze_by_frame"][index] for index in frame_indices}
        frames = self._load_frames(frame_indices)
        assert self._source_size is not None and self._working_size is not None
        source_width, source_height = self._source_size
        working_width, working_height = self._working_size
        scale_x = working_width / max(1, source_width)
        scale_y = working_height / max(1, source_height)
        working_gaze = {
            index: (
                float(np.clip(point[0] * scale_x, 0.0, max(0.0, working_width - 1.0))),
                float(np.clip(point[1] * scale_y, 0.0, max(0.0, working_height - 1.0))),
            )
            for index, point in source_gaze.items()
        }
        self.last_fixation_diagnostics = {
            "reuse_enabled": True,
            "fixation_id": item["short_id"],
            "requested_frame_count": len(frame_indices),
            "cumulative": dict(self._counters),
            "this_fixation": {
                key: self._counters[key] - before.get(key, 0)
                for key in self._counters
            },
            "max_sequential_gap_frames": self.max_sequential_gap_frames,
        }
        return WeightedMappingV3FixationContext(
            fixation_id=item["fixation_id"],
            short_id=item["short_id"],
            frame_start=frame_start,
            frame_end=frame_end,
            frame_indices=frame_indices,
            frames=frames,
            gaze_by_frame=source_gaze,
            source_width=source_width,
            source_height=source_height,
            working_width=working_width,
            working_height=working_height,
            working_gaze_by_frame=working_gaze,
        )

    def close(self) -> None:
        capture = self._capture
        self._capture = None
        if capture is not None:
            capture.release()

    def __enter__(self) -> "WeightedMappingV3ContextLoader":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()


__all__ = [
    "V3_MAX_SEQUENTIAL_GAP_FRAMES",
    "V3_WORKING_MAX_SIDE_PX",
    "WeightedMappingV3ContextFailure",
    "WeightedMappingV3ContextLoader",
    "WeightedMappingV3FixationContext",
]
