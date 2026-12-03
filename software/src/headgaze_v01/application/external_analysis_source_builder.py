"""Build an immutable, action-camera analysis source from one pinned Sync run.

The legacy ``ActionDatasetMaterializer`` predates the analysis-source catalog
and intentionally remains available for old fixation-only views.  This module
is the formal save path.  It has deliberately small responsibilities:

* pin the parent source, alignment snapshot, transfer directory and EVT run;
* map scene time to action time/frame through the transfer's frame sync map
  (the affine alpha/beta only for alignments without one), with the actual
  action PTS table;
* copy the canonical gaze schema and retain scene values as audit columns;
* project existing event IDs and sample membership without re-clustering; and
* publish only after staging and validation, with a final READY marker.

No input under ``recordings/<id>/source`` or an existing event run is ever
written by this builder.
"""

from __future__ import annotations

import bisect
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any, Iterable, Mapping, NamedTuple

import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.application.event_input_resolution import (
    discover_event_run,
    load_event_run_tables,
)
from headgaze_v01.application.relative_media import create_relative_symlink
from headgaze_v01.application.sync_frame_map import (
    FrameSyncMap,
    FrameSyncMapError,
    load_frame_sync_map,
)
from headgaze_v01.events.vendor import build_vendor_event_tables
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.media_probe import (
    FrameCountPolicy,
    display_dimensions,
    probe_media_file,
    probe_video_frame_pts_us,
)
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


SCHEMA_VERSION = "analysis-source/v2"
BUILDER_VERSION = "external-analysis-source-builder/v2"  # v2: frames via the frame sync map


_LOGGER = logging.getLogger(__name__)


class ExternalSourceBlocked(RuntimeError):
    """Raised internally when a complete source cannot pass its release gate."""


@dataclass(frozen=True)
class _ResolvedEventInput:
    directory: Path
    events_table: pa.Table
    membership_table: pa.Table
    kind: str
    event_run_id: str | None
    source_id: str
    lineage: dict[str, Any]
    temporary: bool = False


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


# Bundle-relative path of the action video. In a published source this entry is
# a relative symlink to the original recording file, not a copy.
VIDEO_LINK_ARTIFACT = "video/action.mp4"
MEDIA_CACHE_DIRNAME = "media_cache"
_VIDEO_FINGERPRINT_CACHE_NAME = "video_sha256.json"
_VIDEO_FINGERPRINT_CACHE_LIMIT = 256
_FINGERPRINT_MEMO_LIMIT = 64
_fingerprint_memo: dict[str, str] = {}
_fingerprint_lock = threading.Lock()


def video_sha256_fingerprint(path: Path, cache_dir: Path | None = None) -> str:
    """Return the SHA-256 of the real file behind ``path``, hashing it at most once.

    The identity key is ``resolved_path|size|mtime_ns``. Results are memoised
    in process and, when ``cache_dir`` is given, persisted in
    ``cache_dir/video_sha256.json``. Cache I/O errors only cost a re-hash.
    Returns ``""`` when the file cannot be read.
    """
    try:
        resolved = Path(path).resolve(strict=True)
        stat = resolved.stat()
    except (OSError, RuntimeError):
        return ""
    if not resolved.is_file():
        return ""
    key = _fingerprint_key(resolved, stat)
    with _fingerprint_lock:
        memoised = _fingerprint_memo.get(key)
    if memoised:
        return memoised
    cache_file = (
        Path(cache_dir) / _VIDEO_FINGERPRINT_CACHE_NAME if cache_dir is not None else None
    )
    digest = _read_fingerprint_cache(cache_file, key) if cache_file is not None else ""
    if not digest:
        digest = _sha256(resolved)
        if not digest:
            return ""
        if cache_file is not None:
            _store_fingerprint_cache(cache_file, key, digest)
    _remember_fingerprint(key, digest)
    return digest


def _fingerprint_key(resolved: Path, stat: os.stat_result) -> str:
    return f"{resolved}|{int(stat.st_size)}|{int(stat.st_mtime_ns)}"


def _remember_fingerprint(key: str, digest: str) -> None:
    with _fingerprint_lock:
        _fingerprint_memo[key] = digest
        while len(_fingerprint_memo) > _FINGERPRINT_MEMO_LIMIT:
            _fingerprint_memo.pop(next(iter(_fingerprint_memo)))


def seed_video_fingerprint(path: Path, sha256: str, cache_dir: Path | None = None) -> bool:
    """Record an already-known SHA-256 for the file currently at ``path``.

    Used right after a hard link or copy is published: the bytes are known to
    equal the fingerprinted source, so consumers of the final path never hash
    the video again. Returns False (and records nothing) for invalid input.
    """
    if not _is_sha256_hex(sha256):
        return False
    try:
        resolved = Path(path).resolve(strict=True)
        stat = resolved.stat()
    except (OSError, RuntimeError):
        return False
    if not resolved.is_file():
        return False
    key = _fingerprint_key(resolved, stat)
    _remember_fingerprint(key, sha256)
    if cache_dir is not None:
        _store_fingerprint_cache(Path(cache_dir) / _VIDEO_FINGERPRINT_CACHE_NAME, key, sha256)
    return True


def _is_sha256_hex(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _read_fingerprint_cache(path: Path, key: str) -> str:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    value = payload.get(key) if isinstance(payload, dict) else None
    if isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value):
        return value
    return ""


def _store_fingerprint_cache(path: Path, key: str, digest: str) -> None:
    tmp_name: str | None = None
    try:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload[key] = digest
        while len(payload) > _VIDEO_FINGERPRINT_CACHE_LIMIT:
            payload.pop(next(iter(payload)))
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f"{path.name}.", suffix=".tmp"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError:
        pass
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


class VideoPublication(NamedTuple):
    """How the bundle's action video was published and why earlier modes failed."""

    storage_mode: str  # "relative_symlink" | "hardlink" | "copy"
    fallback_reason: str  # "" when the first choice worked


def _describe_failure(exc: BaseException) -> str:
    return (
        f"{type(exc).__name__}(errno={getattr(exc, 'errno', None)}, "
        f"winerror={getattr(exc, 'winerror', None)}): {exc}"
    )


def _hard_link_video(real_video: Path, link: Path) -> None:
    os.link(real_video, link)


def _discard_partial_link(link: Path) -> None:
    try:
        if link.is_symlink() or link.exists():
            link.unlink()
    except OSError:
        pass


def _publish_action_video(action_video: Path, link: Path) -> VideoPublication:
    """Publish the bundle video without copying when any link form works.

    Order: relative symlink, then hard link (same volume, no symlink privilege
    needed on NTFS), then copy. The staging and final revision directories are
    siblings, so a relative symlink stays valid after the rename in ``build()``.
    Every fallback is logged with its exception details and recorded in
    ``fallback_reason``.
    """
    real_video = action_video.resolve(strict=True)
    reasons: list[str] = []
    try:
        create_relative_symlink(real_video, link)
        return VideoPublication("relative_symlink", "")
    except (OSError, ValueError) as exc:
        reasons.append(f"symlink:{_describe_failure(exc)}")
        _LOGGER.warning(
            "External source video symlink failed (source=%s, link=%s); trying hard link",
            real_video, link, exc_info=True,
        )
    _discard_partial_link(link)
    try:
        _hard_link_video(real_video, link)
        return VideoPublication("hardlink", "; ".join(reasons))
    except OSError as exc:
        reasons.append(f"hardlink:{_describe_failure(exc)}")
        _LOGGER.warning(
            "External source video hard link failed (source=%s, link=%s); copying",
            real_video, link, exc_info=True,
        )
    _discard_partial_link(link)
    shutil.copy2(real_video, link)
    return VideoPublication("copy", "; ".join(reasons))


def _linked_video_matches(path: Path, expected: str, cache_dir: Path | None) -> bool:
    """Verify a bundle video symlink by fingerprinting its target, not the link."""
    if not expected:
        return False
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return False
    if not resolved.is_file():
        return False
    return video_sha256_fingerprint(resolved, cache_dir) == expected


def _is_hard_link_to(path: Path, source: Path | None) -> bool:
    """True when ``path`` and ``source`` are the same file (one inode)."""
    if source is None or path.is_symlink():
        return False
    try:
        return os.path.samefile(path, source)
    except OSError:
        return False


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _integer(value: Any) -> int | None:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number


def _boolean(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return default
    return str(value).strip().casefold() in {"1", "true", "yes", "y", "t"}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))
    except (OSError, UnicodeError):
        return []


