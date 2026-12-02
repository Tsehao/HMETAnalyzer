from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from pathlib import Path
import tempfile
import threading
from dataclasses import dataclass
import pyarrow.parquet as pq


from headgaze_v01.api.contracts import (
    GetSyncOverlayWindowRequest,
    GetSyncPreviewSettingsRequest,
    ListSyncPreviewRecordingChoicesRequest,
    ListSyncPreviewSourcesRequest,
    SaveSyncPreviewSettingsRequest,
    SyncOverlaySampleDTO,
    SyncOverlayWindowResponse,
    SyncPreviewSettingsDTO,
    SyncPreviewRecordingChoiceDTO,
    SyncPreviewRecordingChoiceListResponse,
    SyncPreviewSourceDTO,
    SyncPreviewSourceListResponse,
    SyncTimelineEntryDTO,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.event_input_resolution import (
    EventInputStructureError,
    resolve_frame_mapping,
)
from headgaze_v01.application.media_resolver import (
    iter_external_video_candidates,
    stems_from_provider,
)
from headgaze_v01.application.sync_artifact_queries import (
    has_completed_sync_gaze_transfer,
)
from headgaze_v01.application.relative_media import (
    load_relative_media_manifest,
    relative_source_identity_status,
    resolve_declared_media_path,
)
from headgaze_v01.domain.manifests import (
    RelativeMediaFileRecord,
    RelativeMediaManifest,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.media_probe import (
    FrameCountPolicy,
    MediaInfo,
    display_dimensions,
    probe_media_file,
)

logger = logging.getLogger(__name__)


_RESERVED_RECORDING_DIRECTORY_NAMES = frozenset({"projects", "recordings"})
# The previous metadata schema could retain the codec time base (1000 ticks/s)
# as ``fps`` for VFR cameras.  Invalidate those derived cache entries so the
# corrected media probe can supply the average display rate at runtime.  This
# does not rewrite any formal project or alignment artifact.
_VIDEO_METADATA_CACHE_SCHEMA_VERSION = 2
_INVALID_CACHE_VALUE = object()
_EXACT_FRAME_COUNT_SOURCES = frozenset(
    {"ffprobe_nb_frames", "ffprobe_count_frames", "import_manifest"}
)


@dataclass(frozen=True)
class _PreparedVideoMetadata:
    media_info: MediaInfo
    video_sha256: str
    total_frames: int
    frame_count_source: str | None
    frame_count_exact: bool


def _is_sha256_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _is_recording_directory(path: Path) -> bool:
    """Return whether a direct child of ``recordings/`` can be a recording.

    The V01 workspace stores project and staging directories next to the
    recording packages in some legacy/import layouts.  Sync preview must not
    expose those workspace containers as unavailable recordings, while still
    keeping real-but-incomplete recordings visible for the UI to gray out.
    """

    if (
        path.name.startswith(".")
        or path.name.casefold() in _RESERVED_RECORDING_DIRECTORY_NAMES
    ):
        return False

    # A nested project package is a workspace artifact, not a recording.  Do
    # not use a manifest/video requirement here: incomplete recordings are
    # intentionally returned so callers can show them as unavailable.
    return not (path / "project.json").is_file() and not (path / "recordings").is_dir()


def _recording_media_file(recording_path: Path, candidate: Path) -> Path | None:
    """Return the project-side logical path for an ordinary file or declared link."""

    try:
        if candidate.is_symlink():
            relative = candidate.relative_to(recording_path).as_posix()
            if resolve_declared_media_path(recording_path, relative) is None:
                return None
            # Keep the project-side path so callers retain manifest context and
            # persisted identities remain portable when the common root moves.
            return candidate
        return candidate if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def _declared_media_entry(
    recording_path: Path,
    candidate: Path,
    *,
    manifest: RelativeMediaManifest | None = None,
) -> tuple[RelativeMediaFileRecord, Path] | None:
    try:
        relative = candidate.relative_to(recording_path).as_posix()
    except ValueError:
        return None
    manifest = (
        manifest
        if manifest is not None
        else load_relative_media_manifest(recording_path)
    )
    if manifest is None:
        return None
    entry = next(
        (item for item in manifest.files if item.project_relative_path == relative),
        None,
    )
    resolved_link = resolve_declared_media_path(
        recording_path, relative, relative_manifest=manifest
    )
    if entry is None or resolved_link is None:
        return None
    # A stale provenance declaration never prevents reading linked media.
    try:
        target_stat = resolved_link.stat()
        if (
            target_stat.st_size != entry.observed_size_bytes
            or target_stat.st_mtime_ns != entry.observed_mtime_ns
            or resolved_link.resolve()
            != (recording_path / entry.source_relative_path).resolve()
        ):
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return entry, resolved_link



_GLOBAL_VIDEO_HASH_CACHE: dict[tuple[str, int, int], str] = {}
_GLOBAL_VIDEO_HASH_LOCK = threading.Lock()
_GLOBAL_VIDEO_HASH_LOCKS_GUARD = threading.Lock()
_GLOBAL_VIDEO_HASH_LOCKS: dict[str, threading.Lock] = {}
_GLOBAL_VIDEO_METADATA_LOCKS_GUARD = threading.Lock()
_GLOBAL_VIDEO_METADATA_LOCKS: dict[str, threading.Lock] = {}

_GLOBAL_SOURCES_CACHE: dict[tuple[str, str, tuple[object, ...]], SyncPreviewSourceListResponse] = {}
_GLOBAL_SOURCES_CACHE_GUARD = threading.Lock()
_GLOBAL_SOURCES_LOCKS: dict[tuple[str, str], threading.Lock] = {}


class SyncPreviewService:
    """Service handling scene-video discovery, metadata probing, frame-aligned gaze/event overlays, and settings."""

    def __init__(self, store: FilesystemStore) -> None:
        self._store = store
        # Full-file hashes are required for revision identity.  Keep a small
        # stat-keyed cache so repeatedly opening the Epoch page does not read
        # a multi-gigabyte scene video when the file has not changed.
        self._video_hash_cache = _GLOBAL_VIDEO_HASH_CACHE
        self._video_hash_lock = _GLOBAL_VIDEO_HASH_LOCK
        self._video_hash_locks_guard = _GLOBAL_VIDEO_HASH_LOCKS_GUARD
        self._video_hash_locks = _GLOBAL_VIDEO_HASH_LOCKS
        # Catalog construction probes media and reads a participant column for
        # every recording.  Cache the immutable response by cheap recording
        # package stat metadata; event/source files changing under a package
        # update the signature and invalidate the entry automatically.
        self._sources_cache_guard = _GLOBAL_SOURCES_CACHE_GUARD
        self._sources_cache = _GLOBAL_SOURCES_CACHE
        self._sources_locks = _GLOBAL_SOURCES_LOCKS
        # Settings batch B: bootstrap installs a live provider so the saved
        # search-name list (and the auto-discover toggle) reaches the shared
        # resolver used by the recording-choice availability scan.
        self.external_video_stems_provider = None


    @staticmethod
    def _path_stat_signature(path: Path | None) -> tuple[str, int, int] | None:
        if path is None:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        return (str(path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))

    def _recordings_signature(
        self,
        recordings_dir: Path,
    ) -> tuple[object, ...]:
        """Build a cheap invalidation key without reading recording payloads."""
        parts: list[object] = [self._path_stat_signature(recordings_dir)]
        if not recordings_dir.exists():
            return tuple(parts)
        try:
            children = sorted(recordings_dir.iterdir())
        except OSError:
            logger.debug(
                "sync_preview.service recordings signature degraded: "
                "reason=recordings_dir_unscannable recordings_dir=%s",
                recordings_dir,
                exc_info=True,
            )
            return tuple(parts)
        for rec_path in children:
            if not rec_path.is_dir() or not _is_recording_directory(rec_path):
                continue
            canonical_gaze = rec_path / "gaze_samples.parquet"
            if not canonical_gaze.exists():
                canonical_gaze = rec_path / "canonical" / "gaze_samples.parquet"
            video_file = rec_path / "source" / "sceneview.mp4"
            if not video_file.exists():
                video_file = rec_path / "sceneview.mp4"
            event_dirs = tuple(
                self._path_stat_signature(rec_path / relative)
                for relative in ("derived/events", "derived/event_runs")
            )
            parts.append(
                (
                    rec_path.name,
                    self._path_stat_signature(rec_path),
                    self._path_stat_signature(canonical_gaze),
                    self._path_stat_signature(video_file),
                    event_dirs,
                )
            )
        return tuple(parts)

    def _sources_lock(self, project_root: str, project_id: str) -> threading.Lock:
        lock_key = (project_root, project_id)
        with self._sources_cache_guard:
            return self._sources_locks.setdefault(lock_key, threading.Lock())

    def list_sources(self, request: ListSyncPreviewSourcesRequest) -> SyncPreviewSourceListResponse:
        recordings_dir = self._store.recordings_dir(request.project_id)
        project_root = str(self._store.project_path(request.project_id).resolve())
        with self._sources_lock(project_root, request.project_id):
            cache_key = (
                project_root,
                request.project_id,
                self._recordings_signature(recordings_dir),
            )
            with self._sources_cache_guard:
                cached = self._sources_cache.get(cache_key)
            if cached is not None:
                return cached.model_copy(deep=True)

            sources: list[SyncPreviewSourceDTO] = []
            if recordings_dir.exists():
                for rec_path in sorted(recordings_dir.iterdir()):
                    if not rec_path.is_dir() or not _is_recording_directory(rec_path):
                        continue
                    sources.append(
                        self._build_recording_source(
                            project_id=request.project_id,
                            recording_id=rec_path.name,
                            recording_path=rec_path,
                        )
                    )

            response = SyncPreviewSourceListResponse(sources=sources)
            with self._sources_cache_guard:
                # Keep only the latest signature for this project.
                for old_key in tuple(self._sources_cache):
                    if (
                        old_key[:2] == (project_root, request.project_id)
                        and old_key != cache_key
                    ):
                        self._sources_cache.pop(old_key, None)
                self._sources_cache[cache_key] = response
            return response.model_copy(deep=True)

    def list_recording_choices(
        self,
        request: ListSyncPreviewRecordingChoicesRequest,
    ) -> SyncPreviewRecordingChoiceListResponse:
        """Return selector availability without preparing scene-video metadata.

        This API is intentionally separate from ``list_sources``: playback and
        alignment consumers continue to receive complete source descriptors,
        while recording browsers need only filesystem-level availability.
        """

        recordings_dir = self._store.recordings_dir(request.project_id)
        try:
            canonical_runs_root = self._store.prepare_project_derived_runs(request.project_id)
        except Exception:
            logger.info(
                "sync_preview.service derived-runs canonical root probe failed: "
                "reason=prepare_project_derived_runs project=%s "
                "canonical_sync_mapping_markers_unavailable=True",
                request.project_id,
                exc_info=True,
            )
            canonical_runs_root = None
        try:
            legacy_runs_roots = self._store.legacy_project_derived_runs_roots(request.project_id)
        except Exception:
            logger.debug(
                "sync_preview.service derived-runs legacy roots probe failed: "
                "reason=legacy_project_derived_runs_roots project=%s",
                request.project_id,
                exc_info=True,
            )
            legacy_runs_roots = ()
        choices: list[SyncPreviewRecordingChoiceDTO] = []
        if recordings_dir.exists():
            for recording_path in sorted(recordings_dir.iterdir()):
                if (
                    not recording_path.is_dir()
                    or not _is_recording_directory(recording_path)
                ):
                    continue
                choice = self._build_recording_choice(
                    project_id=request.project_id,
                    recording_id=recording_path.name,
                    recording_path=recording_path,
                )
                external_sync_roots = [
                    root / recording_path.name / "sync"
                    for root in legacy_runs_roots
                ]
                if canonical_runs_root is not None:
                    external_sync_roots.insert(
                        0, canonical_runs_root / recording_path.name / "sync"
                    )
                if not choice.mapping_available and any(
                    (root / "motion_dtw" / "alignment_result.json").is_file()
                    or (root / "motion_dtw" / "gaze_transfer").is_dir()
                    or (root / "gaze_transfer").is_dir()
                    for root in external_sync_roots
                ):
                    choice = choice.model_copy(update={"mapping_available": True})
                sync_transfer_available = has_completed_sync_gaze_transfer(
                    self._store,
                    request.project_id,
                    recording_path.name,
                    recording_path,
                    canonical_runs_root,
                )
                if sync_transfer_available != choice.sync_transfer_available:
                    choice = choice.model_copy(
                        update={"sync_transfer_available": sync_transfer_available}
                    )
                choices.append(choice)
        return SyncPreviewRecordingChoiceListResponse(choices=choices)

    def _build_recording_choice(
        self,
        *,
        project_id: str,
        recording_id: str,
        recording_path: Path,
    ) -> SyncPreviewRecordingChoiceDTO:
        """Build a cheap selector row from manifests and artifact markers."""

        display_label = recording_id
        manifest_path = recording_path / "manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(manifest, dict):
                    display_label = str(
                        manifest.get("participant_id")
                        or manifest.get("display_label")
                        or recording_id
                    )
            except (OSError, TypeError, ValueError):
                pass

        source_dir = recording_path / "source"
        strict_scene_paths = (
            source_dir / "sceneview.mp4",
            recording_path / "sceneview.mp4",
        )
        video_available = any(
            _recording_media_file(recording_path, path) is not None
            for path in strict_scene_paths
        )
        scene_video_present = video_available or any(
            _recording_media_file(recording_path, source_dir / name) is not None
            for name in ("scene.mp4", "world.mp4")
        )

        # Shared resolver (settings batch B): unified basenames and
        # extension-case-insensitive matching for external-video presence.
        # A wired stem provider decides both the name list and whether
        # auto-discovery is enabled at all (empty tuple = disabled).
        has_external_video = bool(
            iter_external_video_candidates(
                recording_path,
                stems_from_provider(self.external_video_stems_provider),
            )
        )
        event_run_available = any(
            self._has_visible_child_directory(recording_path / relative)
            for relative in ("derived/events", "derived/event_runs")
        )

        aoi_dir = recording_path / "derived" / "aoi"
        fixation_dir = aoi_dir / "fixation_attribution"
        mapping_available = self._has_any_child(fixation_dir)
        mapping_available = mapping_available or any(
            (aoi_dir / relative).exists()
            for relative in ("review/mapping_graph.json", "masks.parquet")
        )
        sync_dir = recording_path / "derived" / "sync"
        mapping_available = mapping_available or any(
            (sync_dir / relative).exists()
            for relative in (
                "motion_dtw/alignment_result.json",
                "gaze_transfer",
            )
        )

        return SyncPreviewRecordingChoiceDTO(
            project_id=project_id,
            recording_id=recording_id,
            display_label=display_label,
            video_available=video_available,
            scene_video_present=scene_video_present,
            event_run_available=event_run_available,
            has_external_video=has_external_video,
            mapping_available=mapping_available,
            unavailable_reason=(
                None if scene_video_present else "Scene video not found"
            ),
        )

    @staticmethod
    def _has_visible_child_directory(path: Path) -> bool:
        try:
            return path.is_dir() and any(
                child.is_dir() and not child.name.startswith(".")
                for child in path.iterdir()
            )
        except OSError:
            return False

    @staticmethod
    def _has_any_child(path: Path) -> bool:
        try:
            return path.is_dir() and any(path.iterdir())
        except OSError:
            return False

    def get_recording_source(
        self,
        *,
        project_id: str,
        recording_id: str,
    ) -> SyncPreviewSourceDTO:
        """Resolve scene media for one recording without building the project catalog."""
        recording_path = self._store.recording_path(project_id, recording_id)
        if not recording_path.is_dir():
            raise HeadGazeError(
                ErrorCode.RECORDING_NOT_FOUND,
                f"Recording '{recording_id}' not found in project '{project_id}'.",
            )
        return self._build_recording_source(
            project_id=project_id,
            recording_id=recording_id,
            recording_path=recording_path,
        )

    def _build_recording_source(
        self,
        *,
        project_id: str,
        recording_id: str,
        recording_path: Path,
    ) -> SyncPreviewSourceDTO:
        """Build the existing source DTO using metadata scoped to one recording."""
        display_label = recording_id
        relative_manifest = load_relative_media_manifest(recording_path)
        storage_mode = "relative_link" if relative_manifest is not None else "copy_all"
        source_identity_status = (
            relative_source_identity_status(recording_path, relative_manifest)
            if relative_manifest is not None
            else "verified"
        )
        canonical_gaze = recording_path / "gaze_samples.parquet"
        if not canonical_gaze.exists():
            canonical_gaze = recording_path / "canonical" / "gaze_samples.parquet"
        if canonical_gaze.exists():
            try:
                table = pq.read_table(canonical_gaze, columns=["participant_label"])
                if "participant_label" in table.column_names and len(table) > 0:
                    first_val = table["participant_label"][0].as_py()
                    if first_val:
                        display_label = str(first_val)
            except Exception:
                logger.debug(
                    "sync_preview.service participant label unavailable: "
                    "reason=canonical_gaze_unreadable canonical_gaze=%s",
                    canonical_gaze,
                    exc_info=True,
                )

        video_candidates = (
            recording_path / "source" / "sceneview.mp4",
            recording_path / "sceneview.mp4",
        )
        video_file = next(
            (
                resolved
                for candidate in video_candidates
                if (resolved := _recording_media_file(recording_path, candidate)) is not None
            ),
            None,
        )
        if video_file is None:
            return SyncPreviewSourceDTO(
                project_id=project_id,
                recording_id=recording_id,
                display_label=display_label,
                local_video_path="",
                file_name="sceneview.mp4",
                width_px=0,
                height_px=0,
                duration_us=0,
                fps=0.0,
                total_frames=0,
                video_available=False,
                storage_mode=storage_mode,
                source_identity_status=source_identity_status,
                unavailable_reason=(
                    "Scene video link is missing or its source file changed"
                    if any(path.is_symlink() for path in video_candidates)
                    else "Scene video is missing from this recording"
                ),
            )

        # The project-derived metadata cache is scoped by project root,
        # recording and media file signature; this call never visits peers.
        media_metadata = self._get_video_metadata(
            project_id=project_id,
            recording_id=recording_id,
            recording_path=recording_path,
            video_path=video_file,
        )
        event_runs_dir = recording_path / "derived" / "events"
        if not event_runs_dir.exists() or not any(
            child.is_dir() and not child.name.startswith(".")
            for child in event_runs_dir.iterdir()
        ):
            legacy_event_runs_dir = recording_path / "derived" / "event_runs"
            if legacy_event_runs_dir.exists():
                event_runs_dir = legacy_event_runs_dir
        has_event_runs = event_runs_dir.exists() and any(
            child.is_dir() and not child.name.startswith(".")
            for child in event_runs_dir.iterdir()
        )

        probe_result = media_metadata.media_info
        video_sha256 = media_metadata.video_sha256
        fps = probe_result.fps if probe_result.fps and probe_result.fps > 0 else 0.0
        duration_us = int((probe_result.duration_s or 0.0) * 1_000_000)
        display_width, display_height = display_dimensions(probe_result)
        return SyncPreviewSourceDTO(
            project_id=project_id,
            recording_id=recording_id,
            display_label=display_label,
            # Keep the project-side logical path so the manifest remains in
            # scope for later reads and a whole-root move rebinds naturally.
            local_video_path=str(video_file),
            file_name=video_file.name,
            # FFmpeg's raw BGRA decoder applies the source display matrix.
            width_px=display_width or 1920,
            height_px=display_height or 1080,
            duration_us=duration_us,
            fps=fps,
            total_frames=media_metadata.total_frames,
            video_sha256=video_sha256,
            video_available=True,
            event_run_available=has_event_runs,
            frame_count_source=media_metadata.frame_count_source,
            frame_count_exact=media_metadata.frame_count_exact,
            video_fingerprint_source=(
                "sha256_full_file" if len(video_sha256) == 64 else None
            ),
            video_fingerprint_reliable=len(video_sha256) == 64,
            storage_mode=storage_mode,
            source_identity_status=source_identity_status,
        )

    def get_overlay_window(self, request: GetSyncOverlayWindowRequest) -> SyncOverlayWindowResponse:
        rec_path = self._store.recording_path(request.project_id, request.recording_id)
        if not rec_path.exists():
            raise HeadGazeError(ErrorCode.RECORDING_NOT_FOUND, f"Recording '{request.recording_id}' not found.")

        start_frame = max(0, request.start_frame_index)
        frame_count = min(600, max(1, request.frame_count))
        end_frame = start_frame + frame_count

        # Read parquet: check derived/events/{id} first, then derived/event_runs/{id}
        parquet_file = None
        if request.event_run_id:
            candidate1 = rec_path / "derived" / "events" / request.event_run_id / "gaze_samples_labeled.parquet"
            candidate2 = rec_path / "derived" / "event_runs" / request.event_run_id / "gaze_samples_labeled.parquet"
            candidate3 = rec_path / "derived" / "events" / request.event_run_id / "gaze_labeled.parquet"
            if candidate1.exists():
                parquet_file = candidate1
            elif candidate2.exists():
                parquet_file = candidate2
            elif candidate3.exists():
                parquet_file = candidate3
            else:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Event run '{request.event_run_id}' not found in recording '{request.recording_id}'.",
                )
        else:
            canonical1 = rec_path / "gaze_samples.parquet"
            canonical2 = rec_path / "canonical" / "gaze_samples.parquet"
            if canonical1.exists():
                parquet_file = canonical1
            elif canonical2.exists():
                parquet_file = canonical2


        samples: list[SyncOverlaySampleDTO] = []
        timeline: list[SyncTimelineEntryDTO] = []

        if parquet_file and parquet_file.exists():
            import pyarrow.dataset as ds
            import pandas as pd

            dataset = ds.dataset(parquet_file, format="parquet")
            col_names = set(dataset.schema.names)
            frame_col = "scene_frame_index" if "scene_frame_index" in col_names else (
                "frame_index" if "frame_index" in col_names else None
            )
            time_col = "scene_frame_time_us" if "scene_frame_time_us" in col_names else (
                "time_us" if "time_us" in col_names else None
            )
            x_col = "gaze_x_px" if "gaze_x_px" in col_names else (
                "gaze_x" if "gaze_x" in col_names else None
            )
            y_col = "gaze_y_px" if "gaze_y_px" in col_names else (
                "gaze_y" if "gaze_y" in col_names else None
            )
            valid_col = "gaze_valid" if "gaze_valid" in col_names else None
            sample_id_col = "sample_id" if "sample_id" in col_names else None
            event_type_col = "event_type" if "event_type" in col_names else None
            event_idx_col = "event_index" if "event_index" in col_names else None

            # Event artifacts intentionally contain the event labels but do not
            # duplicate the canonical scene-frame mapping.  Resolve the mapping
            # through the shared event-input layer: a strict one-to-one
            # sample_id join, never a guess from sample order or nominal FPS.
            if frame_col is None and request.event_run_id and sample_id_col:
                canonical_path = rec_path / "gaze_samples.parquet"
                if not canonical_path.exists():
                    canonical_path = rec_path / "canonical" / "gaze_samples.parquet"
                canonical_names = set(pq.read_schema(canonical_path).names) if canonical_path.exists() else set()
                if {"sample_id", "scene_frame_index"}.issubset(canonical_names):
                    label_columns = [sample_id_col]
                    for name in (event_type_col, event_idx_col):
                        if name and name not in label_columns:
                            label_columns.append(name)
                    labels_table = pq.read_table(parquet_file, columns=label_columns)
                    canonical_columns = ["sample_id", "scene_frame_index"]
                    for name in ("scene_frame_time_us", "gaze_x_px", "gaze_y_px", "gaze_valid"):
                        if name in canonical_names:
                            canonical_columns.append(name)
                    canonical_table = pq.read_table(canonical_path, columns=canonical_columns)
                    try:
                        mapping = resolve_frame_mapping(labels_table, canonical_table)
                    except EventInputStructureError as exc:
                        raise HeadGazeError(
                            ErrorCode.INVALID_ARGUMENT,
                            f"Overlay frame mapping join rejected: {exc}",
                        ) from exc
                    labels = labels_table.to_pandas()
                    df = labels.merge(mapping.table.to_pandas(), on="sample_id", how="left")
                    mapping_frame_columns = [
                        name for name in mapping.table.column_names if name != "sample_id"
                    ]
                    # Keep sample_id as the join key; drop only the value
                    # columns the mapping table already carried so no suffix
                    # collision can occur.
                    canonical_extra_columns = [
                        name
                        for name in canonical_columns
                        if name == "sample_id" or name not in mapping_frame_columns
                    ]
                    if len(canonical_extra_columns) > 1:
                        df = df.merge(
                            canonical_table.select(canonical_extra_columns).to_pandas(),
                            on="sample_id",
                            how="left",
                        )
                    # Samples without a resolvable scene frame cannot be placed
                    # in a frame window and are never fabricated.  The gap is
                    # reported with explicit counts instead of a silent empty
                    # response.
                    unmapped_count = int(df["scene_frame_index"].isna().sum())
                    if unmapped_count:
                        logger.warning(
                            "sync_preview.overlay incomplete frame mapping: "
                            "reason=missing_frame project=%s recording=%s event_run=%s "
                            "availability=%s missing_sample=%d null_frame=%d unmapped_rows=%d",
                            request.project_id,
                            request.recording_id,
                            request.event_run_id,
                            mapping.availability,
                            mapping.missing_sample_count,
                            mapping.null_frame_count,
                            unmapped_count,
                        )
                    df = df[
                        (df["scene_frame_index"] >= start_frame)
                        & (df["scene_frame_index"] < end_frame)
                    ]
                    frame_col = "scene_frame_index"
                    time_col = "scene_frame_time_us" if "scene_frame_time_us" in df.columns else None
                    x_col = "gaze_x_px" if "gaze_x_px" in df.columns else None
                    y_col = "gaze_y_px" if "gaze_y_px" in df.columns else None
                    valid_col = "gaze_valid" if "gaze_valid" in df.columns else None
                else:
                    logger.warning(
                        "sync_preview.overlay has no usable video frame mapping: "
                        "reason=no_video_mapping project=%s recording=%s event_run=%s "
                        "canonical_table=%s canonical_has_sample_id=%s",
                        request.project_id,
                        request.recording_id,
                        request.event_run_id,
                        str(canonical_path),
                        "sample_id" in canonical_names,
                    )
                    df = None
            elif frame_col:
                filter_expr = (ds.field(frame_col) >= start_frame) & (ds.field(frame_col) < end_frame)
                df = dataset.to_table(filter=filter_expr).to_pandas()
            else:
                logger.warning(
                    "sync_preview.overlay returns no samples: reason=%s "
                    "project=%s recording=%s event_run=%s labeled_table=%s "
                    "frame_column_available=%s",
                    "gaze_table_unavailable" if parquet_file is None else "no_video_mapping",
                    request.project_id,
                    request.recording_id,
                    request.event_run_id,
                    str(parquet_file) if parquet_file is not None else None,
                    bool(frame_col),
                )
                df = None

            if df is not None:
                for _, row in df.iterrows():
                    f_idx = int(row[frame_col])
                    raw_time = row[time_col] if time_col and time_col in row else None
                    time_available = raw_time is not None and not pd.isna(raw_time)
                    f_time = int(raw_time) if time_available else None
                    frame_time_source = "canonical_scene_frame_time_us" if time_available else None
                    raw_sid = row[sample_id_col] if sample_id_col and sample_id_col in row else None
                    raw_x = row[x_col] if x_col and x_col in row else None
                    raw_y = row[y_col] if y_col and y_col in row else None
                    raw_valid = row[valid_col] if valid_col and valid_col in row else True
                    raw_event = row[event_type_col] if event_type_col and event_type_col in row else None
                    raw_event_index = row[event_idx_col] if event_idx_col and event_idx_col in row else None
                    s_id = int(raw_sid) if raw_sid is not None and not pd.isna(raw_sid) else None
                    gx = float(raw_x) if raw_x is not None and not pd.isna(raw_x) else None
                    gy = float(raw_y) if raw_y is not None and not pd.isna(raw_y) else None
                    ev_idx = int(raw_event_index) if raw_event_index is not None and not pd.isna(raw_event_index) else None
                    ev_type = str(raw_event) if raw_event is not None and not pd.isna(raw_event) else None

                    samples.append(
                        SyncOverlaySampleDTO(
                            frame_index=f_idx,
                            frame_time_us=f_time,
                            sample_id=s_id,
                            gaze_x=gx,
                            gaze_y=gy,
                            gaze_valid=bool(raw_valid),
                            coordinate_space="scene_px",
                            position_unit="px",
                            event_type=ev_type,
                            event_index=ev_idx,
                            frame_time_source=frame_time_source,
                            frame_time_available=time_available,
                        )
                    )
                    timeline.append(
                        SyncTimelineEntryDTO(
                            frame_index=f_idx,
                            frame_time_us=f_time,
                            frame_time_source=frame_time_source,
                            frame_time_available=time_available,
                        )
                    )


        return SyncOverlayWindowResponse(
            project_id=request.project_id,
            recording_id=request.recording_id,
            event_run_id=request.event_run_id,
            start_frame_index=start_frame,
            end_frame_index=end_frame,
            timeline=timeline,
            samples=samples,
        )

    @staticmethod
    def _video_cache_stat(
        path: Path, *, logical_path: str | None = None
    ) -> dict[str, object] | None:
        try:
            resolved = path.resolve()
            stat = resolved.stat()
        except OSError:
            return None
        return {
            "path": logical_path if logical_path is not None else str(resolved),
            "size": int(stat.st_size),
            "mtime_ns": int(stat.st_mtime_ns),
        }

    def _video_metadata_cache_state(
        self,
        *,
        project_id: str,
        recording_id: str,
        recording_path: Path,
        video_path: Path,
        cache_role: str = "sceneview",
    ) -> tuple[
        dict[str, object] | None,
        tuple[RelativeMediaFileRecord, Path] | None,
        RelativeMediaManifest | None,
    ]:
        relative_manifest = load_relative_media_manifest(recording_path)
        relative_source = (
            _declared_media_entry(
                recording_path,
                video_path,
                manifest=relative_manifest,
            )
            if relative_manifest is not None
            else None
        )
        try:
            project_path = self._store.project_path(project_id).resolve()
            recordings_root = (project_path / "recordings").resolve()
            resolved_recording_path = recording_path.resolve()
            resolved_recording_path.relative_to(recordings_root)
        except (OSError, HeadGazeError):
            return None, relative_source, relative_manifest
        except ValueError:
            # A symlinked recording outside this project must not receive a
            # project-owned cache write.
            return None, relative_source, relative_manifest

        if relative_manifest is not None:
            # Relative-link cache signatures keep the project-side logical path
            # while statting the resolver-validated target. No source drive or
            # absolute project path is persisted, so a whole-root move reuses
            # the cache safely.
            try:
                logical_video_path = video_path.relative_to(recording_path).as_posix()
            except ValueError:
                # A video chosen by hand lives elsewhere under the data root;
                # its path relative to the recording is just as portable.
                try:
                    logical_video_path = Path(
                        os.path.relpath(video_path, recording_path)
                    ).as_posix()
                except ValueError:
                    return None, relative_source, relative_manifest
            resolved_video_path = relative_source[1] if relative_source is not None else video_path
            video_stat = self._video_cache_stat(
                resolved_video_path, logical_path=logical_video_path
            )
            project_root = Path(
                os.path.relpath(project_path, resolved_recording_path)
            ).as_posix()
        else:
            video_stat = self._video_cache_stat(video_path)
            project_root = str(project_path)
        if video_stat is None:
            return None, relative_source, relative_manifest

        # The manifest is the source of exact imported frame counts when the
        # container omits nb_frames. Include its stat so edits invalidate that
        # provenance without coupling media facts to event-run state.
        frame_count_inputs = (
            {
                name: self._video_cache_stat(
                    recording_path / name,
                    logical_path=name if relative_manifest is not None else None,
                )
                for name in ("manifest.json", "import_run.json")
            }
            if cache_role == "sceneview"
            else {}
        )
        signature: dict[str, object] = {
            "schema_version": _VIDEO_METADATA_CACHE_SCHEMA_VERSION,
            "project_root": project_root,
            "project_id": str(project_id),
            "recording_id": str(recording_id),
            "video": video_stat,
            "frame_count_inputs": frame_count_inputs,
        }
        if relative_manifest is not None:
            signature["path_base"] = "recording"
        # The scene cache predates explicit roles and its filename already
        # scopes it. Keep those entries reusable; alternate media roles record
        # their role in the signature as well as using a separate cache file.
        if cache_role != "sceneview":
            signature["cache_role"] = cache_role
        return signature, relative_source, relative_manifest

    def _video_metadata_cache_signature(
        self,
        *,
        project_id: str,
        recording_id: str,
        recording_path: Path,
        video_path: Path,
        cache_role: str = "sceneview",
    ) -> dict[str, object] | None:
        signature, _relative_source, _relative_manifest = (
            self._video_metadata_cache_state(
                project_id=project_id,
                recording_id=recording_id,
                recording_path=recording_path,
                video_path=video_path,
                cache_role=cache_role,
            )
        )
        return signature

    @staticmethod
    def _video_metadata_cache_path(
        recording_path: Path,
        cache_role: str = "sceneview",
    ) -> Path:
        if cache_role not in {"sceneview", "action"}:
            raise ValueError(f"Unsupported video metadata cache role: {cache_role}")
        return recording_path / "derived" / "media_cache" / f"{cache_role}.json"

    @staticmethod
    def _read_video_metadata_cache(
        cache_path: Path,
        expected_signature: dict[str, object] | None,
    ) -> _PreparedVideoMetadata | None:
        if expected_signature is None:
            return None
        try:
            if cache_path.stat().st_size > 64 * 1024:
                return None
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None

        if (
            not isinstance(payload, dict)
            or type(payload.get("schema_version")) is not int
            or payload.get("schema_version") != _VIDEO_METADATA_CACHE_SCHEMA_VERSION
            or payload.get("signature") != expected_signature
        ):
            return None
        media = payload.get("media")
        if not isinstance(media, dict):
            return None
        required_media_fields = {
            "width",
            "height",
            "duration_s",
            "fps",
            "total_frames",
            "frame_count_source",
            "codec",
            "rotation_deg",
        }
        if not required_media_fields.issubset(media):
            return None

        def optional_int(name: str, *, minimum: int = 0) -> int | None | object:
            value = media.get(name)
            if value is None:
                return None
            if type(value) is not int or value < minimum:
                return _INVALID_CACHE_VALUE
            return value

        def optional_float(name: str, *, minimum: float = 0.0) -> float | None | object:
            value = media.get(name)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return _INVALID_CACHE_VALUE
            try:
                normalized = float(value)
            except OverflowError:
                return _INVALID_CACHE_VALUE
            if not math.isfinite(normalized) or normalized < minimum:
                return _INVALID_CACHE_VALUE
            return normalized

        width = optional_int("width", minimum=1)
        height = optional_int("height", minimum=1)
        duration_s = optional_float("duration_s")
        fps = optional_float("fps")
        rotation_deg = optional_float("rotation_deg", minimum=-360.0)
        total_frames = optional_int("total_frames")
        if any(
            value is _INVALID_CACHE_VALUE
            for value in (width, height, duration_s, fps, rotation_deg, total_frames)
        ):
            return None
        # A failed probe (e.g. missing ffmpeg DLLs on the importing machine)
        # persists null media fields forever because the cache signature only
        # tracks the file, not probe health. fps=None reaches playback as
        # fps=0.0 and overflows the QTimer interval, so treat such entries as
        # cache misses and re-probe with the (now working) bundled ffprobe.
        if fps is None or width is None or height is None:
            return None
        # Optional numeric fields above can be absent, but width/height and
        # total_frames have normalized DTO defaults when they are unknown.
        if media.get("width") is None:
            width = None
        if media.get("height") is None:
            height = None
        if total_frames is None:
            total_frames = 0

        frame_count_source = media.get("frame_count_source")
        if frame_count_source is not None and not isinstance(frame_count_source, str):
            return None
        codec = media.get("codec")
        if codec is not None and not isinstance(codec, str):
            return None

        video_sha256 = payload.get("video_sha256", "")
        sha_status = payload.get("video_sha256_status", "unavailable")
        valid_sha_statuses = {"verified_full_file", "unavailable"}
        if (
            not isinstance(video_sha256, str)
            or not isinstance(sha_status, str)
            or sha_status not in valid_sha_statuses
        ):
            return None
        if video_sha256 and (
            not _is_sha256_digest(video_sha256) or sha_status != "verified_full_file"
        ):
            return None
        if not video_sha256 and sha_status != "unavailable":
            return None

        normalized_frames = int(total_frames)
        exact = bool(
            normalized_frames > 0
            and frame_count_source in _EXACT_FRAME_COUNT_SOURCES
        )
        info = MediaInfo(
            width=width,
            height=height,
            duration_s=duration_s,
            fps=fps,
            total_frames=normalized_frames if normalized_frames > 0 else None,
            frame_count_source=frame_count_source,
            codec=codec,
            rotation_deg=rotation_deg,
        )
        return _PreparedVideoMetadata(
            media_info=info,
            video_sha256=video_sha256,
            total_frames=normalized_frames,
            frame_count_source=frame_count_source,
            frame_count_exact=exact,
        )

    @staticmethod
    def _write_video_metadata_cache(
        cache_path: Path,
        signature: dict[str, object] | None,
        metadata: _PreparedVideoMetadata,
    ) -> bool:
        if signature is None:
            return False
        info = metadata.media_info
        payload = {
            "schema_version": _VIDEO_METADATA_CACHE_SCHEMA_VERSION,
            "signature": signature,
            "media": {
                "width": info.width,
                "height": info.height,
                "duration_s": info.duration_s,
                "fps": info.fps,
                "total_frames": metadata.total_frames,
                "frame_count_source": metadata.frame_count_source,
                "codec": info.codec,
                "rotation_deg": info.rotation_deg,
            },
            "video_sha256": (
                metadata.video_sha256
                if _is_sha256_digest(metadata.video_sha256)
                else ""
            ),
            "video_sha256_status": (
                "verified_full_file"
                if _is_sha256_digest(metadata.video_sha256)
                else "unavailable"
            ),
        }
        temporary_path: Path | None = None
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            file_descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{cache_path.name}.",
                suffix=".tmp",
                dir=str(cache_path.parent),
            )
            temporary_path = Path(temporary_name)
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, cache_path)
            temporary_path = None
            return True
        except (OSError, TypeError, ValueError):
            # The project may be read-only or out of disk space. Metadata
            # preparation remains usable; the next request can retry caching.
            logger.debug(
                "sync_preview.service media metadata cache write skipped: "
                "reason=cache_write_failed cache_path=%s",
                cache_path,
                exc_info=True,
            )
            return False
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def seed_imported_scene_video_metadata(
        self,
        *,
        project_id: str,
        recording_id: str,
        recording_path: Path,
        video_path: Path,
        media_info: MediaInfo,
        video_sha256: str,
        scene_frames_total: int | None,
        cache_role: str = "sceneview",
    ) -> bool:
        """Persist verified import outputs in the normal playback cache format."""

        if not _is_sha256_digest(video_sha256):
            return False

        cache_path = self._video_metadata_cache_path(recording_path, cache_role)
        lock_key = str(cache_path.resolve())
        with _GLOBAL_VIDEO_METADATA_LOCKS_GUARD:
            media_lock = _GLOBAL_VIDEO_METADATA_LOCKS.setdefault(
                lock_key, threading.Lock()
            )
        with media_lock:
            signature = self._video_metadata_cache_signature(
                project_id=project_id,
                recording_id=recording_id,
                recording_path=recording_path,
                video_path=video_path,
                cache_role=cache_role,
            )
            if signature is None:
                return False

            total_frames = self._optional_metadata_int(
                getattr(media_info, "total_frames", None), minimum=1
            ) or 0
            frame_count_source = getattr(media_info, "frame_count_source", None)
            if frame_count_source is not None and not isinstance(frame_count_source, str):
                frame_count_source = str(frame_count_source)

            media_count_is_exact = bool(
                total_frames > 0
                and frame_count_source in _EXACT_FRAME_COUNT_SOURCES
            )
            imported_frames = self._optional_metadata_int(
                scene_frames_total, minimum=1
            )
            # The manifest frame count is the scene timeline; applying it to
            # an action video would replace its own container count with a
            # different stream's frames.
            if (
                cache_role == "sceneview"
                and not media_count_is_exact
                and imported_frames is not None
            ):
                total_frames = imported_frames
                frame_count_source = "import_manifest"

            width = self._optional_metadata_int(
                getattr(media_info, "width", None), minimum=1
            )
            height = self._optional_metadata_int(
                getattr(media_info, "height", None), minimum=1
            )
            duration_s = self._optional_metadata_float(
                getattr(media_info, "duration_s", None)
            )
            fps = self._optional_metadata_float(getattr(media_info, "fps", None))
            codec = getattr(media_info, "codec", None)
            if codec is not None and not isinstance(codec, str):
                codec = str(codec)
            rotation_deg = self._optional_metadata_float(
                getattr(media_info, "rotation_deg", None), allow_negative=True
            )
            prepared = _PreparedVideoMetadata(
                media_info=MediaInfo(
                    width=width,
                    height=height,
                    duration_s=duration_s,
                    fps=fps,
                    total_frames=total_frames if total_frames > 0 else None,
                    frame_count_source=frame_count_source,
                    codec=codec,
                    rotation_deg=rotation_deg,
                ),
                video_sha256=video_sha256,
                total_frames=total_frames,
                frame_count_source=frame_count_source,
                frame_count_exact=bool(
                    total_frames > 0
                    and frame_count_source in _EXACT_FRAME_COUNT_SOURCES
                ),
            )
            return self._write_video_metadata_cache(
                cache_path, signature, prepared
            )

    def _get_video_metadata(
        self,
        *,
        project_id: str,
        recording_id: str,
        recording_path: Path,
        video_path: Path,
        cache_role: str = "sceneview",
    ) -> _PreparedVideoMetadata:
        cache_path = self._video_metadata_cache_path(recording_path, cache_role)
        lock_key = str(cache_path.resolve())
        with _GLOBAL_VIDEO_METADATA_LOCKS_GUARD:
            media_lock = _GLOBAL_VIDEO_METADATA_LOCKS.setdefault(
                lock_key, threading.Lock()
            )
        # Scene lookup and video-pair lookup can run at the same time after a
        # page opens. Serialize one cold preparation per recording so both
        # workers do not launch ffprobe and hash the same video concurrently.
        with media_lock:
            return self._get_video_metadata_locked(
                project_id=project_id,
                recording_id=recording_id,
                recording_path=recording_path,
                video_path=video_path,
                cache_role=cache_role,
                cache_path=cache_path,
            )

    def _get_video_metadata_locked(
        self,
        *,
        project_id: str,
        recording_id: str,
        recording_path: Path,
        video_path: Path,
        cache_role: str,
        cache_path: Path,
    ) -> _PreparedVideoMetadata:
        signature, relative_source, relative_manifest = self._video_metadata_cache_state(
            project_id=project_id,
            recording_id=recording_id,
            recording_path=recording_path,
            video_path=video_path,
            cache_role=cache_role,
        )
        relative_entry = relative_source[0] if relative_source is not None else None
        relative_identity_status = (
            relative_source_identity_status(recording_path, relative_manifest)
            if relative_entry is not None and relative_manifest is not None
            else "verified"
        )
        unverified_relative_identity = bool(
            (video_path.is_symlink() or relative_manifest is not None)
            and (
                relative_entry is None
                or relative_entry.hash_status != "verified"
                or relative_identity_status != "verified"
            )
        )
        verified_relative_digest = (
            relative_entry.sha256
            if relative_entry is not None
            and relative_entry.hash_status == "verified"
            and relative_identity_status == "verified"
            and _is_sha256_digest(relative_entry.sha256)
            else ""
        )
        cached = self._read_video_metadata_cache(cache_path, signature)
        if cached is not None:
            if unverified_relative_identity:
                # A stale cache entry may contain a digest from an earlier
                # storage mode. Pending relative links must not surface it as
                # a reliable fingerprint or trigger a second hash on open.
                if cached.video_sha256:
                    cached = _PreparedVideoMetadata(
                        media_info=cached.media_info,
                        video_sha256="",
                        total_frames=cached.total_frames,
                        frame_count_source=cached.frame_count_source,
                        frame_count_exact=cached.frame_count_exact,
                    )
                    if signature == self._video_metadata_cache_signature(
                        project_id=project_id,
                        recording_id=recording_id,
                        recording_path=recording_path,
                        video_path=video_path,
                        cache_role=cache_role,
                    ):
                        self._write_video_metadata_cache(cache_path, signature, cached)
                return cached
            if verified_relative_digest:
                if cached.video_sha256 != verified_relative_digest:
                    cached = _PreparedVideoMetadata(
                        media_info=cached.media_info,
                        video_sha256=verified_relative_digest,
                        total_frames=cached.total_frames,
                        frame_count_source=cached.frame_count_source,
                        frame_count_exact=cached.frame_count_exact,
                    )
                    if signature == self._video_metadata_cache_signature(
                        project_id=project_id,
                        recording_id=recording_id,
                        recording_path=recording_path,
                        video_path=video_path,
                        cache_role=cache_role,
                    ):
                        self._write_video_metadata_cache(cache_path, signature, cached)
                return cached
            if _is_sha256_digest(cached.video_sha256):
                return cached
            digest = self._video_sha256(video_path)
            if _is_sha256_digest(digest):
                cached = _PreparedVideoMetadata(
                    media_info=cached.media_info,
                    video_sha256=digest,
                    total_frames=cached.total_frames,
                    frame_count_source=cached.frame_count_source,
                    frame_count_exact=cached.frame_count_exact,
                )
                if signature == self._video_metadata_cache_signature(
                    project_id=project_id,
                    recording_id=recording_id,
                    recording_path=recording_path,
                    video_path=video_path,
                    cache_role=cache_role,
                ):
                    self._write_video_metadata_cache(cache_path, signature, cached)
            return cached

        probe_result = probe_media_file(
            video_path,
            frame_count_policy=FrameCountPolicy.METADATA_ONLY,
        )
        width = self._optional_metadata_int(getattr(probe_result, "width", None), minimum=1)
        height = self._optional_metadata_int(getattr(probe_result, "height", None), minimum=1)
        duration_s = self._optional_metadata_float(getattr(probe_result, "duration_s", None))
        fps = self._optional_metadata_float(getattr(probe_result, "fps", None))
        codec = getattr(probe_result, "codec", None)
        if codec is not None and not isinstance(codec, str):
            codec = str(codec)
        rotation_deg = self._optional_metadata_float(
            getattr(probe_result, "rotation_deg", None), allow_negative=True
        )
        total_frames = self._optional_metadata_int(
            getattr(probe_result, "total_frames", None), minimum=1
        ) or 0
        frame_count_source = getattr(probe_result, "frame_count_source", None)
        if frame_count_source is not None and not isinstance(frame_count_source, str):
            frame_count_source = str(frame_count_source)
        if total_frames <= 0 and cache_role == "sceneview":
            total_frames = self._manifest_frame_count(recording_path)
            if total_frames > 0:
                frame_count_source = "import_manifest"
        if (
            total_frames <= 0
            and duration_s is not None
            and duration_s > 0
            and fps is not None
            and fps > 0
        ):
            duration_us = int(duration_s * 1_000_000)
            total_frames = max(1, int(round((duration_us / 1_000_000) * fps)))
            frame_count_source = "duration_fps_estimate"

        exact = bool(
            total_frames > 0 and frame_count_source in _EXACT_FRAME_COUNT_SOURCES
        )
        media_info = MediaInfo(
            width=width,
            height=height,
            duration_s=duration_s,
            fps=fps,
            total_frames=total_frames if total_frames > 0 else None,
            frame_count_source=frame_count_source,
            codec=codec,
            rotation_deg=rotation_deg,
        )
        video_sha256 = (
            verified_relative_digest
            if verified_relative_digest
            else ""
            if unverified_relative_identity
            else self._video_sha256(video_path)
        )
        metadata = _PreparedVideoMetadata(
            media_info=media_info,
            video_sha256=video_sha256,
            total_frames=total_frames,
            frame_count_source=frame_count_source,
            frame_count_exact=exact,
        )
        current_signature = self._video_metadata_cache_signature(
            project_id=project_id,
            recording_id=recording_id,
            recording_path=recording_path,
            video_path=video_path,
            cache_role=cache_role,
        )
        if signature is not None and signature == current_signature:
            self._write_video_metadata_cache(cache_path, signature, metadata)
        return metadata

    @staticmethod
    def _optional_metadata_int(value: object, *, minimum: int = 0) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            normalized = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if normalized < minimum:
            return None
        return normalized

    @staticmethod
    def _optional_metadata_float(
        value: object,
        *,
        allow_negative: bool = False,
    ) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            normalized = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(normalized):
            return None
        if normalized < 0 and not allow_negative:
            return None
        return normalized

    def _video_sha256(self, video_path: Path) -> str:
        """Return a complete SHA-256 digest, cached by file stat metadata."""

        try:
            stat = video_path.stat()
            key = (str(video_path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))
        except OSError:
            return ""

        with self._video_hash_lock:
            cached = self._video_hash_cache.get(key)
        if cached is not None:
            return cached

        path_key = key[0]
        with self._video_hash_locks_guard:
            hash_lock = self._video_hash_locks.setdefault(path_key, threading.Lock())
        with hash_lock:
            # A second catalog request may have completed while this caller
            # waited for the path-specific lock.
            with self._video_hash_lock:
                cached = self._video_hash_cache.get(key)
            if cached is not None:
                return cached
            try:
                digest = hashlib.sha256()
                with video_path.open("rb") as stream:
                    while True:
                        chunk = stream.read(8 * 1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                value = digest.hexdigest()
            except (OSError, ValueError):
                logger.warning(
                    "sync_preview.service video fingerprint unavailable: "
                    "reason=hash_read_failed path=%s",
                    video_path,
                    exc_info=True,
                )
                return ""

            with self._video_hash_lock:
                # Remove stale entries for the same path so the bounded cache
                # does not grow when a recording is replaced during development.
                for old_key in tuple(self._video_hash_cache):
                    if old_key[0] == key[0] and old_key != key:
                        self._video_hash_cache.pop(old_key, None)
                self._video_hash_cache[key] = value
            return value

    @staticmethod
    def _manifest_frame_count(recording_path: Path) -> int:
        """Read an imported exact scene-frame count when ffprobe lacks one."""

        for name in ("manifest.json", "import_run.json"):
            path = recording_path / name
            if not path.exists():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            candidates = [payload.get("scene_frames_total")]
            import_run = payload.get("import_run")
            if isinstance(import_run, dict):
                candidates.insert(0, import_run.get("scene_frames_total"))
            for candidate in candidates:
                try:
                    value = int(candidate)
                except (TypeError, ValueError):
                    continue
                if value > 0:
                    return value
        return 0

    def get_settings(self, request: GetSyncPreviewSettingsRequest) -> SyncPreviewSettingsDTO:
        rec_path = self._store.recording_path(request.project_id, request.recording_id)
        config_path = rec_path / "derived" / "config" / "sync_preview.json"
        if not config_path.exists():
            return SyncPreviewSettingsDTO()

        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return SyncPreviewSettingsDTO.model_validate(data)
        except Exception:
            logger.warning(
                "sync_preview.service saved settings ignored: "
                "reason=settings_unreadable config_path=%s",
                config_path,
                exc_info=True,
            )
            return SyncPreviewSettingsDTO()

    def save_settings(self, request: SaveSyncPreviewSettingsRequest) -> SyncPreviewSettingsDTO:
        rec_path = self._store.recording_path(request.project_id, request.recording_id)
        config_dir = rec_path / "derived" / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        config_path = config_dir / "sync_preview.json"
        tmp_path = config_dir / "sync_preview.json.tmp"

        payload = request.settings.model_dump(mode="json")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())

        os.replace(tmp_path, config_path)
        return request.settings