def _write_csv(path: Path, rows: Iterable[Mapping[str, Any]], columns: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    names = list(columns)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=names, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            cleaned: dict[str, Any] = {}
            for name in names:
                value = row.get(name, "")
                if isinstance(value, float) and not math.isfinite(value):
                    value = ""
                cleaned[name] = value
            writer.writerow(cleaned)


def _replace_or_append(
    table: pa.Table,
    name: str,
    values: list[Any],
    data_type: pa.DataType,
) -> pa.Table:
    """Set a column while retaining the input table's field order and metadata."""
    array = pa.array(values, type=data_type)
    if name in table.column_names:
        index = table.column_names.index(name)
        field = table.schema.field(index)
        if pa.types.is_dictionary(field.type) and pa.types.is_string(data_type):
            array = pa.array(values, type=field.type.value_type).dictionary_encode()
            array = array.cast(field.type)
            return table.set_column(index, field, array)
        return table.set_column(index, field.with_type(data_type), array)
    return table.append_column(pa.field(name, data_type, nullable=True), array)


def _append_or_replace_plain(
    table: pa.Table, name: str, values: list[Any], data_type: pa.DataType
) -> pa.Table:
    # ``set_column`` cannot replace a dictionary field with a plain string field
    # without changing the field metadata.  Action source columns are explicit
    # and plain, which is easier for non-V01 consumers to read.
    if name in table.column_names:
        index = table.column_names.index(name)
        field = table.schema.field(index)
        # Projected values are intentionally nullable for out-of-range and
        # failed mappings.  Preserve field metadata while making that
        # contract explicit in the output schema.
        if pa.types.is_dictionary(field.type) and pa.types.is_string(data_type):
            array = pa.array(values, type=field.type.value_type).dictionary_encode()
            array = array.cast(field.type)
            return table.set_column(index, field.with_nullable(True), array)
        return table.set_column(
            index,
            field.with_type(data_type).with_nullable(True),
            pa.array(values, type=data_type),
        )
    return table.append_column(pa.field(name, data_type, nullable=True), pa.array(values, type=data_type))


@dataclass(frozen=True)
class ExternalAnalysisSourceDescriptor:
    """Complete immutable input descriptor supplied by the Save action."""

    project_id: str
    recording_id: str
    parent_source_id: str
    alignment_id: str
    transfer_run_id: str
    action_video_path: str
    event_run_id: str | None = None
    event_source_kind: str | None = None
    event_source_id: str | None = None
    action_video_sha256: str = ""
    transfer_output_dir: str = ""
    alignment_snapshot_path: str = ""
    action_pts_frame_map_path: str = ""
    action_width_px: int = 0
    action_height_px: int = 0
    action_fps: float = 0.0
    action_frame_index_base: int = 0


@dataclass(frozen=True)
class ActionPtsFrameMap:
    """Monotonic action frame/PTS mapping used for all source projections."""

    frames: tuple[int, ...]
    times_us: tuple[int, ...]
    source: str

    def __post_init__(self) -> None:
        if not self.frames or len(self.frames) != len(self.times_us):
            raise ValueError("action PTS/frame map must contain at least one paired row")
        if any(b <= a for a, b in zip(self.frames, self.frames[1:])):
            raise ValueError("action PTS/frame map frame indices must be strictly increasing")
        if any(b < a for a, b in zip(self.times_us, self.times_us[1:])):
            raise ValueError("action PTS/frame map timestamps must be non-decreasing")

    @property
    def first_time_us(self) -> int:
        return self.times_us[0]

    @property
    def last_time_us(self) -> int:
        return self.times_us[-1]

    def time_for_frame(self, frame: int) -> int | None:
        # frames are validated as strictly increasing, so bisect is exact.
        target = int(frame)
        index = bisect.bisect_left(self.frames, target)
        if index >= len(self.frames) or self.frames[index] != target:
            return None
        return self.times_us[index]

    def nearest_frame(self, time_us: int) -> tuple[int, int] | None:
        """Return (frame, actual_pts_us) for the nearest decoded frame."""
        position = bisect.bisect_left(self.times_us, int(time_us))
        if position <= 0:
            index = 0
        elif position >= len(self.times_us):
            index = len(self.times_us) - 1
        else:
            before = position - 1
            index = before if abs(self.times_us[before] - time_us) <= abs(self.times_us[position] - time_us) else position
        return self.frames[index], self.times_us[index]

    def start_frame(self, time_us: int) -> int | None:
        position = bisect.bisect_left(self.times_us, int(time_us))
        if position >= len(self.frames):
            return None
        return self.frames[position]

    def end_frame(self, time_us: int) -> int | None:
        position = bisect.bisect_right(self.times_us, int(time_us)) - 1
        if position < 0:
            return None
        return self.frames[position]


class SceneFrameLookup:
    """Scene frame -> action frame/time rows of an accepted frame sync map.

    The gaze transfer maps every sample by its scene frame through this table
    (``update_action_frame_mapping_from_frame_sync_map``), and the Sync page
    draws those frames. A source built from the linear ``alpha``/``beta`` of
    the same snapshot drifted away from them: 15 s (about 450 frames) by the
    end of a 23 min AIS recording, so the AOI pages drew the gaze on the wrong
    frames (2026-12-03).
    """

    def __init__(self, frame_sync_map: FrameSyncMap) -> None:
        rows = sorted(frame_sync_map.rows.values(), key=lambda row: row.scene_frame)
        if not rows:
            raise ValueError("frame sync map has no rows")
        self._by_frame = {row.scene_frame: row for row in rows}
        self._rows = rows
        self._scene_us = [
            int(row.scene_pts_us)
            if row.scene_pts_us is not None
            else int(round(row.scene_time_sec * 1_000_000.0))
            for row in rows
        ]
        if any(b < a for a, b in zip(self._scene_us, self._scene_us[1:])):
            raise ValueError("frame sync map scene times must be non-decreasing")
        steps = [b - a for a, b in zip(self._scene_us, self._scene_us[1:]) if b > a]
        # Times within one scene frame before the first or after the last row
        # still belong to that frame (the transfer maps them by scene frame).
        self._edge_us = max(steps) if steps else 0

    @staticmethod
    def _usable(row: Any) -> Any:
        if row is None or row.mapping_status != "MAPPED" or row.action_frame < 0:
            return None
        return row

    def row_for_frame(self, scene_frame: int) -> Any:
        return self._usable(self._by_frame.get(int(scene_frame)))

    def row_at(self, scene_time_us: int | float) -> Any:
        """The row of the scene frame on screen at ``scene_time_us``."""
        time_us = float(scene_time_us)
        if time_us < self._scene_us[0] - self._edge_us:
            return None
        if time_us > self._scene_us[-1] + self._edge_us:
            return None
        index = max(0, bisect.bisect_right(self._scene_us, time_us) - 1)
        return self._usable(self._rows[index])


class SceneToActionTransform:
    """The single source of truth for scene-time to action-time/frame mapping.

    With a ``scene_frames`` lookup (an accepted frame sync map) every time is
    mapped through the scene frame it falls in, the same way as the gaze
    transfer; ``alpha``/``beta`` are used only for older alignments without a map.
    """

    def __init__(
        self,
        *,
        alpha: float,
        beta_sec: float,
        pts_map: ActionPtsFrameMap,
        scene_frames: SceneFrameLookup | None = None,
    ) -> None:
        if not math.isfinite(alpha) or alpha <= 0:
            raise ValueError("alpha must be finite and positive")
        if not math.isfinite(beta_sec):
            raise ValueError("beta_sec must be finite")
        self.alpha = float(alpha)
        self.beta_sec = float(beta_sec)
        self.pts_map = pts_map
        self.scene_frames = scene_frames

    def _row(self, scene_time_us: int | float, scene_frame: int | None) -> Any:
        lookup = self.scene_frames
        if scene_frame is not None:
            row = lookup.row_for_frame(scene_frame)
            if row is not None:
                return row
        return lookup.row_at(scene_time_us)

    def action_time_us(
        self, scene_time_us: int | float, scene_frame: int | None = None
    ) -> int | None:
        if self.scene_frames is not None:
            row = self._row(scene_time_us, scene_frame)
            if row is None:
                return None
            return int(round(row.action_time_sec * 1_000_000.0))
        scene_sec = float(scene_time_us) / 1_000_000.0
        return int(round((self.alpha * scene_sec + self.beta_sec) * 1_000_000.0))

    def action_time_sec(self, scene_time_us: int | float) -> float | None:
        time_us = self.action_time_us(scene_time_us)
        return None if time_us is None else time_us / 1_000_000.0

    def action_frame(
        self, scene_time_us: int | float, scene_frame: int | None = None
    ) -> tuple[int, int] | None:
        if self.scene_frames is not None:
            row = self._row(scene_time_us, scene_frame)
            if row is None:
                return None
            frame = int(row.action_frame)
            pts = self.pts_map.time_for_frame(frame)
            if pts is None:
                return None  # not a frame of this action video
            return frame, pts
        return self.pts_map.nearest_frame(self.action_time_us(scene_time_us))

    def action_interval(self, scene_start_us: int, scene_end_us: int) -> dict[str, int] | None:
        if self.scene_frames is not None:
            start = self.action_frame(scene_start_us)
            end = self.action_frame(scene_end_us)
            if start is None or end is None:
                return None
            if end[0] < start[0]:
                end = start
            return {
                "action_onset_us": self.action_time_us(scene_start_us),
                "action_offset_us": self.action_time_us(scene_end_us),
                "action_frame_start": start[0],
                "action_frame_end": end[0],
            }
        start_us = self.action_time_us(scene_start_us)
        end_us = self.action_time_us(scene_end_us)
        start_frame = self.pts_map.start_frame(start_us)
        end_frame = self.pts_map.end_frame(end_us)
        if start_frame is not None and end_frame is not None and end_frame < start_frame:
            # The whole event falls between two action-frame PTS (a single
            # sample, or shorter than one frame). It is on screen in the frame
            # that is presented at its onset, not in no frame at all.
            presented = self.pts_map.end_frame(start_us)
            if presented is None:
                presented = start_frame
            start_frame = end_frame = presented
        if start_frame is None or end_frame is None:
            return None
        return {
            "action_onset_us": start_us,
            "action_offset_us": end_us,
            "action_frame_start": start_frame,
            "action_frame_end": end_frame,
        }


class ExternalAnalysisSourceBuilder:
    """Build and atomically publish one complete synced external source."""

    def __init__(self, store: FilesystemStore) -> None:
        self._store = store

    def build(
        self,
        descriptor: ExternalAnalysisSourceDescriptor,
        *,
        operator: str = "user",
        progress_callback: Any = None,
    ) -> dict[str, Any]:
        def _report(stage: str, percent: float, message: str, completed: int = 0, total: int | None = 100) -> None:
            if progress_callback is not None and callable(progress_callback):
                payload = {
                    "stage": stage,
                    "percent": percent,
                    "message": message,
                    "completed": completed,
                    "total": total,
                }
                try:
                    progress_callback(payload)
                except TypeError:
                    try:
                        progress_callback(stage, percent, message, completed, total)
                    except Exception:
                        pass
                except Exception:
                    pass

        revision_id = new_ulid()
        source_id = f"sync:{revision_id}"
        staging = self._source_base(descriptor) / f".stg_{new_ulid()}"
        target = self._source_base(descriptor) / revision_id
        ensure_path_budget(
            (staging / "manifest.json", target / "manifest.json", target / "READY"),
            operation="build synced analysis source",
        )
        try:
            _report("validate", 10.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Validating the source descriptor and input files…")), 10, 100)
            self._validate_descriptor(descriptor)
            staging.mkdir(parents=True, exist_ok=False)
            result = self._build_staging(
                descriptor, staging, source_id, revision_id, operator, report=_report
            )
            _report("verify", 90.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Running the pre-publish integrity check…")), 90, 100)
            cache_dir = self._media_cache_dir(descriptor)
            video_source = self._safe_workspace_path(
                Path(descriptor.action_video_path), "action video"
            )
            self._validate_staging(
                staging, result, cache_dir=cache_dir, video_source=video_source
            )
            result.pop("_staging_parity", None)
            video_info = _read_json(staging / "manifest.json").get("video") or {}
            if target.exists():
                raise ExternalSourceBlocked(f"source revision already exists: {target.name}")
            # Visibility is gated by READY.  The directory rename is atomic on
            # one filesystem and consumers ignore it until the marker appears.
            staging.rename(target)
            # The video link is relative and the staging/target directories are
            # siblings, so it still resolves here. Verify that before READY.
            try:
                linked_ok = (target / "video" / "action.mp4").resolve(strict=True).is_file()
            except OSError:
                linked_ok = False
            if not linked_ok:
                shutil.rmtree(target, ignore_errors=True)
                raise ExternalSourceBlocked("published action video link does not resolve")
            if video_info.get("storage_mode") in {"hardlink", "copy"}:
                # The bytes are the fingerprinted source; record that identity
                # for the final path so no reader hashes the video again.
                seed_video_fingerprint(
                    target / "video" / "action.mp4",
                    str(video_info.get("sha256") or ""),
                    cache_dir,
                )
            ready_tmp = target / "READY.tmp"
            ready_tmp.write_text(f"{source_id}\n", encoding="utf-8")
            ready_tmp.replace(target / "READY")
            _report("completed", 100.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Full external analysis source ready")), 100, 100)
            result.update(
                {
                    "status": "success",
                    "source_id": source_id,
                    "source_revision_id": revision_id,
                    "source_dir": str(target.resolve()),
                    "manifest_path": str((target / "manifest.json").resolve()),
                    "ready": True,
                    "qa_status": "PASS",
                }
            )
            return result
        except ExternalSourceBlocked as exc:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            return {
                "status": "BLOCKED",
                "source_id": None,
                "source_revision_id": revision_id,
                "source_dir": None,
                "manifest_path": None,
                "ready": False,
                "qa_status": "BLOCKED",
                "reason": str(exc),
                "unavailable_reason": str(exc),
            }
        except Exception:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise

    def _source_base(self, descriptor: ExternalAnalysisSourceDescriptor) -> Path:
        recording = self._store.recording_path(descriptor.project_id, descriptor.recording_id)
        base = recording / "derived" / "analysis_sources"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _media_cache_dir(self, descriptor: ExternalAnalysisSourceDescriptor) -> Path:
        recording = self._store.recording_path(descriptor.project_id, descriptor.recording_id)
        return recording / "derived" / MEDIA_CACHE_DIRNAME

    @staticmethod
    def _video_fingerprint(path: Path, cache_dir: Path | None) -> str:
        return video_sha256_fingerprint(path, cache_dir)

    def _validate_descriptor(self, descriptor: ExternalAnalysisSourceDescriptor) -> None:
        required = {
            "project_id": descriptor.project_id,
            "recording_id": descriptor.recording_id,
            "parent_source_id": descriptor.parent_source_id,
            "alignment_id": descriptor.alignment_id,
            "transfer_run_id": descriptor.transfer_run_id,
            "action_video_path": descriptor.action_video_path,
            "action_video_sha256": descriptor.action_video_sha256,
            "transfer_output_dir": descriptor.transfer_output_dir,
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            raise ExternalSourceBlocked(f"missing pinned descriptor fields: {', '.join(missing)}")
        if descriptor.parent_source_id != "original_scene":
            raise ExternalSourceBlocked(
                "only parent_source_id=original_scene is supported until source-to-source cloning is implemented"
            )
        action = self._safe_workspace_path(Path(descriptor.action_video_path), "action video")
        transfer = self._safe_workspace_path(Path(descriptor.transfer_output_dir), "transfer output")
        if action is None or not action.is_file():
            raise ExternalSourceBlocked("action video is missing or outside the configured workspace")
        if transfer is None or not transfer.is_dir():
            raise ExternalSourceBlocked("pinned transfer output directory is missing or outside the workspace")
        if not (transfer / "gaze_transfer_results.csv").is_file():
            raise ExternalSourceBlocked("pinned transfer run has no gaze_transfer_results.csv")
        snapshot = self._alignment_snapshot_path(descriptor, transfer)
        if snapshot is None or not snapshot.is_file():
            raise ExternalSourceBlocked("pinned accepted alignment snapshot is missing")
        transfer_manifest = transfer / "manifest.json"
        if not transfer_manifest.is_file():
            raise ExternalSourceBlocked("pinned transfer run has no immutable manifest.json")

    def _safe_workspace_path(self, path: Path, label: str) -> Path | None:
        try:
            resolved = path.expanduser().resolve()
            resolved.relative_to(self._store.workspace_root.resolve())
            return resolved
        except (OSError, ValueError):
            return None

    def _alignment_snapshot_path(
        self, descriptor: ExternalAnalysisSourceDescriptor, transfer: Path
    ) -> Path | None:
        candidates = []
        if descriptor.alignment_snapshot_path:
            candidates.append(Path(descriptor.alignment_snapshot_path))
        candidates.append(transfer / "temporal_alignment_snapshot.json")
        for candidate in candidates:
            resolved = self._safe_workspace_path(candidate, "alignment snapshot")
            if resolved is not None and resolved.is_file():
                return resolved
        return None

    def _build_staging(
        self,
        descriptor: ExternalAnalysisSourceDescriptor,
        staging: Path,
        source_id: str,
        revision_id: str,
        operator: str,
        report: Any = None,
    ) -> dict[str, Any]:
        def _rep(stage: str, percent: float, message: str) -> None:
            if report is not None and callable(report):
                report(stage, percent, message, int(percent), 100)

        recording = self._store.recording_path(descriptor.project_id, descriptor.recording_id)
        transfer = self._safe_workspace_path(Path(descriptor.transfer_output_dir), "transfer output")
        action_video = self._safe_workspace_path(Path(descriptor.action_video_path), "action video")
        if transfer is None or action_video is None:
            raise ExternalSourceBlocked("pinned input path is invalid")
        scene_gaze_path = self._find_scene_gaze(recording)
        if scene_gaze_path is None:
            raise ExternalSourceBlocked("original_scene canonical gaze_samples.parquet is missing")

        transfer_manifest = _read_json(transfer / "manifest.json")
        mapping_provenance_path = transfer / "mapping_provenance.json"
        mapping_provenance = _read_json(mapping_provenance_path)
        if mapping_provenance_path.is_file() and not mapping_provenance:
            raise ExternalSourceBlocked("mapping_provenance.json is unreadable")
        snapshot_path = self._alignment_snapshot_path(descriptor, transfer)
        snapshot = _read_json(snapshot_path) if snapshot_path else {}
        cache_dir = self._media_cache_dir(descriptor)
        _rep("probe_pts", 12.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Reading external video frame timestamps…")))
        transform = self._build_transform(descriptor, transfer, snapshot, action_video)
        _rep("fingerprint", 15.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Computing the external video fingerprint…")))
        # One fingerprint serves the Save check, the manifest, and the link
        # verification; it is cached per (path, size, mtime) across builds.
        video_sha256 = self._video_fingerprint(action_video, cache_dir)
        if not video_sha256:
            raise ExternalSourceBlocked("action video cannot be read to compute its fingerprint")
        action_info = self._action_video_info(
            descriptor, action_video, transform.pts_map, video_sha256=video_sha256
        )
        _rep("verify_transfer", 18.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Checking the transfer result against the video fingerprint…")))
        self._verify_transfer_manifest(transfer, transfer_manifest, descriptor)
        self._verify_action_fingerprint(action_video, descriptor, video_sha256=video_sha256)

        _rep("load_inputs", 22.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Reading fixation and event inputs…")))
        source_table = pq.read_table(scene_gaze_path)
        source_rows = source_table.to_pylist()
        event_input = self._resolve_event_input(
            recording,
            descriptor,
            scene_gaze_path,
            revision_id,
        )
        transfer_rows = _read_csv(transfer / "gaze_transfer_results.csv")
        if not transfer_rows:
            raise ExternalSourceBlocked("pinned transfer run has no auditable gaze sample results")
        transfer_by_sample = self._index_transfer_rows(transfer_rows)
        self._validate_sample_parity(source_rows, transfer_by_sample)
        _rep("project_gaze", 30.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Projecting fixation coordinates into the external view…")))
        transformed_table, gaze_rows, mapped_count, unmapped_count = self._project_gaze(
            source_table, source_rows, transfer_by_sample, transform, action_info
        )

        event_dir = event_input.directory
        events_table = event_input.events_table
        membership_table = event_input.membership_table
        event_rows = events_table.to_pylist()
        membership_rows = membership_table.to_pylist()
        self._validate_event_crosswalk(
            source_rows,
            event_rows,
            membership_rows,
            event_input.event_run_id or "",
        )
        event_index = self._event_index(event_rows)
        _rep("project_events", 60.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Projecting eye events and timestamps…")))
        projected_events = self._project_events(
            event_rows,
            membership_rows,
            gaze_rows,
            event_index,
            transform,
            action_info,
        )
        self._validate_event_parity(event_rows, membership_rows, projected_events)

        _rep("write_bundle", 80.0, CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Writing the full external analysis source data…")))
        try:
            self._write_bundle(
                staging=staging,
                action_video=action_video,
                scene_gaze_path=scene_gaze_path,
                transformed_table=transformed_table,
                event_dir=event_dir,
                events_table=events_table,
                membership_table=membership_table,
                projected_events=projected_events,
                gaze_rows=gaze_rows,
                source_id=source_id,
                revision_id=revision_id,
                descriptor=descriptor,
                transfer=transfer,
                transfer_manifest=transfer_manifest,
                mapping_provenance=mapping_provenance,
                snapshot=snapshot,
                action_info=action_info,
                pts_map=transform.pts_map,
                mapped_count=mapped_count,
                unmapped_count=unmapped_count,
                operator=operator,
                event_source_kind=event_input.kind,
                event_source_id=event_input.source_id,
                event_source_lineage=event_input.lineage,
            )
        finally:
            if event_input.temporary:
                shutil.rmtree(event_input.directory, ignore_errors=True)
        return {
            "total_samples": len(gaze_rows),
            "mapped_samples": mapped_count,
            "unmapped_samples": unmapped_count,
            "total_events": len(projected_events),
            "total_fixations": sum(e["event_type"] == "fixation" for e in projected_events),
            "total_saccades": sum(e["event_type"] == "saccade" for e in projected_events),
            "total_blinks": sum(e["event_type"] == "blink" for e in projected_events),
            "transfer_artifact_dir": str(transfer),
            "event_run_id": event_input.event_run_id,
            "event_source": event_input.kind,
            "event_source_id": event_input.source_id,
            "_staging_parity": {
                "sample_ids": [_integer(row.get("sample_id")) for row in source_rows],
                "event_ids": [str(row.get("event_id") or "").strip() for row in event_rows],
                "fixation_event_ids": [
                    str(row.get("event_id") or "").strip()
                    for row in event_rows
                    if str(row.get("event_type") or "").casefold() == "fixation"
                ],
                "membership": self._membership_signature(membership_rows),
            },
        }

    def _find_scene_gaze(self, recording: Path) -> Path | None:
        for candidate in (
            recording / "gaze_samples.parquet",
            recording / "canonical" / "gaze_samples.parquet",
            recording / "source" / "gaze_samples.parquet",
        ):
            if candidate.is_file():
                return candidate
        return None

    def _find_event_run(self, recording: Path, event_run_id: str) -> Path | None:
        """Locate one event run via the shared discovery helper.

        Delegates to ``discover_event_run`` (derived/events/evt_* with legacy
        derived/event_runs compatibility); the caller still decides whether a
        ``None`` result or an incomplete artifact set blocks the source.
        """

        if not str(event_run_id or "").strip():
            return None
        return discover_event_run(recording, event_run_id)

    def _resolve_event_input(
        self,
        recording: Path,
        descriptor: ExternalAnalysisSourceDescriptor,
        scene_gaze_path: Path,
        revision_id: str,
    ) -> _ResolvedEventInput:
        """Resolve exactly the event source selected by the Save action.

        A local EventService run and the source-local vendor projection are two
        different identities.  An explicit local selection must never silently
        fall back to the vendor table, and a vendor selection must never be
        advertised as a local ``event_run_id``.
        """

        requested_kind = str(descriptor.event_source_kind or "").strip()
        if not requested_kind:
            requested_kind = "event_run" if descriptor.event_run_id else "vendor_native_fallback"
        if requested_kind == "local_event_run":
            requested_kind = "event_run"
        if requested_kind not in {"event_run", "vendor_native_fallback"}:
            raise ExternalSourceBlocked(
                f"unsupported event source kind: {requested_kind or '<empty>'}"
            )

        if requested_kind == "event_run":
            event_run_id = str(descriptor.event_run_id or "").strip()
            if not event_run_id:
                raise ExternalSourceBlocked("selected local Event Run has no event_run_id")
            if descriptor.event_source_id and descriptor.event_source_id != event_run_id:
                raise ExternalSourceBlocked("event_source_id does not match the selected Event Run")
            event_dir = self._find_event_run(recording, event_run_id)
            if event_dir is None:
                raise ExternalSourceBlocked(
                    f"selected event run '{event_run_id}' is missing or incomplete"
                )
            # Shared tolerant loading: legacy manifests and missing artifacts
            # surface as explicit gaps instead of ad-hoc parquet reads.
            tables = load_event_run_tables(event_dir)
            if tables.events is None or tables.sample_membership is None:
                gaps = sorted(
                    set(tables.missing)
                    | set(tables.read_errors)
                    | ({"events.parquet"} if tables.events is None else set())
                    | ({"sample_membership.parquet"} if tables.sample_membership is None else set())
                )
                raise ExternalSourceBlocked(
                    f"selected event run '{event_run_id}' artifacts are unreadable: missing {gaps}"
                )
            return _ResolvedEventInput(
                directory=event_dir,
                events_table=tables.events,
                membership_table=tables.sample_membership,
                kind="event_run",
                event_run_id=event_run_id,
                source_id=event_run_id,
                lineage={
                    "event_identity_source": "local_event_run",
                    "event_run_id": event_run_id,
                    "event_artifact_directory": str(event_dir.resolve()),
                },
            )

        if descriptor.event_run_id:
            raise ExternalSourceBlocked(
                "vendor-native event source cannot carry a local event_run_id"
            )
        if descriptor.event_source_id and descriptor.event_source_id != "vendor_native":
            raise ExternalSourceBlocked(
                "event_source_id does not match the vendor-native source"
            )
        try:
            source_table = pq.read_table(scene_gaze_path)
            vendor_tables = build_vendor_event_tables(
                source_table,
                project_id=descriptor.project_id,
                recording_id=descriptor.recording_id,
                source_id=descriptor.parent_source_id,
                source_gaze_sha256=_sha256(scene_gaze_path),
            )
        except Exception as exc:
            raise ExternalSourceBlocked(
                f"no readable local EVT run and canonical gaze table has no complete vendor event identity: {exc}"
            ) from exc

        temporary_dir = Path(
            tempfile.mkdtemp(
                prefix=f".vendor_event_input_{revision_id}_",
                dir=str(self._source_base(descriptor)),
            )
        )
        pq.write_table(vendor_tables.events_table, temporary_dir / "events.parquet", compression="snappy")
        pq.write_table(vendor_tables.membership_table, temporary_dir / "sample_membership.parquet", compression="snappy")
        _write_csv(
            temporary_dir / "vendor_event_crosswalk.csv",
            vendor_tables.crosswalk_table.to_pylist(),
            vendor_tables.crosswalk_table.column_names,
        )
        (temporary_dir / "lineage.json").write_text(
            json.dumps(vendor_tables.lineage, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return _ResolvedEventInput(
            directory=temporary_dir,
            events_table=vendor_tables.events_table,
            membership_table=vendor_tables.membership_table,
            kind="vendor_native_fallback",
            event_run_id=None,
            source_id="vendor_native",
            lineage=dict(vendor_tables.lineage),
            temporary=True,
        )

    def _build_transform(
        self,
        descriptor: ExternalAnalysisSourceDescriptor,
        transfer: Path,
        snapshot: dict[str, Any],
        action_video: Path,
    ) -> SceneToActionTransform:
        if snapshot.get("accepted") is False:
            raise ExternalSourceBlocked("alignment snapshot is not accepted")
        snapshot_id = str(snapshot.get("alignment_id") or "").strip()
        if snapshot_id and snapshot_id != descriptor.alignment_id:
            raise ExternalSourceBlocked("alignment_id does not match the pinned snapshot")
        status = str(snapshot.get("status") or "").casefold()
        if status not in {"ok", "accepted", "completed"} or snapshot.get("accepted") is not True:
            raise ExternalSourceBlocked("pinned alignment snapshot must have accepted=true and an accepted status")
        time_map = snapshot.get("time_map")
        if not isinstance(time_map, dict):
            raise ExternalSourceBlocked("alignment snapshot has no nested time_map")
        alpha = _finite(time_map.get("alpha"))
        beta = _finite(time_map.get("beta_sec"))
        if alpha is None or beta is None or alpha <= 0:
            raise ExternalSourceBlocked("alignment snapshot time_map.alpha/beta_sec is invalid")
        pts_map = self._load_pts_map(descriptor, transfer, action_video)
        if pts_map is None:
            raise ExternalSourceBlocked("action video has no trustworthy PTS/frame map")
        scene_frames = None
        if str(time_map.get("kind") or "") == "frame_sync_map_exact_scene_frame_lookup":
            scene_frames = self._load_scene_frame_lookup(transfer, time_map)
        return SceneToActionTransform(
            alpha=alpha, beta_sec=beta, pts_map=pts_map, scene_frames=scene_frames
        )

    @staticmethod
    def _load_scene_frame_lookup(transfer: Path, time_map: Mapping[str, Any]) -> SceneFrameLookup:
        """The pinned frame sync map the gaze transfer used; never a fallback."""
        declared = time_map.get("frame_sync_map")
        declared = declared if isinstance(declared, Mapping) else {}
        name = Path(str(declared.get("artifact") or "frame_sync_map.csv")).name
        path = transfer / name
        if not path.is_file():
            raise ExternalSourceBlocked(
                "the alignment maps scene frames through a frame sync map, but the "
                "transfer run has no " + name
            )
        try:
            frame_sync_map = load_frame_sync_map(path)
            lookup = SceneFrameLookup(frame_sync_map)
        except (FrameSyncMapError, ValueError) as error:
            raise ExternalSourceBlocked(f"the transfer run's {name} is unusable: {error}") from error
        expected = str(declared.get("sha256") or "").strip().lower()
        if expected and frame_sync_map.sha256.lower() != expected:
            raise ExternalSourceBlocked(
                f"the transfer run's {name} does not match the alignment snapshot"
            )
        return lookup

    def _load_pts_map(
        self,
        descriptor: ExternalAnalysisSourceDescriptor,
        transfer: Path,
        action_video: Path,
    ) -> ActionPtsFrameMap | None:
        candidates: list[tuple[Path, str]] = []
        if descriptor.action_pts_frame_map_path:
            candidates.append((Path(descriptor.action_pts_frame_map_path), "descriptor"))
        for name in (
            "action_pts_frame_map.csv",
            "frame_pts_map.csv",
            "action_frame_timestamps.csv",
            "frame_timestamps.csv",
            "video_pts.csv",
        ):
            candidates.append((transfer / name, f"transfer:{name}"))
        for candidate, source in candidates:
            resolved = self._safe_workspace_path(candidate, "PTS map")
            if resolved is None or not resolved.is_file():
                continue
            parsed = self._parse_pts_csv(resolved, source)
            if parsed is not None:
                return parsed
        return self._probe_pts_map(action_video, cache_dir=self._media_cache_dir(descriptor))

    @staticmethod
    def _parse_pts_csv(path: Path, source: str) -> ActionPtsFrameMap | None:
        rows = _read_csv(path)
        if not rows:
            return None
        frames: list[int] = []
        times: list[int] = []
        for row in rows:
            frame = _integer(
                row.get("frame_index")
                or row.get("frame_idx")
                or row.get("action_frame")
                or row.get("frame")
            )
            raw_time = None
            time_key = ""
            for key in (
                "frame_time_us",
                "pts_us",
                "timestamp_us",
                "time_us",
                "best_effort_timestamp_us",
                "frame_time_sec",
                "pts_time",
                "timestamp",
                "time_sec",
                "time",
            ):
                if row.get(key) not in (None, ""):
                    raw_time = row.get(key)
                    time_key = key
                    break
            value = _finite(raw_time)
            if frame is None or value is None:
                continue
            time_us = int(round(value if time_key.endswith("_us") or time_key.endswith("timestamp_us") else value * 1_000_000.0))
            frames.append(frame)
            times.append(time_us)
        if not frames:
            return None
        pairs = sorted(zip(frames, times), key=lambda item: item[0])
        dedup: dict[int, int] = {}
        for frame, time_us in pairs:
            dedup.setdefault(frame, time_us)
        try:
            return ActionPtsFrameMap(tuple(dedup), tuple(dedup.values()), source)
        except ValueError:
            return None

    @staticmethod
    def _probe_pts_map(
        action_video: Path, cache_dir: Path | None = None
    ) -> ActionPtsFrameMap | None:
        if not action_video.is_file():
            return None
        # Packet-level PTS: no frame decode, so the 23-minute recording
        # is read in seconds rather than hitting a decode timeout.
        pts_us = probe_video_frame_pts_us(action_video, cache_dir=cache_dir)
        if not pts_us:
            return None
        try:
            return ActionPtsFrameMap(
                tuple(range(len(pts_us))), tuple(pts_us), "ffprobe:packet_pts"
            )
        except ValueError:
            return None

    def _action_video_info(
        self,
        descriptor: ExternalAnalysisSourceDescriptor,
        action_video: Path,
        pts_map: ActionPtsFrameMap,
        *,
        video_sha256: str,
    ) -> dict[str, Any]:
        width = int(descriptor.action_width_px or 0)
        height = int(descriptor.action_height_px or 0)
        fps = float(descriptor.action_fps or 0.0)
        duration_us = pts_map.last_time_us - pts_map.first_time_us
        try:
            # Metadata only: the frame count comes from the PTS map, and the
            # exact-count fallback would decode the whole file.
            probe = probe_media_file(
                action_video, frame_count_policy=FrameCountPolicy.METADATA_ONLY
            )
            dims = display_dimensions(probe)
            width = int(dims[0] or width)
            height = int(dims[1] or height)
            fps = float(getattr(probe, "fps", None) or fps)
            duration = _finite(getattr(probe, "duration_s", None))
            if duration is not None and duration > 0:
                duration_us = int(round(duration * 1_000_000.0))
        except Exception:
            pass
        return {
            "path": "video/action.mp4",
            "file_name": action_video.name,
            "sha256": video_sha256,
            "width_px": width,
            "height_px": height,
            "fps": fps,
            "total_frames": len(pts_map.frames),
            "frame_index_base": pts_map.frames[0],
            "duration_us": duration_us,
        }

    def _verify_action_fingerprint(
        self,
        action_video: Path,
        descriptor: ExternalAnalysisSourceDescriptor,
        *,
        video_sha256: str,
    ) -> None:
        expected = str(descriptor.action_video_sha256 or "").strip()
        if expected and video_sha256 != expected:
            raise ExternalSourceBlocked("action video fingerprint does not match the Save descriptor")

    def _verify_transfer_manifest(
        self,
        transfer: Path,
        manifest: dict[str, Any],
        descriptor: ExternalAnalysisSourceDescriptor,
    ) -> None:
        if not manifest:
            raise ExternalSourceBlocked("pinned transfer manifest is unreadable")
        manifest_project = str(manifest.get("project_id") or descriptor.project_id)
        manifest_recording = str(manifest.get("recording_id") or descriptor.recording_id)
        if manifest_project != descriptor.project_id or manifest_recording != descriptor.recording_id:
            raise ExternalSourceBlocked("transfer manifest project/recording does not match the Save descriptor")
        manifest_transfer = str(manifest.get("transfer_run_id") or "").strip()
        artifact_run = str(manifest.get("artifact_run_id") or transfer.name).strip()
        if descriptor.transfer_run_id not in {manifest_transfer, artifact_run, transfer.name}:
            raise ExternalSourceBlocked("transfer_run_id does not match the pinned transfer manifest/directory")
        manifest_video = manifest.get("video") if isinstance(manifest.get("video"), dict) else {}
        manifest_video_sha = str(
            manifest_video.get("sha256")
            or manifest.get("action_video_sha256")
            or ""
        ).strip()
        descriptor_video_sha = str(descriptor.action_video_sha256 or "").strip()
        if descriptor_video_sha and manifest_video_sha and descriptor_video_sha != manifest_video_sha:
            raise ExternalSourceBlocked("action video fingerprint does not match the transfer manifest")
        descriptor_kind = str(descriptor.event_source_kind or "").strip()
        if descriptor_kind == "local_event_run":
            descriptor_kind = "event_run"
        if not descriptor_kind:
            descriptor_kind = "event_run" if descriptor.event_run_id else "vendor_native_fallback"
        manifest_kind = str(
            manifest.get("event_source")
            or manifest.get("event_source_kind")
            or ""
        ).strip()
        if manifest_kind == "local_event_run":
            manifest_kind = "event_run"
        if manifest_kind and manifest_kind != descriptor_kind:
            raise ExternalSourceBlocked("selected event source kind does not match the transfer manifest")
        manifest_source_id = str(manifest.get("event_source_id") or "").strip()
        if descriptor.event_source_id and manifest_source_id and descriptor.event_source_id != manifest_source_id:
            raise ExternalSourceBlocked("selected event source does not match the transfer manifest")
        manifest_event_run = str(manifest.get("event_run_id") or "").strip()
        if descriptor_kind == "event_run" and manifest_event_run and manifest_event_run != str(descriptor.event_run_id or "").strip():
            raise ExternalSourceBlocked("selected Event Run does not match the transfer manifest")
        if descriptor_kind == "vendor_native_fallback" and manifest_event_run:
            raise ExternalSourceBlocked("vendor-native selection conflicts with a local event_run_id in the transfer manifest")
        checksums = (manifest.get("provenance") or {}).get("artifact_files_sha256")
        if not isinstance(checksums, dict):
            raise ExternalSourceBlocked("transfer manifest has no artifact checksums")
        for filename in ("gaze_transfer_results.csv", "fixation_transfer.csv", "temporal_alignment_snapshot.json"):
            path = transfer / filename
            if not path.is_file():
                if filename == "fixation_transfer.csv":
                    continue
                raise ExternalSourceBlocked(f"transfer artifact is missing: {filename}")
            expected = str(checksums.get(filename) or "").strip()
            if not expected or _sha256(path) != expected:
                raise ExternalSourceBlocked(f"transfer artifact checksum mismatch: {filename}")
        mapping_path = transfer / "mapping_provenance.json"
        if mapping_path.is_file():
            mapping = _read_json(mapping_path)
            phase = str(mapping.get("mapping_phase") or "").strip().casefold()
            algorithm = str(mapping.get("algorithm") or "").strip()
            if phase not in {"p0", "p2"}:
                raise ExternalSourceBlocked("mapping provenance has an invalid mapping_phase")
            mapping_mode = str(mapping.get("mapping_mode") or "").strip().casefold()
            if mapping_mode:
                expected_algorithms = {
                    "samplewise_mast3r": f"fixation-samplewise-v1-{phase}",
                    "keyframe_mast3r": f"fixation-keyframe-mast3r-v1-{phase}",
                    "cross_fixation_keyframe_mast3r": f"fixation-cross-keyframe-mast3r-v1-{phase}",
                    "visual_control_cotracker": (
                        f"fixation-samplewise-visual-control-cotracker-v1-{phase}"
                    ),
                    "legacy_anchor_tracking": f"fixation-centric-v2-{phase}",
                }
                expected_algorithm = expected_algorithms.get(mapping_mode)
                if expected_algorithm is None:
                    raise ExternalSourceBlocked("mapping provenance has an invalid mapping_mode")
                if algorithm != expected_algorithm:
                    raise ExternalSourceBlocked(
                        "mapping provenance algorithm does not match mapping_mode and mapping_phase"
                    )
            elif algorithm and algorithm != f"fixation-centric-v2-{phase}":
                # Historical transfer runs predate the explicit mode field.
                raise ExternalSourceBlocked("legacy mapping provenance algorithm does not match mapping_phase")
            mapping_source_id = str(mapping.get("analysis_source_id") or "").strip()
            manifest_source_id = str(
                manifest.get("source_id") or manifest.get("analysis_source_id") or ""
            ).strip()
            if mapping_source_id and manifest_source_id and mapping_source_id != manifest_source_id:
                raise ExternalSourceBlocked("mapping provenance source ID does not match transfer manifest")
            expected = str(checksums.get(mapping_path.name) or "").strip()
            if expected and _sha256(mapping_path) != expected:
                raise ExternalSourceBlocked("transfer artifact checksum mismatch: mapping_provenance.json")

    def _index_transfer_rows(self, rows: list[dict[str, str]]) -> dict[int, dict[str, str]]:
        result: dict[int, dict[str, str]] = {}
        for row in rows:
            sample_id = _integer(row.get("sample_id"))
            if sample_id is None:
                raise ExternalSourceBlocked("transfer result contains a row without sample_id")
            if sample_id in result:
                raise ExternalSourceBlocked(f"transfer result has duplicate sample_id={sample_id}")
            result[sample_id] = row
        return result

    @staticmethod
    def _validate_sample_parity(
        source_rows: list[dict[str, Any]],
        transfer_by_sample: Mapping[int, Mapping[str, Any]],
    ) -> None:
        """Validate transfer IDs without requiring fixation-only coverage.

        V2 transfer artifacts may intentionally contain only the samples that
        participated in a fixation.  Missing canonical samples are retained by
        ``_project_gaze`` as explicit UNMAPPED rows; IDs outside the immutable
        source, however, cannot be joined and must fail closed.
        """

        source_ids = [_integer(row.get("sample_id")) for row in source_rows]
        if any(sample_id is None for sample_id in source_ids):
            raise ExternalSourceBlocked("canonical gaze table has a row without a stable sample_id")
        if len(source_ids) != len(set(source_ids)):
            raise ExternalSourceBlocked("canonical gaze table has duplicate sample IDs")
        transfer_ids = set(transfer_by_sample)
        source_id_set = set(source_ids)
        extra = sorted(transfer_ids - source_id_set)
        if extra:
            raise ExternalSourceBlocked(
                "transfer/source sample ID parity mismatch: "
                f"unexpected sample_id={extra[:5]}"
            )

    @staticmethod
    def _membership_signature(rows: list[dict[str, Any]]) -> list[tuple[int | None, str]]:
        return [
            (_integer(row.get("sample_id")), str(row.get("event_id") or "").strip())
            for row in rows
        ]

    @classmethod
    def _validate_event_parity(
        cls,
        event_rows: list[dict[str, Any]],
        membership_rows: list[dict[str, Any]],
        projected_events: list[dict[str, Any]],
    ) -> None:
        """Fail closed if event identity or membership changes in staging."""

        expected_event_ids = [str(row.get("event_id") or "").strip() for row in event_rows]
        actual_event_ids = [str(row.get("event_id") or "").strip() for row in projected_events]
        if actual_event_ids != expected_event_ids:
            raise ExternalSourceBlocked(
                "projected event IDs/count do not match the selected event input"
            )
        expected_fixation_ids = [
            str(row.get("event_id") or "").strip()
            for row in event_rows
            if str(row.get("event_type") or "").casefold() == "fixation"
        ]
        actual_fixation_ids = [
            str(row.get("event_id") or "").strip()
            for row in projected_events
            if str(row.get("event_type") or "").casefold() == "fixation"
        ]
        if actual_fixation_ids != expected_fixation_ids:
            raise ExternalSourceBlocked(
                "projected fixation event IDs/count do not match the selected event input"
            )
        expected_membership = cls._membership_signature(membership_rows)
        if not expected_membership or any(sample_id is None or not event_id for sample_id, event_id in expected_membership):
            raise ExternalSourceBlocked("event membership contains a missing sample_id or event_id")

    @classmethod
    def _validate_staging_parity(
        cls,
        staging: Path,
        parity: Mapping[str, Any],
    ) -> None:
        expected_sample_ids = list(parity.get("sample_ids") or [])
        actual_gaze_rows = _read_table_rows(staging / "gaze_samples.parquet")
        actual_sample_ids = [_integer(row.get("sample_id")) for row in actual_gaze_rows]
        if actual_sample_ids != expected_sample_ids:
            raise ExternalSourceBlocked(
                "staging gaze row/sample ID parity mismatch"
            )
        expected_event_ids = list(parity.get("event_ids") or [])
        actual_event_ids = [
            str(row.get("event_id") or "").strip()
            for row in _read_table_rows(staging / "events.parquet")
        ]
        if actual_event_ids != expected_event_ids:
            raise ExternalSourceBlocked(
                "staging event IDs/count do not match the selected event input"
            )
        expected_fixation_ids = list(parity.get("fixation_event_ids") or [])
        actual_fixation_ids = [
            str(row.get("event_id") or "").strip()
            for row in _read_table_rows(staging / "events.parquet")
            if str(row.get("event_type") or "").casefold() == "fixation"
        ]
        if actual_fixation_ids != expected_fixation_ids:
            raise ExternalSourceBlocked(
                "staging fixation event IDs/count do not match the selected event input"
            )
        actual_membership = cls._membership_signature(
            _read_table_rows(staging / "sample_membership.parquet")
        )
        if actual_membership != list(parity.get("membership") or []):
            raise ExternalSourceBlocked(
                "staging sample membership does not match the selected event input"
            )

    def _scene_time_us(self, row: Mapping[str, Any]) -> int | None:
        for key in ("t_session_us", "scene_timestamp_us", "timestamp_us", "scene_time_us"):
            value = _integer(row.get(key))
            if value is not None:
                return value
        for key in ("scene_time_sec", "time_sec", "timestamp"):
            value = _finite(row.get(key))
            if value is not None:
                return int(round(value * 1_000_000.0))
        source_ms = _integer(row.get("source_timestamp_ms"))
        if source_ms is not None:
            return source_ms * 1000
        return None

    def _project_gaze(
        self,
        source_table: pa.Table,
        source_rows: list[dict[str, Any]],
        transfer_by_sample: dict[int, dict[str, str]],
        transform: SceneToActionTransform,
        action_info: dict[str, Any],
    ) -> tuple[pa.Table, list[dict[str, Any]], int, int]:
        if "sample_id" not in source_table.column_names:
            raise ExternalSourceBlocked("canonical gaze table has no sample_id join key")
        rows: list[dict[str, Any]] = []
        mapped_count = 0
        for original in source_rows:
            row = dict(original)
            sample_id = _integer(original.get("sample_id"))
            scene_time_us = self._scene_time_us(original)
            scene_x = _finite(original.get("gaze_x_px"))
            scene_y = _finite(original.get("gaze_y_px"))
            transfer = transfer_by_sample.get(sample_id) if sample_id is not None else None
            # The transfer mapped this sample by its scene frame; use the same one.
            scene_frame = _integer(original.get("scene_frame_index"))
            action_time_us = (
                transform.action_time_us(scene_time_us, scene_frame)
                if scene_time_us is not None
                else None
            )
            frame_pair = (
                transform.action_frame(scene_time_us, scene_frame)
                if scene_time_us is not None
                else None
            )
            action_x = (
                next(
                    (
                        value
                        for value in (
                            _finite(transfer.get("action_gaze_x")),
                            _finite(transfer.get("action_gaze_x_px")),
                            _finite(transfer.get("position_x")),
                        )
                        if value is not None
                    ),
                    None,
                )
                if transfer
                else None
            )
            action_y = (
                next(
                    (
                        value
                        for value in (
                            _finite(transfer.get("action_gaze_y")),
                            _finite(transfer.get("action_gaze_y_px")),
                            _finite(transfer.get("position_y")),
                        )
                        if value is not None
                    ),
                    None,
                )
                if transfer
                else None
            )
            original_valid = _boolean(original.get("gaze_valid"), default=True)
            transfer_valid = _boolean(transfer.get("valid"), default=False) if transfer else False
            transfer_fixation_id = None
            transfer_reason = "missing_transfer_result" if transfer is None else ""
            if transfer is not None:
                transfer_fixation_id = (
                    transfer.get("transfer_fixation_id")
                    or transfer.get("fixation_id")
                    or transfer.get("transfer_fixation")
                )
                transfer_reason = str(
                    transfer.get("mapping_reason")
                    or transfer.get("tracking_rejection_reason")
                    or transfer.get("keyframe_rejection_reason")
                    or transfer.get("rejection_reason")
                    or transfer.get("reason")
                    or ""
                ).strip()
            status = "MAPPED"
            reason = ""
            if transfer is None:
                status, reason = "UNMAPPED", "missing_transfer_result"
            elif not original_valid:
                status, reason = "UNMAPPED", "source_gaze_invalid"
            # ``transfer_valid`` is a strict evidence/quality field, not a
            # candidate-availability gate.  Low-confidence fallback rows are
            # still consumable when they contain finite coordinates.
            elif action_x is None or action_y is None:
                status, reason = "UNMAPPED", transfer_reason or "no_valid_spatial_transfer"
            elif frame_pair is None:
                status, reason = "UNMAPPED", "action_time_outside_pts_map"
            else:
                width = int(action_info.get("width_px") or 0)
                height = int(action_info.get("height_px") or 0)
                if width > 0 and height > 0 and not (0 <= action_x < width and 0 <= action_y < height):
                    status, reason = "UNMAPPED", "action_coordinate_out_of_bounds"
            if status == "MAPPED":
                mapped_count += 1
            row.update(
                {
                    "scene_gaze_x_px": scene_x,
                    "scene_gaze_y_px": scene_y,
                    "scene_timestamp_us": scene_time_us,
                    "scene_t_session_us": _integer(original.get("t_session_us")),
                    "action_time_us": action_time_us,
                    "action_timestamp_us": action_time_us,
                    "t_action_us": action_time_us,
                    "action_time_sec": action_time_us / 1_000_000.0 if action_time_us is not None else None,
                    "action_frame_index": frame_pair[0] if status == "MAPPED" and frame_pair else None,
                    "action_frame_timestamp_us": frame_pair[1] if status == "MAPPED" and frame_pair else None,
                    "action_coordinate_space": "action_camera_pixel" if status == "MAPPED" else None,
                    "action_gaze_x_px": action_x if status == "MAPPED" else None,
                    "action_gaze_y_px": action_y if status == "MAPPED" else None,
                    # ``gaze_rows`` also feeds the CSV compatibility
                    # artifact.  Keep its effective coordinate-space value in
                    # lockstep with the parquet source, including unmapped
                    # rows whose action coordinates are intentionally null.
                    "coordinate_space": "action_camera_pixel",
                    "scene_gaze_in_bounds": _boolean(original.get("gaze_in_bounds"), default=scene_x is not None and scene_y is not None),
                    "action_gaze_in_bounds": status == "MAPPED",
                    "mapping_status": status,
                    "mapping_method": (transfer.get("mapping_method") or transfer.get("transfer_source") or "") if transfer else "unavailable",
                    # Keep quality-gate/fallback provenance even when the
                    # coordinate is consumable.  ``mapping_status=MAPPED``
                    # means a point exists; confidence/reason decide whether
                    # the user should retain it.
                    "mapping_reason": reason or transfer_reason,
                    "mapping_confidence": _finite(transfer.get("mapping_confidence")) if transfer else None,
                    "mapping_confidence_level": str(transfer.get("confidence_level") or "") if transfer else "UNAVAILABLE",
                    "mapping_manual_review_required": _boolean(transfer.get("manual_review_required"), default=False) if transfer else False,
                    "mapping_evidence_backed": _boolean(transfer.get("evidence_backed"), default=not _boolean(transfer.get("manual_review_required"), default=False)) if transfer else False,
                    "evidence_backed": _boolean(transfer.get("evidence_backed"), default=not _boolean(transfer.get("manual_review_required"), default=False)) if transfer else False,
                    "mapping_match_confidence": _finite(transfer.get("match_confidence")) if transfer else None,
                    "mapping_track_confidence": _finite(transfer.get("track_confidence")) if transfer else None,
                    "transfer_fixation_id": transfer_fixation_id,
                    "transfer_valid": transfer_valid,
                    "transfer_reason": transfer_reason,
                }
            )
            rows.append(row)
        unmapped_count = len(rows) - mapped_count
        # The effective canonical x/y/valid/space fields are action-specific;
        # scene values remain in explicit audit columns above.
        output = source_table
        # Keep every canonical source field.  Event labels are written to the
        # separate labeled artifact below; dropping them here would violate
        # the parent-source schema/audit contract.
        output = _append_or_replace_plain(output, "gaze_x_px", [r["action_gaze_x_px"] for r in rows], pa.float64())
        output = _append_or_replace_plain(output, "gaze_y_px", [r["action_gaze_y_px"] for r in rows], pa.float64())
        output = _replace_or_append(output, "gaze_valid", [r["mapping_status"] == "MAPPED" for r in rows], pa.bool_())
        output = _replace_or_append(output, "gaze_in_bounds", [r["action_gaze_in_bounds"] for r in rows], pa.bool_())
        output = _replace_or_append(output, "coordinate_space", ["action_camera_pixel" for _ in rows], pa.string())
        for name, values, data_type in (
            ("scene_coordinate_space", [str(original.get("coordinate_space") or "") for original in source_rows], pa.string()),
            ("scene_gaze_in_bounds", [r["scene_gaze_in_bounds"] for r in rows], pa.bool_()),
            ("scene_gaze_x_px", [r["scene_gaze_x_px"] for r in rows], pa.float64()),
            ("scene_gaze_y_px", [r["scene_gaze_y_px"] for r in rows], pa.float64()),
            ("scene_timestamp_us", [r["scene_timestamp_us"] for r in rows], pa.int64()),
            ("scene_t_session_us", [r["scene_t_session_us"] for r in rows], pa.int64()),
            ("action_time_us", [r["action_time_us"] for r in rows], pa.int64()),
            ("action_timestamp_us", [r["action_timestamp_us"] for r in rows], pa.int64()),
            ("t_action_us", [r["t_action_us"] for r in rows], pa.int64()),
            ("action_time_sec", [r["action_time_sec"] for r in rows], pa.float64()),
            ("action_frame_index", [r["action_frame_index"] for r in rows], pa.int64()),
            ("action_frame_timestamp_us", [r["action_frame_timestamp_us"] for r in rows], pa.int64()),
            ("action_gaze_x_px", [r["action_gaze_x_px"] for r in rows], pa.float64()),
            ("action_gaze_y_px", [r["action_gaze_y_px"] for r in rows], pa.float64()),
            ("action_coordinate_space", [r["action_coordinate_space"] for r in rows], pa.string()),
            ("mapping_status", [r["mapping_status"] for r in rows], pa.string()),
            ("mapping_method", [r["mapping_method"] for r in rows], pa.string()),
            ("mapping_reason", [r["mapping_reason"] for r in rows], pa.string()),
            ("mapping_confidence", [r["mapping_confidence"] for r in rows], pa.float64()),
            ("mapping_confidence_level", [r["mapping_confidence_level"] for r in rows], pa.string()),
            ("mapping_manual_review_required", [r["mapping_manual_review_required"] for r in rows], pa.bool_()),
            ("mapping_evidence_backed", [r["mapping_evidence_backed"] for r in rows], pa.bool_()),
            ("evidence_backed", [r["evidence_backed"] for r in rows], pa.bool_()),
            ("mapping_match_confidence", [r["mapping_match_confidence"] for r in rows], pa.float64()),
            ("mapping_track_confidence", [r["mapping_track_confidence"] for r in rows], pa.float64()),
            ("transfer_fixation_id", [str(r["transfer_fixation_id"]) if r["transfer_fixation_id"] not in (None, "") else None for r in rows], pa.string()),
            ("transfer_valid", [r["transfer_valid"] for r in rows], pa.bool_()),
            ("transfer_reason", [r["transfer_reason"] for r in rows], pa.string()),
            ("action_frame_mapping_method", ["action_pts_frame_map" if r["mapping_status"] == "MAPPED" else "unmapped" for r in rows], pa.string()),
            ("action_time_unit", ["us" for _ in rows], pa.string()),
        ):
            output = _append_or_replace_plain(output, name, values, data_type)
        return output, rows, mapped_count, unmapped_count

    @staticmethod
    def _validate_event_crosswalk(
        source_rows: list[dict[str, Any]],
        event_rows: list[dict[str, Any]],
        membership_rows: list[dict[str, Any]],
        event_run_id: str,
    ) -> None:
        if not event_rows:
            raise ExternalSourceBlocked("pinned event run has no events")
        if not membership_rows:
            raise ExternalSourceBlocked("pinned event run has no sample_membership crosswalk")
        source_ids = {_integer(row.get("sample_id")) for row in source_rows}
        source_ids.discard(None)
        if len(source_ids) != len(source_rows):
            raise ExternalSourceBlocked("canonical gaze table has duplicate or missing sample IDs")
        raw_event_ids = [str(row.get("event_id") or "").strip() for row in event_rows]
        if "" in raw_event_ids:
            raise ExternalSourceBlocked("pinned event run has an event without a stable event_id")
        if len(raw_event_ids) != len(set(raw_event_ids)):
            raise ExternalSourceBlocked("pinned event run contains duplicate event IDs")
        event_ids = set(raw_event_ids)
        if not event_ids:
            raise ExternalSourceBlocked("pinned event run has no stable event IDs")
        seen_memberships: set[tuple[int, str]] = set()
        for row in membership_rows:
            sample_id = _integer(row.get("sample_id"))
            event_id = str(row.get("event_id") or "").strip()
            if sample_id not in source_ids:
                raise ExternalSourceBlocked(f"event membership references unknown sample_id={sample_id}")
            if event_id not in event_ids:
                raise ExternalSourceBlocked(f"event membership references unknown event_id={event_id}")
            key = (sample_id, event_id)
            if key in seen_memberships:
                raise ExternalSourceBlocked(
                    f"event membership contains duplicate sample/event pair: sample_id={sample_id}, event_id={event_id}"
                )
            seen_memberships.add(key)
            row_run = str(row.get("event_run_id") or "").strip()
            if row_run and row_run != event_run_id:
                raise ExternalSourceBlocked("sample membership event_run_id does not match pinned event run")
        for row in event_rows:
            row_run = str(row.get("event_run_id") or "").strip()
            if row_run and row_run != event_run_id:
                raise ExternalSourceBlocked("event row event_run_id does not match pinned event run")

    @staticmethod
    def _event_index(event_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for row in event_rows:
            event_id = str(row.get("event_id") or "").strip()
            if event_id:
                result[event_id] = row
        return result

    def _project_events(
        self,
        event_rows: list[dict[str, Any]],
        membership_rows: list[dict[str, Any]],
        gaze_rows: list[dict[str, Any]],
        event_index: dict[str, dict[str, Any]],
        transform: SceneToActionTransform,
        action_info: dict[str, Any],
    ) -> list[dict[str, Any]]:
        members: dict[str, list[int]] = {}
        for row in membership_rows:
            event_id = str(row.get("event_id") or "").strip()
            sample_id = _integer(row.get("sample_id"))
            if event_id and sample_id is not None:
                members.setdefault(event_id, []).append(sample_id)
        by_sample = {_integer(row.get("sample_id")): row for row in gaze_rows}
        result: list[dict[str, Any]] = []
        for original in event_rows:
            event_id = str(original.get("event_id") or "").strip()
            event_type = str(original.get("event_type") or "unknown").strip().casefold()
            scene_onset = _integer(original.get("onset_us"))
            scene_offset = _integer(original.get("offset_us"))
            projected = dict(original)
            status = "MAPPED"
            reason = ""
            interval = None
            if scene_onset is None or scene_offset is None:
                status, reason = "UNMAPPED", "missing_event_time"
            else:
                interval = transform.action_interval(scene_onset, scene_offset)
                if interval is None:
                    status, reason = "UNMAPPED", "event_time_outside_pts_map"
            member_rows = [by_sample[sample_id] for sample_id in members.get(event_id, []) if sample_id in by_sample]
            # Geometry availability is separate from the transfer status.
            # Keep every finite coordinate-bearing member, including a
            # candidate carrying ``VERY_LOW`` confidence or manual-review
            # metadata, so event geometry is not erased by a quality gate.
            coordinate_members = [
                row
                for row in member_rows
                if _finite(row.get("action_gaze_x_px")) is not None
                and _finite(row.get("action_gaze_y_px")) is not None
            ]
            start_x = _median([_finite(row.get("action_gaze_x_px")) for row in coordinate_members])
            start_y = _median([_finite(row.get("action_gaze_y_px")) for row in coordinate_members])
            end_x = start_x
            end_y = start_y
            if event_type == "saccade" and coordinate_members:
                first = coordinate_members[0]
                last = coordinate_members[-1]
                end_x = _finite(last.get("action_gaze_x_px"))
                end_y = _finite(last.get("action_gaze_y_px"))
                start_x = _finite(first.get("action_gaze_x_px"))
                start_y = _finite(first.get("action_gaze_y_px"))
            if event_type == "fixation" and not coordinate_members:
                status, reason = "UNMAPPED", "no_coordinate_member_gaze"
            transfer_fixation_ids = sorted(
                {
                    str(row.get("transfer_fixation_id"))
                    for row in coordinate_members
                    if row.get("transfer_fixation_id") not in (None, "")
                }
            )
            transfer_match_confidence = _median(
                [_finite(row.get("mapping_match_confidence")) for row in member_rows]
            )
            transfer_track_confidence = _median(
                [_finite(row.get("mapping_track_confidence")) for row in member_rows]
            )
            transfer_mapping_confidence = _median(
                [_finite(row.get("mapping_confidence")) for row in member_rows]
            )
            confidence_levels = [
                str(row.get("mapping_confidence_level") or "").strip().upper()
                for row in member_rows
                if str(row.get("mapping_confidence_level") or "").strip()
            ]
            level_rank = {"VERY_LOW": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}
            transfer_confidence_level = (
                min(confidence_levels, key=lambda value: level_rank.get(value, -1))
                if confidence_levels
                else "UNAVAILABLE"
            )
            transfer_mapping_reason = ";".join(
                sorted(
                    {
                        str(row.get("mapping_reason") or "").strip()
                        for row in member_rows
                        if str(row.get("mapping_reason") or "").strip()
                    }
                )
            )
            transfer_manual_review_required = any(
                _boolean(row.get("mapping_manual_review_required"), default=False)
                for row in member_rows
            )
            transfer_evidence_backed = bool(
                coordinate_members
                and not transfer_manual_review_required
                and transfer_confidence_level != "VERY_LOW"
            )
            if interval is None:
                action_onset = action_offset = None
                action_start = action_end = None
            else:
                action_onset = interval["action_onset_us"]
                action_offset = interval["action_offset_us"]
                action_start = interval["action_frame_start"]
                action_end = interval["action_frame_end"]
            projected.update(
                {
                    "scene_onset_us": scene_onset,
                    "scene_offset_us": scene_offset,
                    "action_onset_us": action_onset,
                    "action_offset_us": action_offset,
                    "action_frame_start": action_start,
                    "action_frame_end": action_end,
                    "onset_us": action_onset,
                    "offset_us": action_offset,
                    "duration_us": (
                        action_offset - action_onset
                        if action_onset is not None and action_offset is not None
                        else None
                    ),
                    "position_x": start_x if event_type == "fixation" and coordinate_members else None,
                    "position_y": start_y if event_type == "fixation" and coordinate_members else None,
                    "start_x": start_x if event_type == "saccade" and coordinate_members else None,
                    "start_y": start_y if event_type == "saccade" and coordinate_members else None,
                    "end_x": end_x if event_type == "saccade" and coordinate_members else None,
                    "end_y": end_y if event_type == "saccade" and coordinate_members else None,
                    "coordinate_space": "action_camera_pixel" if event_type in {"fixation", "saccade"} and coordinate_members else None,
                    "projection_status": status,
                    "projection_reason": reason or transfer_mapping_reason,
                    "transfer_fixation_id": ",".join(transfer_fixation_ids),
                    "transfer_match_confidence": transfer_match_confidence,
                    "transfer_track_confidence": transfer_track_confidence,
                    "transfer_mapping_confidence": transfer_mapping_confidence,
                    "transfer_confidence_level": transfer_confidence_level,
                    "transfer_mapping_reason": transfer_mapping_reason,
                    "transfer_manual_review_required": transfer_manual_review_required,
                    "transfer_evidence_backed": transfer_evidence_backed,
                }
            )
            result.append(projected)
        return result

    def _write_bundle(
        self,
        *,
        staging: Path,
        action_video: Path,
        scene_gaze_path: Path,
        transformed_table: pa.Table,
        event_dir: Path,
        events_table: pa.Table,
        membership_table: pa.Table,
        projected_events: list[dict[str, Any]],
        gaze_rows: list[dict[str, Any]],
        source_id: str,
        revision_id: str,
        descriptor: ExternalAnalysisSourceDescriptor,
        transfer: Path,
        transfer_manifest: dict[str, Any],
        mapping_provenance: dict[str, Any],
        snapshot: dict[str, Any],
        action_info: dict[str, Any],
        pts_map: ActionPtsFrameMap,
        mapped_count: int,
        unmapped_count: int,
        operator: str,
        event_source_kind: str,
        event_source_id: str,
        event_source_lineage: Mapping[str, Any],
    ) -> None:
        staging.mkdir(parents=True, exist_ok=True)
        video_dir = staging / "video"
        video_dir.mkdir(parents=True, exist_ok=True)
        publication = _publish_action_video(action_video, video_dir / "action.mp4")
        storage_mode = publication.storage_mode
        mapping_provenance_path = transfer / "mapping_provenance.json"
        has_mapping_provenance = mapping_provenance_path.is_file()
        if has_mapping_provenance:
            shutil.copy2(mapping_provenance_path, staging / "mapping_provenance.json")
        shutil.copy2(scene_gaze_path, staging / "scene_gaze_samples.parquet")
        pq.write_table(transformed_table, staging / "gaze_samples.parquet", compression="snappy")

        # Keep the original event-run artifacts as a read-only audit snapshot,
        # then write source-effective projected artifacts at the source root.
        original_event_dir = staging / "event_input"
        shutil.copytree(event_dir, original_event_dir)
        pq.write_table(transformed_table, staging / "gaze_samples_labeled.parquet", compression="snappy")
        labeled = pq.read_table(staging / "gaze_samples_labeled.parquet")
        labels = _label_samples_by_event(
            projected_events, _read_table_rows(event_dir / "sample_membership.parquet")
        )
        sample_ids = [_integer(row.get("sample_id")) for row in gaze_rows]
        label_types = [labels.get(sample_id, (None, None))[0] if sample_id is not None else None for sample_id in sample_ids]
        label_indexes = [labels.get(sample_id, (None, None))[1] if sample_id is not None else None for sample_id in sample_ids]
        for name in ("event_type", "event_index"):
            if name in labeled.column_names:
                labeled = labeled.drop_columns([name])
        labeled = labeled.append_column("event_type", pa.array(label_types, type=pa.string()))
        labeled = labeled.append_column("event_index", pa.array(label_indexes, type=pa.int64()))
        pq.write_table(labeled, staging / "gaze_samples_labeled.parquet", compression="snappy")

        projected_events_table = _projected_event_table(events_table, projected_events)
        pq.write_table(projected_events_table, staging / "events.parquet", compression="snappy")
        if event_source_kind == "vendor_native_fallback":
            # Keep both the source-effective projected table and the original
            # deterministic native-event table.  The latter is the auditable
            # fallback input; neither file represents a local EVT run.
            pq.write_table(events_table, staging / "vendor_events.parquet", compression="snappy")
            shutil.copy2(event_dir / "vendor_event_crosswalk.csv", staging / "vendor_event_crosswalk.csv")
            shutil.copy2(event_dir / "lineage.json", staging / "vendor_event_lineage.json")
        # Membership is an identity relation, not a projected-time relation;
        # copying it byte-for-byte is the strongest guarantee that event IDs and
        # memberships survive the source clone.
        shutil.copy2(event_dir / "sample_membership.parquet", staging / "sample_membership.parquet")

        self._write_typed_event_csvs(staging, projected_events)
        self._write_gaze_csv(staging / "gaze.csv", gaze_rows)
        _write_csv(
            staging / "event_time_projection.csv",
            projected_events,
            (
                "event_id", "event_type", "scene_onset_us", "scene_offset_us",
                "action_onset_us", "action_offset_us", "action_frame_start",
                "action_frame_end", "projection_status", "projection_reason",
                "transfer_mapping_confidence", "transfer_confidence_level",
                "transfer_manual_review_required", "transfer_evidence_backed",
                "transfer_mapping_reason",
            ),
        )
        # AOI consumers historically read ``fixation_transfer.csv``.  Keep a
        # source-local compatibility artifact, but derive it from the pinned
        # event crosswalk and projected gaze rather than creating new
        # fixation IDs or clustering a contiguous valid-gaze run.
        _write_csv(
            staging / "fixation_transfer.csv",
            (
                {
                    **event,
                    "mapping_status": event.get("projection_status"),
                    "mapping_method": "event_member_transfer",
                    "mapping_confidence": event.get("transfer_mapping_confidence"),
                    "confidence_level": event.get("transfer_confidence_level"),
                    "manual_review_required": event.get("transfer_manual_review_required"),
                    "evidence_backed": event.get("transfer_evidence_backed"),
                    "mapping_reason": event.get("transfer_mapping_reason"),
                    "match_confidence_median": event.get("transfer_match_confidence"),
                    "track_confidence_median": event.get("transfer_track_confidence"),
                    "reason": event.get("projection_reason"),
                }
                for event in projected_events
                if str(event.get("event_type") or "").casefold() == "fixation"
            ),
            (
                "event_id", "event_type", "transfer_fixation_id", "scene_onset_us", "scene_offset_us",
                "action_onset_us", "action_offset_us", "action_frame_start", "action_frame_end",
                "position_x", "position_y", "coordinate_space", "mapping_status", "mapping_method",
                "mapping_confidence", "confidence_level", "manual_review_required", "evidence_backed", "mapping_reason",
                "match_confidence_median", "track_confidence_median", "reason",
            ),
        )
        _write_csv(
            staging / "action_pts_frame_map.csv",
            (
                {"frame_index": frame, "frame_time_us": time_us, "source": pts_map.source}
                for frame, time_us in zip(pts_map.frames, pts_map.times_us)
            ),
            ("frame_index", "frame_time_us", "source"),
        )

        # ``action_info["sha256"]`` is the cached fingerprint of the real file.
        action_info = {
            **action_info,
            "path": VIDEO_LINK_ARTIFACT,
            "storage_mode": storage_mode,
            "storage_fallback_reason": publication.fallback_reason,
        }
        low_confidence_gaze_count = sum(
            bool(row.get("mapping_manual_review_required")) for row in gaze_rows
        )
        evidence_backed_gaze_count = sum(
            bool(row.get("mapping_evidence_backed")) for row in gaze_rows
        )
        low_confidence_fixation_count = sum(
            bool(event.get("transfer_manual_review_required"))
            for event in projected_events
            if str(event.get("event_type") or "").casefold() == "fixation"
        )
        artifacts = {
            "video": "video/action.mp4",
            "scene_gaze_samples": "scene_gaze_samples.parquet",
            "gaze_parquet": "gaze_samples.parquet",
            "gaze_labeled_parquet": "gaze_samples_labeled.parquet",
            "gaze_csv": "gaze.csv",
            "events_parquet": "events.parquet",
            "sample_membership_parquet": "sample_membership.parquet",
            "fixations_csv": "fixations.csv",
            "fixation_transfer_csv": "fixation_transfer.csv",
            "saccades_csv": "saccades.csv",
            "blinks_csv": "blinks.csv",
            "events_csv": "events.csv",
            "event_time_projection_csv": "event_time_projection.csv",
            "action_pts_frame_map_csv": "action_pts_frame_map.csv",
            "event_input_dir": "event_input",
            "alignment_snapshot_json": "temporal_alignment_snapshot.json",
            "source_video_snapshot_json": "source_video_snapshot.json",
        }
        if has_mapping_provenance:
            artifacts["mapping_provenance_json"] = "mapping_provenance.json"
        # The scene frame -> action frame table the gaze transfer used. Readers
        # map other scene-clock data (GPS points, display fill) with it.
        frame_sync_map_path = transfer / "frame_sync_map.csv"
        if frame_sync_map_path.is_file():
            shutil.copy2(frame_sync_map_path, staging / "frame_sync_map.csv")
            artifacts["frame_sync_map_csv"] = "frame_sync_map.csv"
        if event_source_kind == "vendor_native_fallback":
            artifacts.update(
                {
                    "vendor_events_parquet": "vendor_events.parquet",
                    "vendor_event_crosswalk_csv": "vendor_event_crosswalk.csv",
                    "vendor_event_lineage_json": "vendor_event_lineage.json",
                }
            )
        shutil.copy2(transfer / "temporal_alignment_snapshot.json", staging / "temporal_alignment_snapshot.json")
        source_video_snapshot = {
            "schema_version": SCHEMA_VERSION,
            "project_id": descriptor.project_id,
            "recording_id": descriptor.recording_id,
            "scene": {"path": str(self._find_scene_video(self._store.recording_path(descriptor.project_id, descriptor.recording_id)) or "")},
            "action": action_info,
            "raw_source_read_only": True,
        }
        (staging / "source_video_snapshot.json").write_text(
            json.dumps(source_video_snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        lineage = {
            "parent_source_id": descriptor.parent_source_id,
            "alignment_id": descriptor.alignment_id,
            "transfer_run_id": descriptor.transfer_run_id,
            "transfer_artifact_directory": transfer.name,
            "event_run_id": descriptor.event_run_id or None,
            "event_source_kind": event_source_kind,
            "event_source_id": event_source_id,
            "event_source_lineage": dict(event_source_lineage),
            "action_video_sha256": action_info["sha256"],
            "action_pts_frame_map_sha256": _sha256(staging / "action_pts_frame_map.csv"),
            "alignment_snapshot_sha256": _sha256(staging / "temporal_alignment_snapshot.json"),
            "transfer_manifest_sha256": _sha256(transfer / "manifest.json"),
            "mapping_provenance_sha256": (
                _sha256(mapping_provenance_path) if has_mapping_provenance else ""
            ),
            "event_input_artifact_sha256": {
                str(path.relative_to(staging / "event_input")): _sha256(path)
                for path in (staging / "event_input").rglob("*")
                if path.is_file()
            },
        }
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "builder_version": BUILDER_VERSION,
            "source_id": source_id,
            "source_revision_id": revision_id,
            "source_kind": "synced_external",
            "status": "READY",
            "project_id": descriptor.project_id,
            "recording_id": descriptor.recording_id,
            "parent_source_id": descriptor.parent_source_id,
            "created_at_utc": _utc_now(),
            "display_name": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "External camera · full synced analysis source")),
            "video": action_info,
            "lineage": lineage,
            "alignment": {
                "alignment_id": descriptor.alignment_id,
                "formula": "action_time = alpha * scene_time + beta",
                "alpha": snapshot.get("time_map", {}).get("alpha"),
                "beta_sec": snapshot.get("time_map", {}).get("beta_sec"),
                "snapshot": "temporal_alignment_snapshot.json",
            },
            "transfer": {
                "transfer_run_id": descriptor.transfer_run_id,
                "output_dir_name": transfer.name,
                "manifest": "transfer_manifest.json",
            },
            "mapping": {
                "phase": str(mapping_provenance.get("mapping_phase") or "legacy"),
                "mode": str(mapping_provenance.get("mapping_mode") or "legacy_anchor_tracking"),
                "algorithm": str(mapping_provenance.get("algorithm") or "unknown"),
                "provenance": "mapping_provenance.json" if has_mapping_provenance else None,
            },
            "event": {
                # A blank event_run_id is intentional for the source-local
                # vendor fallback; only EventService may mint a local run.
                "event_run_id": descriptor.event_run_id or None,
                "event_projection_id": f"event_projection:{revision_id}",
                "identity_preserved": True,
                "membership_preserved": True,
                "event_projection": "event_time_projection.csv",
                "source_kind": event_source_kind,
                "source_id": event_source_id,
                "source_lineage": dict(event_source_lineage),
            },
            "coordinates": {
                "effective_space": "action_camera_pixel",
                "scene_audit_columns": ["scene_gaze_x_px", "scene_gaze_y_px", "scene_timestamp_us"],
                "unmapped_coordinates_are_null": True,
            },
            "artifacts": artifacts,
            "gaze_capabilities": ["raw_gaze", "action_gaze", "fixation_transfer", "event_membership"],
            "event_capabilities": (
                ["vendor_native_fallback", "event_time_projection", "fixation", "saccade", "blink"]
                if event_source_kind == "vendor_native_fallback"
                else ["event_run", "event_time_projection", "fixation", "saccade", "blink"]
            ),
            "counts": {
                "gaze_samples": len(gaze_rows),
                "mapped_gaze_samples": mapped_count,
                "unmapped_gaze_samples": unmapped_count,
                "low_confidence_gaze_samples": low_confidence_gaze_count,
                "evidence_backed_gaze_samples": evidence_backed_gaze_count,
                "events": len(projected_events),
                "fixations": sum(str(e.get("event_type") or "").casefold() == "fixation" for e in projected_events),
                "low_confidence_fixations": low_confidence_fixation_count,
                "saccades": sum(str(e.get("event_type") or "").casefold() == "saccade" for e in projected_events),
                "blinks": sum(str(e.get("event_type") or "").casefold() == "blink" for e in projected_events),
            },
            "qa": {
                "status": "PASS",
                "verdict": "READY",
                "mapped_gaze_count": mapped_count,
                "unmapped_gaze_count": unmapped_count,
                "low_confidence_gaze_count": low_confidence_gaze_count,
                "evidence_backed_gaze_count": evidence_backed_gaze_count,
                "low_confidence_fixation_count": low_confidence_fixation_count,
                "event_identity_preserved": True,
                "event_membership_preserved": True,
                "pts_frame_map_available": True,
            },
            "provenance": {
                "raw_source_read_only": True,
                "spatial_mapping_implementation": (
                    "software/src/headgaze_v01/application/gaze_transfer_pipeline.py"
                    if has_mapping_provenance
                    else "legacy transfer artifact"
                ),
                "spatial_mapping_algorithm": str(
                    mapping_provenance.get("algorithm") or "unknown"
                ),
                "mapping_phase": str(
                    mapping_provenance.get("mapping_phase") or "legacy"
                ),
                "mapping_mode": str(
                    mapping_provenance.get("mapping_mode") or "legacy_anchor_tracking"
                ),
                "mapping_provenance": (
                    "mapping_provenance.json" if has_mapping_provenance else None
                ),
                "temporal_mapping": "SceneToActionTransform",
                "coordinate_space": "action_camera_pixel",
                "artifact_files_sha256": {},
                "source_schema_version": "canonical-gaze+action-projection/v1",
                "operator": operator,
                "event_identity_source": event_source_kind,
                "event_lineage": dict(event_source_lineage),
            },
        }
        # Snapshot the transfer manifest inside the source so its lineage is
        # self-contained and does not depend on a mutable external directory.
        (staging / "transfer_manifest.json").write_text(
            json.dumps(transfer_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        manifest["artifacts"]["transfer_manifest_json"] = "transfer_manifest.json"
        manifest["provenance"]["artifact_files_sha256"] = self._artifact_hashes(
            staging, video_sha256=str(action_info["sha256"]), video_source=action_video
        )
        (staging / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @staticmethod
    def _find_scene_video(recording: Path) -> Path | None:
        for name in ("sceneview.mp4", "scene_video.mp4", "scene.mp4", "world.mp4"):
            candidate = recording / "source" / name
            if candidate.is_file():
                return candidate
        return None

    @staticmethod
    def _artifact_hashes(
        root: Path, *, video_sha256: str = "", video_source: Path | None = None
    ) -> dict[str, str]:
        result = {}
        video_link = root / "video" / "action.mp4"
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.name in {"manifest.json", "READY", "READY.tmp"}:
                continue
            if path == video_link and (
                path.is_symlink() or _is_hard_link_to(path, video_source)
            ):
                # Hashing through the link (or the shared inode of a hard link)
                # would re-read the original recording.
                if not video_sha256:
                    raise ExternalSourceBlocked("linked action video has no fingerprint")
                result[path.relative_to(root).as_posix()] = video_sha256
                continue
            result[path.relative_to(root).as_posix()] = _sha256(path)
        return result

    def _validate_staging(
        self,
        staging: Path,
        result: dict[str, Any],
        *,
        cache_dir: Path | None = None,
        video_source: Path | None = None,
    ) -> None:
        required = (
            "manifest.json", "gaze_samples.parquet", "gaze_samples_labeled.parquet",
            "scene_gaze_samples.parquet", "events.parquet", "sample_membership.parquet",
            "fixations.csv", "saccades.csv", "blinks.csv", "events.csv",
            "event_time_projection.csv", "action_pts_frame_map.csv",
            "temporal_alignment_snapshot.json", "source_video_snapshot.json",
            "video/action.mp4",
        )
        missing = [name for name in required if not (staging / name).is_file()]
        if missing:
            raise ExternalSourceBlocked(f"staging output missing artifacts: {', '.join(missing)}")
        manifest = _read_json(staging / "manifest.json")
        if manifest.get("status") != "READY" or manifest.get("source_kind") != "synced_external":
            raise ExternalSourceBlocked("staging manifest is not a READY synced_external manifest")
        if manifest.get("parent_source_id") != "original_scene":
            raise ExternalSourceBlocked("staging manifest has an invalid parent source")
        checksums = (manifest.get("provenance") or {}).get("artifact_files_sha256")
        if not isinstance(checksums, dict):
            raise ExternalSourceBlocked("staging manifest has no artifact checksum map")
        # Keys are POSIX. Older Windows builds wrote backslash keys, so normalise
        # once here; messages then read the same on every host.
        checksums = {str(key).replace("\\", "/"): value for key, value in checksums.items()}
        for relative, expected in checksums.items():
            path = staging / relative
            if path == staging / "video" / "action.mp4" and path.is_symlink():
                if not _linked_video_matches(path, str(expected), cache_dir):
                    raise ExternalSourceBlocked(f"staging artifact checksum failed: {relative}")
                continue
            if path == staging / "video" / "action.mp4" and _is_hard_link_to(path, video_source):
                # Same inode as the source: verify the source's cached fingerprint.
                if video_sha256_fingerprint(video_source, cache_dir) != str(expected):
                    raise ExternalSourceBlocked(f"staging artifact checksum failed: {relative}")
                continue
            if not path.is_file() or _sha256(path) != expected:
                raise ExternalSourceBlocked(f"staging artifact checksum failed: {relative}")
        if result.get("total_samples", 0) <= 0:
            raise ExternalSourceBlocked("staging source has no gaze samples")
        if result.get("total_events", 0) <= 0:
            raise ExternalSourceBlocked("staging source has no events")
        parity = result.get("_staging_parity")
        if not isinstance(parity, Mapping):
            raise ExternalSourceBlocked("staging source has no parity contract")
        self._validate_staging_parity(staging, parity)

    @staticmethod
    def _write_gaze_csv(path: Path, rows: list[dict[str, Any]]) -> None:
        if not rows:
            _write_csv(path, [], ("sample_id",))
            return
        columns = [
            "sample_id", "scene_timestamp_us", "action_timestamp_us", "action_time_us",
            "action_frame_index", "action_frame_timestamp_us", "scene_gaze_x_px",
            "scene_gaze_y_px", "action_gaze_x_px", "action_gaze_y_px", "gaze_valid",
            "coordinate_space", "mapping_status", "mapping_method", "mapping_reason",
            "mapping_confidence", "mapping_confidence_level", "mapping_manual_review_required",
            "mapping_evidence_backed", "evidence_backed",
            "mapping_match_confidence", "mapping_track_confidence",
            "transfer_fixation_id", "transfer_valid", "transfer_reason",
        ]
        _write_csv(path, rows, columns)

    @staticmethod
    def _write_typed_event_csvs(root: Path, events: list[dict[str, Any]]) -> None:
        fixations = [event for event in events if str(event.get("event_type") or "").casefold() == "fixation"]
        saccades = [event for event in events if str(event.get("event_type") or "").casefold() == "saccade"]
        blinks = [event for event in events if str(event.get("event_type") or "").casefold() == "blink"]
        _write_csv(root / "fixations.csv", fixations, (
            "event_id", "event_type", "scene_onset_us", "scene_offset_us", "onset_us", "offset_us",
            "duration_us", "position_x", "position_y", "coordinate_space", "action_frame_start",
            "action_frame_end", "projection_status", "projection_reason",
        ))
        _write_csv(root / "saccades.csv", saccades, (
            "event_id", "event_type", "scene_onset_us", "scene_offset_us", "onset_us", "offset_us",
            "duration_us", "start_x", "start_y", "end_x", "end_y", "coordinate_space",
            "action_frame_start", "action_frame_end", "projection_status", "projection_reason",
            "amplitude", "amplitude_unit", "peak_velocity", "peak_velocity_unit", "kinematics_source",
        ))
        _write_csv(root / "blinks.csv", blinks, (
            "event_id", "event_type", "scene_onset_us", "scene_offset_us", "onset_us", "offset_us",
            "duration_us", "action_frame_start", "action_frame_end", "projection_status", "projection_reason",
        ))
        consolidated = []
        for event in events:
            consolidated.append(
                {
                    **event,
                    "frame_start": event.get("action_frame_start"),
                    "frame_end": event.get("action_frame_end"),
                }
            )
        _write_csv(root / "events.csv", consolidated, (
            "event_id", "event_type", "scene_onset_us", "scene_offset_us", "onset_us", "offset_us",
            "duration_us", "frame_start", "frame_end", "position_x", "position_y", "start_x", "start_y",
            "end_x", "end_y", "coordinate_space", "projection_status", "projection_reason",
        ))


def _read_table_rows(path: Path) -> list[dict[str, Any]]:
    try:
        return pq.read_table(path).to_pylist()
    except Exception:
        return []


_LABEL_EVENT_TYPES = frozenset({"fixation", "saccade", "blink"})


def _label_samples_by_event(
    projected_events: Iterable[Mapping[str, Any]],
    membership_rows: Iterable[Mapping[str, Any]],
) -> dict[int, tuple[str, int | None]]:
    """Map each member sample_id to its (event_type, per-type index) label.

    Events are visited in (scene onset, event_id) order, so a sample that
    belongs to several events keeps the label of the last one visited. The
    membership table is indexed once; members keep their file row order.
    """
    members_by_event: dict[str, list[int]] = {}
    for membership in membership_rows:
        sample_id = _integer(membership.get("sample_id"))
        if sample_id is None:
            continue
        members_by_event.setdefault(str(membership.get("event_id") or ""), []).append(sample_id)
    labels: dict[int, tuple[str, int | None]] = {}
    counters: dict[str, int] = {}
    ordered = sorted(
        projected_events,
        key=lambda row: (_integer(row.get("scene_onset_us")) or 0, str(row.get("event_id") or "")),
    )
    for event in ordered:
        event_id = str(event.get("event_id") or "")
        event_type = str(event.get("event_type") or "")
        if event_type in _LABEL_EVENT_TYPES:
            counters[event_type] = counters.get(event_type, 0) + 1
            index: int | None = counters[event_type]
        else:
            index = None
        for sample_id in members_by_event.get(event_id, ()):
            labels[sample_id] = (event_type, index)
    return labels


def _median(values: Iterable[float | None]) -> float | None:
    ordered = sorted(value for value in values if value is not None)
    if not ordered:
        return None
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _projected_event_table(original: pa.Table, rows: list[dict[str, Any]]) -> pa.Table:
    """Create an event table preserving original columns and adding projection fields."""
    output = original
    for name in ("onset_us", "offset_us", "duration_us"):
        values = [row.get(name) for row in rows]
        output = _append_or_replace_plain(output, name, values, pa.int64())
    for name, data_type in (
        ("scene_onset_us", pa.int64()), ("scene_offset_us", pa.int64()),
        ("action_onset_us", pa.int64()), ("action_offset_us", pa.int64()),
        ("action_frame_start", pa.int64()), ("action_frame_end", pa.int64()),
        ("position_x", pa.float64()), ("position_y", pa.float64()),
        ("start_x", pa.float64()), ("start_y", pa.float64()),
        ("end_x", pa.float64()), ("end_y", pa.float64()),
        ("coordinate_space", pa.string()), ("projection_status", pa.string()),
        ("projection_reason", pa.string()),
        ("transfer_fixation_id", pa.string()),
        ("transfer_match_confidence", pa.float64()),
        ("transfer_track_confidence", pa.float64()),
        ("transfer_mapping_confidence", pa.float64()),
        ("transfer_confidence_level", pa.string()),
        ("transfer_mapping_reason", pa.string()),
        ("transfer_manual_review_required", pa.bool_()),
        ("transfer_evidence_backed", pa.bool_()),
    ):
        output = _append_or_replace_plain(output, name, [row.get(name) for row in rows], data_type)
    return output


__all__ = [
    "ActionPtsFrameMap",
    "BUILDER_VERSION",
    "ExternalAnalysisSourceBuilder",
    "ExternalAnalysisSourceDescriptor",
    "SCHEMA_VERSION",
    "SceneToActionTransform",
]
