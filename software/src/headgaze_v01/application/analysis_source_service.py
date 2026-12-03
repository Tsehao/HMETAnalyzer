"""Versioned, immutable analysis-source catalog for post-Sync consumers.

The Sync page produces an optional external-camera source.  This service is
the only V01 boundary that publishes that source to later analysis pages.  It
never edits ``source/`` or an existing event run; a source is selectable only
when its manifest and READY marker have both passed the artifact checks.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from time import sleep
from typing import Any, Iterable

from headgaze_v01.api.contracts import (
    AnalysisSourceDTO,
    AnalysisSourceListResponse,
    AnalysisSourceSelectionDTO,
    GetAnalysisSourceRequest,
    ListAnalysisSourcesRequest,
    ResolveAnalysisSourceRequest,
    SetActiveAnalysisSourceRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.external_analysis_source_builder import (
    MEDIA_CACHE_DIRNAME,
    VIDEO_LINK_ARTIFACT,
    video_sha256_fingerprint,
)
from headgaze_v01.application.media_resolver import (
    resolve_external_video,
    stems_from_provider,
)
from headgaze_v01.application.relative_media import resolve_declared_media_path
from headgaze_v01.application.fixation_display_fill import (
    derive_fixation_display_points,
)
from headgaze_v01.application.sync_preview_service import SyncPreviewService
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.media_probe import (
    FrameCountPolicy,
    display_dimensions,
    probe_media_file,
    probe_video_frame_pts_us,
)
from headgaze_v01.infrastructure.sync_source_lineage import (
    FullSourceLineage,
    read_full_source_lineage,
)
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

_SCHEMA_VERSION = "analysis-source/v1"
_IMMUTABLE_SOURCE_SCHEMA_VERSION = "analysis-source/v2"
_SELECTION_FILE = "analysis_source_selections.json"

logger = logging.getLogger(__name__)


# A GUI thread that needs the GIL waits until this worker reaches a bytecode
# boundary (at most the switch interval) or a C call returns. One
# ``to_pylist()`` of 4096 rows was a single call that held the GIL for tens of
# ms, so every GUI call waited that long while the gaze tail loaded
# (gui_stalls.log, 2026-12-03). Small chunks bound each call; a short pause
# every few thousand rows gives the GUI thread a free stretch.
_ROW_CHUNK = 512
_ROWS_PER_PAUSE = 2048
_PAUSE_S = 0.001


def _table_rows_in_chunks(table: Any, chunk_rows: int = _ROW_CHUNK) -> tuple[dict[str, Any], ...]:
    """``table.to_pylist()`` in bounded chunks.

    Produces exactly the same rows in the same order as one ``to_pylist()``,
    while yielding the GIL between chunks (see ``_ROW_CHUNK``).
    """
    rows: list[dict[str, Any]] = []
    since_pause = 0
    for batch in table.to_batches(max_chunksize=chunk_rows):
        rows.extend(batch.to_pylist())
        since_pause += batch.num_rows
        if since_pause >= _ROWS_PER_PAUSE:
            since_pause = 0
            sleep(_PAUSE_S)
    return tuple(rows)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _posix_checksum_map(value: Any) -> Any:
    """Return a checksum map keyed by POSIX paths.

    Bundles built on Windows before the builder fix stored keys such as
    ``video\\action.mp4``; normalising on read lets those bundles validate
    without a rebuild.
    """
    if not isinstance(value, dict):
        return value
    return {str(key).replace("\\", "/"): item for key, item in value.items()}


_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_SHA256_CACHE_LOCK = RLock()
_FAST_IMMUTABLE_ARTIFACT_BYTES = 1024 * 1024


def _sha256(path: Path) -> str:
    try:
        resolved = path.resolve()
        stat = resolved.stat()
        cache_key: tuple[str, int, int] | None = (
            str(resolved),
            int(stat.st_mtime_ns),
            int(stat.st_size),
        )
    except OSError:
        cache_key = None
    if cache_key is not None:
        with _SHA256_CACHE_LOCK:
            cached = _SHA256_CACHE.get(cache_key)
            if cached is not None:
                return cached
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        logger.debug(
            "Analysis-source SHA-256 unavailable; the source falls back to "
            "checksum-missing gating (path=%s)",
            path,
            exc_info=True,
        )
        return ""
    result = digest.hexdigest()
    if cache_key is not None:
        with _SHA256_CACHE_LOCK:
            if len(_SHA256_CACHE) > 256:
                _SHA256_CACHE.pop(next(iter(_SHA256_CACHE)))
            _SHA256_CACHE[cache_key] = result
    return result


def _diagnostic_video_fingerprint(path: Path) -> str:
    """Return a cheap identity for an unpublished diagnostic source row."""
    try:
        resolved = path.resolve()
        stat = resolved.stat()
        identity = f"{resolved}\0{stat.st_size}\0{stat.st_mtime_ns}"
    except (OSError, RuntimeError):
        identity = str(path)
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"stat-{digest}"


def _as_bool(value: Any) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y", "t"}


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def compute_video_identity_key(
    kind: str,
    video_role: str | None = None,
    file_name: str | Path | None = None,
) -> str:
    """Compute a lightweight, deterministic video identity key for cross-source reuse.

    The key identifies the external video entity (role + normalized video stem),
    allowing different source revisions, transfer runs, or event projections
    that use the same external video to share AOI visual definitions.
    """
    kind_str = str(kind or "original_scene").strip().lower()
    if kind_str == "original_scene":
        stem = Path(file_name).stem.lower() if file_name else "scene"
        return f"original_scene|scene|{stem}"
    
    role = str(video_role or "").strip().lower()
    if not role:
        role = "action_scene"
    
    stem = Path(file_name).stem.lower() if file_name else "sceneaction"
    # normalize common prefixes/suffixes
    for prefix in ("sync_", "transfer_"):
        if stem.startswith(prefix):
            stem = stem[len(prefix):]
    return f"synced_external|{role}|{stem}"


def _first_coordinate(row: dict[str, Any], *aliases: str) -> Any | None:
    """Return the first finite coordinate alias without treating ``0`` as missing."""

    for alias in aliases:
        value = row.get(alias)
        if value in (None, ""):
            continue
        if _as_float(value) is not None:
            return value
    return None


class AnalysisSourceService:
    """Catalog and selection service for original and Sync-derived sources."""

    def __init__(
        self,
        store: FilesystemStore,
        preview_service: SyncPreviewService | None = None,
    ) -> None:
        self._store = store
        # Reuse the engine-owned catalog when available.  Sync and Analysis
        # pages otherwise probe and hash the same scene videos independently
        # during one context refresh.
        self._preview = preview_service or SyncPreviewService(store)
        # Published v2 source manifests are immutable.  Overlay playback can
        # ask for the same source several times in parallel (video descriptor,
        # gaze window, fixation/event context); resolving each request through
        # ``list_sources`` re-scans every Sync root and re-hashes the complete
        # bundle.  Cache only the direct immutable-manifest path and validate
        # its small filesystem marker so a newly published revision is never
        # confused with an older one.  The lock also collapses concurrent
        # first readers into one validation pass.
        self._immutable_source_cache: dict[
            tuple[str, str, str], tuple[tuple[object, ...], AnalysisSourceDTO | None]
        ] = {}
        self._immutable_source_cache_lock = RLock()
        self._action_pts_cache: dict[
            tuple[tuple[str, int, int] | None, tuple[str, int, int] | None],
            dict[int, int] | None,
        ] = {}
        self._action_pts_cache_lock = RLock()
        self._table_row_cache: dict[tuple[object, ...], tuple[dict[str, Any], ...]] = {}
        self._table_row_cache_lock = RLock()

    # ------------------------------------------------------------------
    # Public catalog/selection API
    # ------------------------------------------------------------------
    def list_sources(
        self,
        request: ListAnalysisSourcesRequest,
        *,
        include_legacy_workspace: bool = False,
    ) -> AnalysisSourceListResponse:
        if request.recording_id:
            # Page-level callers already know which recording they are
            # opening. Resolve its scene directly so a single-recording
            # request does not scan and probe every peer in the project.
            try:
                recordings = (
                    self._preview.get_recording_source(
                        project_id=request.project_id,
                        recording_id=request.recording_id,
                    ),
                )
            except HeadGazeError as error:
                # Preserve the catalog contract: a missing recording yields
                # an empty scoped list, while other source-resolution errors
                # remain visible to the caller.
                if error.code != ErrorCode.RECORDING_NOT_FOUND:
                    raise
                recordings = ()
        else:
            # Complete project listings still use the canonical ordered
            # catalog discovery path.
            recordings = self._preview.list_sources(request.to_sync_request()).sources

        values: list[AnalysisSourceDTO] = []
        if request.recording_id:
            for recording in recordings:
                if recording.recording_id != request.recording_id:
                    continue
                values.append(self._original_source(recording))
                values.extend(
                    self._synced_sources(
                        request.project_id,
                        recording.recording_id,
                        include_workspace_root=include_legacy_workspace,
                    )
                )
        else:
            # Project-level listing: shared roots (``<project>/derived/sync``
            # and, only for explicit legacy discovery, the workspace) are
            # scanned once and their manifests/diagnostics attributed by
            # ownership instead of being re-walked once per recording.
            recordings = tuple(recordings)
            shared = self._project_shared_sync_roots(
                request.project_id,
                include_legacy_workspace=include_legacy_workspace,
            )
            recording_ids = tuple(rec.recording_id for rec in recordings)
            shared_manifests = self._attribute_shared_manifests(
                shared, recording_ids
            )
            shared_diagnostics = self._collect_shared_diagnostic_candidates(
                shared, request.project_id, recording_ids
            )
            for recording in recordings:
                values.append(self._original_source(recording))
                values.extend(
                    self._synced_sources(
                        request.project_id,
                        recording.recording_id,
                        include_shared_roots=False,
                        diagnostic_roots=self._recording_scoped_sync_roots(
                            request.project_id, recording.recording_id
                        ),
                        additional_manifest_paths=tuple(
                            shared_manifests.get(recording.recording_id, ())
                        ),
                        extra_diagnostic_candidates=tuple(
                            shared_diagnostics.get(recording.recording_id, ())
                        ),
                    )
                )
        values = self._link_full_sources(request.project_id, values)
        replaced = {
            (source.recording_id, source.source_id): source.full_source_id
            for source in values
            if not source.selectable
        }
        selections = self._read_selections(request.project_id)
        selected_by_recording = {
            recording_id: replaced.get((recording_id, source_id), source_id)
            for recording_id, source_id in selections.items()
            if isinstance(recording_id, str) and isinstance(source_id, str)
        }
        available_by_recording: dict[str, set[str]] = {}
        for source in values:
            if source.available and source.selectable:
                available_by_recording.setdefault(source.recording_id, set()).add(
                    source.source_id
                )
        decorated: list[AnalysisSourceDTO] = []
        for source in values:
            persisted = selected_by_recording.get(source.recording_id)
            avail_synced = next(
                (
                    s
                    for s in values
                    if s.recording_id == source.recording_id
                    and s.kind == "synced_external"
                    and s.available
                    and s.selectable
                ),
                None,
            )
            # Synced-first policy: if a synced external source is available, it is the primary default choice
            if avail_synced is not None:
                if persisted and persisted in available_by_recording.get(source.recording_id, set()) and persisted != "original_scene":
                    active = persisted
                else:
                    active = avail_synced.source_id
            else:
                active = persisted or "original_scene"

            if active not in available_by_recording.get(source.recording_id, set()):
                active = "original_scene"
            decorated.append(source.model_copy(update={"selected": source.source_id == active}))
        return AnalysisSourceListResponse(
            project_id=request.project_id,
            recording_id=request.recording_id,
            sources=decorated,
        )

    def _link_full_sources(
        self, project_id: str, values: list[AnalysisSourceDTO]
    ) -> list[AnalysisSourceDTO]:
        """Link each transfer source to the full source of the same Sync run.

        Only one of the two is offered, so AOI, Epoch and Statistics cannot be
        saved on different ones.  The transfer source stays selectable while it
        holds work that the full source cannot read.
        """

        # ``values`` lists each recording's newest source first.
        full_by_transfer: dict[tuple[str, str], AnalysisSourceDTO] = {}
        for source in values:
            if (
                source.kind == "synced_external"
                and source.available
                and source.transfer_run_id
                and source.provenance.get("immutable_source")
            ):
                full_by_transfer.setdefault(
                    (source.recording_id, f"sync:{source.transfer_run_id}"), source
                )
        linked: list[AnalysisSourceDTO] = []
        for source in values:
            full = full_by_transfer.get((source.recording_id, source.source_id))
            recording_dir = (
                self._recording_dir(project_id, source.recording_id)
                if full is not None and full.source_id != source.source_id
                else None
            )
            lineage = (
                read_full_source_lineage(
                    recording_dir, project_id, source.recording_id, full.source_id
                )
                if recording_dir is not None
                else None
            )
            if (
                lineage is not None
                and lineage.transfer_source_id == source.source_id
                and lineage.alignment_id == source.alignment_id
                and lineage.video_sha256 == source.video_sha256
                and lineage.total_frames == source.total_frames
                and full.frame_index_base == source.frame_index_base
            ):
                source = source.model_copy(update={
                    "full_source_id": full.source_id,
                    "selectable": self._holds_unshared_work(
                        project_id, recording_dir, lineage
                    ),
                })
            linked.append(source)
        return linked

    def _holds_unshared_work(
        self, project_id: str, recording_dir: Path, lineage: FullSourceLineage
    ) -> bool:
        """Whether hiding the transfer source would hide AOI, marker or Epoch work.

        A file that cannot be read counts as work.
        """

        # Imported here: the AOI package imports this module.
        from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_dirs

        source_id = lineage.transfer_source_id
        needle = json.dumps(source_id).encode("utf-8")
        derived = recording_dir / "derived"
        aoi_dir = derived / "aoi"
        try:
            for root in source_aoi_dirs(recording_dir, source_id):
                if root.is_dir() and any(
                    item.name != "source_namespace.json" for item in root.iterdir()
                ):
                    return True
            for path in (
                aoi_dir / "anchors.json",
                aoi_dir / "published_mapping.json",
                *sorted((aoi_dir / "review").glob("*.json")),
                derived / "mk" / "active.json",
                self._store.project_path(project_id) / "derived" / "aoi_library" / "library.json",
            ):
                if path.is_file() and needle in path.read_bytes():
                    return True
            active_path = derived / "e2" / "active.json"
            if active_path.is_file():
                active = json.loads(active_path.read_text(encoding="utf-8"))
                revision_id = str((active.get("by_source") or {}).get(source_id) or "")
                if revision_id:
                    manifest = json.loads(
                        (derived / "e2" / "r" / revision_id / "manifest.json").read_text(
                            encoding="utf-8"
                        )
                    )
                    return not lineage.matches_epoch(manifest)
        except (AttributeError, OSError, ValueError):
            return True
        return False

    def get_source(self, request: GetAnalysisSourceRequest) -> AnalysisSourceDTO:
        source = self._find_source(request.project_id, request.recording_id, request.source_id)
        if source is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Analysis source '{request.source_id}' was not found for recording '{request.recording_id}'.",
            )
        return source

    def resolve_source(self, request: ResolveAnalysisSourceRequest) -> AnalysisSourceDTO:
        source_id = request.source_id
        if not source_id:
            catalog = self.list_sources(
                ListAnalysisSourcesRequest(
                    project_id=request.project_id, recording_id=request.recording_id
                )
            ).sources
            selected = next((item for item in catalog if item.selected), None)
            source_id = selected.source_id if selected else "original_scene"
        source = self._find_source(request.project_id, request.recording_id, source_id)
        if source is None or not source.available:
            # If an external synced source is requested, check if external video is available on disk
            # The historical fixed ``sync:action_external`` row may still
            # resolve its loose action video for fixation-only compatibility.
            # Every versioned v1/v2 source has a pinned bundle and must fail
            # closed when that bundle is unavailable; substituting another
            # action file would mix source revisions.
            legacy_view_requested = source_id == "sync:action_external"
            if legacy_view_requested:
                action_video = self._external_video(request.project_id, request.recording_id)
                if action_video is not None and action_video.is_file():
                    probe = probe_media_file(
                        action_video,
                        frame_count_policy=FrameCountPolicy.METADATA_ONLY,
                    )
                    dims = display_dimensions(probe) if probe else None
                    w = dims[0] if (dims and dims[0]) else (getattr(probe, "width", 1920) if probe else 1920)
                    h = dims[1] if (dims and dims[1]) else (getattr(probe, "height", 1080) if probe else 1080)
                    dur_us = int(probe.duration_s * 1_000_000) if probe and probe.duration_s else 0
                    fps_val = float(probe.fps) if probe and probe.fps else 30.0
                    total_f = probe.total_frames if (probe and probe.total_frames) else int((dur_us / 1_000_000) * fps_val)
                    return AnalysisSourceDTO(
                        project_id=request.project_id,
                        recording_id=request.recording_id,
                        source_id=source_id or "sync:action_camera",
                        display_name="External Camera",
                        kind="synced_external",
                        available=True,
                        status="SYNC_PENDING" if (source is None or source.status == "SYNC_PENDING") else source.status,
                        video_path=str(action_video),
                        video_file_name=action_video.name,
                        width_px=w,
                        height_px=h,
                        duration_us=dur_us,
                        fps=fps_val,
                        total_frames=total_f,
                        frame_index_base=0,
                        video_sha256=video_sha256_fingerprint(
                            action_video, self._media_cache_dir(request.project_id, recording_id)
                        ),
                        created_at_utc=_utc_now(),
                        video_identity_key=compute_video_identity_key("synced_external", "action_scene", action_video.name),
                    )
            # A stale or missing persisted selection must never make an
            # original-only project unusable.  Resolve is intentionally
            # fail-closed for an explicit synced source, but falls back to the
            # immutable original source when the caller omitted the source ID.
            if request.source_id:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Analysis source '{request.source_id}' is unavailable.",
                )
            source = self._find_source(request.project_id, request.recording_id, "original_scene")
        if source is None:
            raise HeadGazeError(
                ErrorCode.RECORDING_NOT_FOUND,
                f"Recording '{request.recording_id}' was not found.",
            )
        return source

    def set_active_source(
        self, request: SetActiveAnalysisSourceRequest
    ) -> AnalysisSourceSelectionDTO:
        source = self._find_source(request.project_id, request.recording_id, request.source_id)
        if source is None or not source.available:
            if source is None:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Analysis source '{request.source_id}' is unavailable for recording '{request.recording_id}'.",
                )
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                source.unavailable_reason or "The requested analysis source is not ready.",
            )
        source_id = request.source_id
        if not source.selectable and source.full_source_id:
            source_id = source.full_source_id
        selections = self._read_selections(request.project_id)
        selections[request.recording_id] = source_id
        self._write_selections(request.project_id, selections)
        return AnalysisSourceSelectionDTO(
            project_id=request.project_id,
            recording_id=request.recording_id,
            active_source_id=source_id,
            source_kind=source.kind,
            source_status=source.status,
            updated_at_utc=_utc_now(),
        )

    def read_active_selections(self, project_id: str) -> dict[str, str]:
        """Return the persisted source selection map for one project.

        This small application boundary is used by recording-management
        commands when they need to audit or clean a selection.  Callers do
        not receive a filesystem path and therefore cannot bypass the source
        catalog's source-aware semantics.
        """

        return dict(self._read_selections(project_id))

    def set_active_selection(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
    ) -> None:
        """Persist a source selection during managed cleanup.

        Unlike :meth:`set_active_source`, this method intentionally does not
        resolve the source first.  It is only for a management transaction
        that has already moved a source package and needs to point the
        recording back to ``original_scene`` (or restore a prior value during
        rollback).
        """

        selections = self._read_selections(project_id)
        selections[str(recording_id)] = str(source_id)
        self._write_selections(project_id, selections)

    def remove_recording_selection(self, project_id: str, recording_id: str) -> None:
        """Remove the persisted source selection for one recording."""

        selections = self._read_selections(project_id)
        if str(recording_id) not in selections:
            return
        selections.pop(str(recording_id), None)
        self._write_selections(project_id, selections)

    def restore_active_selections(
        self,
        project_id: str,
        selections: dict[str, str],
    ) -> None:
        """Restore a previously read selection map after a failed mutation."""

        self._write_selections(project_id, dict(selections))

    def external_video_status(
        self,
        project_id: str,
        recording_id: str,
    ) -> dict[str, str | None]:
        """Inspect the recording's external/action video once.

        This is intentionally a backend read model helper.  ``detected``
        means that a readable action video was probed; it does *not* mean a
        synchronised analysis source has been published or is READY.
        """

        path = self._external_video(project_id, recording_id)
        if path is None:
            return {
                "status": "not_detected",
                "file_name": None,
                "reason": "External/action video was not found in the recording source.",
            }
        declared_link = False
        if path.is_symlink():
            recording_dir = self._recording_dir(project_id, recording_id)
            if recording_dir is not None:
                try:
                    relative_path = path.relative_to(recording_dir).as_posix()
                except ValueError:
                    relative_path = ""
                declared_link = bool(
                    relative_path
                    and resolve_declared_media_path(recording_dir, relative_path)
                    is not None
                )
        if (
            (path.is_symlink() and not declared_link)
            or not path.is_file()
            or not os.access(path, os.R_OK)
        ):
            return {
                "status": "unreadable",
                "file_name": path.name,
                "reason": "External/action video exists but is not readable.",
            }
        try:
            probe = probe_media_file(
                path,
                frame_count_policy=FrameCountPolicy.METADATA_ONLY,
            )
        except Exception as error:  # pragma: no cover - defensive media boundary
            return {
                "status": "unreadable",
                "file_name": path.name,
                "reason": f"External/action video probe failed: {error}",
            }
        width = getattr(probe, "width", None)
        height = getattr(probe, "height", None)
        if not (isinstance(width, int) and width > 0 and isinstance(height, int) and height > 0):
            return {
                "status": "unreadable",
                "file_name": path.name,
                "reason": "External/action video could not be decoded or probed.",
            }
        return {
            "status": "detected",
            "file_name": path.name,
            "reason": None,
        }

    # ------------------------------------------------------------------
    # Artifact reads used by application adapters, never by widgets
    # ------------------------------------------------------------------
    def fixation_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        *,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ) -> tuple[dict[str, Any], ...]:
        source = self._find_source(project_id, recording_id, source_id)
        if source is None or source.kind != "synced_external" or not source.available:
            if not (source_id and str(source_id).startswith("sync:")) and not (
                source is not None and getattr(source, "kind", "") == "synced_external"
            ):
                return ()
        path = self._artifact_path_for_source(project_id, recording_id, source_id, "fixation_transfer_csv")
        transfer_run_id = str(getattr(source, "transfer_run_id", "") or "").strip()
        event_run_id = str(getattr(source, "event_run_id", "") or "").strip()
        event_source_kind = str(
            (getattr(source, "provenance", None) or {}).get("event_source_kind") or ""
        ).strip()
        marker = self._file_marker(path)
        cache_key = (
            "fixation",
            marker,
            start_frame_index,
            frame_count,
            transfer_run_id,
            event_run_id,
            event_source_kind,
        )
        if marker is not None:
            with self._table_row_cache_lock:
                cached = self._table_row_cache.get(cache_key)
                if cached is not None:
                    return cached
        raw_rows = tuple(self._read_csv_window(path, start_frame_index, frame_count, "action_frame"))
        normalized = self._normalize_fixation_rows(raw_rows, path)
        if transfer_run_id or event_run_id or event_source_kind:
            # Compact materialized-view and v2 immutable bundle tables store
            # source-level lineage in dataset_meta/manifest rather than
            # repeating it on every row. Restore missing lineage fields from
            # the verified source while keeping any explicit row values intact.
            normalized = tuple(
                {
                    **row,
                    **(
                        {"transfer_run_id": str(row.get("transfer_run_id") or transfer_run_id)}
                        if transfer_run_id
                        else {}
                    ),
                    **(
                        {"event_run_id": str(row.get("event_run_id") or event_run_id)}
                        if event_run_id
                        else {}
                    ),
                    **(
                        {"event_source_kind": str(row.get("event_source_kind") or event_source_kind)}
                        if event_source_kind
                        else {}
                    ),
                }
                for row in normalized
            )
        if marker is not None:
            with self._table_row_cache_lock:
                if len(self._table_row_cache) > 64:
                    self._table_row_cache.pop(next(iter(self._table_row_cache)))
                self._table_row_cache[cache_key] = normalized
        return normalized

    def gaze_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        *,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ) -> tuple[dict[str, Any], ...]:
        source = self._find_source(project_id, recording_id, source_id)
        if source is None or source.kind != "synced_external" or not source.available:
            if not (source_id and str(source_id).startswith("sync:")) and not (
                source is not None and getattr(source, "kind", "") == "synced_external"
            ):
                return ()
        path = self._artifact_path_for_source(project_id, recording_id, source_id, "gaze_transfer_csv")
        parquet_path = self._artifact_path_for_source(project_id, recording_id, source_id, "gaze_parquet")
        use_parquet = False
        if parquet_path is not None and parquet_path.is_file():
            if path is None or not path.is_file():
                use_parquet = True
            else:
                try:
                    use_parquet = (
                        int(parquet_path.stat().st_mtime_ns) + 1_000_000_000
                        >= int(path.stat().st_mtime_ns)
                    )
                except OSError:
                    use_parquet = True
        if use_parquet and parquet_path is not None:
            pq_marker = self._file_marker(parquet_path)
            pq_cache_key = ("gaze_pq", pq_marker, start_frame_index, frame_count)
            if pq_marker is not None:
                with self._table_row_cache_lock:
                    cached = self._table_row_cache.get(pq_cache_key)
                    if cached is not None:
                        return cached
            try:
                import pyarrow.parquet as pq
                filters = None
                if start_frame_index is not None and frame_count is not None:
                    upper = start_frame_index + max(0, frame_count)
                    schema_names = set(pq.read_schema(parquet_path).names)
                    frame_column = next(
                        (
                            name
                            for name in ("action_frame_index", "action_frame")
                            if name in schema_names
                        ),
                        None,
                    )
                    if frame_column is not None:
                        filters = [
                            (frame_column, ">=", int(start_frame_index)),
                            (frame_column, "<", int(upper)),
                        ]
                table = pq.read_table(parquet_path, filters=filters)
                normalized = self._normalize_gaze_rows(
                    _table_rows_in_chunks(table), parquet_path
                )
                if pq_marker is not None:
                    with self._table_row_cache_lock:
                        if len(self._table_row_cache) > 64:
                            self._table_row_cache.pop(next(iter(self._table_row_cache)))
                        self._table_row_cache[pq_cache_key] = normalized
                return normalized
            except Exception:
                logger.warning(
                    "Sync gaze parquet read failed; the gaze window falls "
                    "back to the legacy results CSV or empty rows "
                    "(parquet=%s)",
                    parquet_path,
                    exc_info=True,
                )
        if path is None or not path.is_file():
            path = self._artifact_path_for_source(project_id, recording_id, source_id, "gaze_transfer_results_csv")
        csv_marker = self._file_marker(path)
        csv_cache_key = ("gaze_csv", csv_marker, start_frame_index, frame_count)
        if csv_marker is not None:
            with self._table_row_cache_lock:
                cached = self._table_row_cache.get(csv_cache_key)
                if cached is not None:
                    return cached
        # The published V2 gaze artifact uses ``action_frame_index``.  Keep
        # the legacy ``action_frame`` alias for older transfer runs; otherwise
        # a bounded prefetch silently reads the complete gaze CSV and delays
        # the first mapped fixation until the tail read completes.
        raw_rows = tuple(
            self._read_csv_window(
                path,
                start_frame_index,
                frame_count,
                ("action_frame_index", "action_frame"),
            )
        )
        normalized = self._normalize_gaze_rows(raw_rows, path)
        if csv_marker is not None:
            with self._table_row_cache_lock:
                if len(self._table_row_cache) > 64:
                    self._table_row_cache.pop(next(iter(self._table_row_cache)))
                self._table_row_cache[csv_cache_key] = normalized
        return normalized

    def scene_to_source_clock(
        self, project_id: str, recording_id: str, source_id: str
    ) -> Any:
        """Scene-clock -> video time of a synced source, or None.

        Read from the source's own ``frame_sync_map.csv``. Sources built before
        builder v2 have none (and their gaze frames are wrong too): they must
        be rebuilt rather than mapped with the linear alpha/beta.
        """
        from headgaze_v01.application.source_time_map import SceneToSourceClock
        from headgaze_v01.application.sync_frame_map import (
            FrameSyncMapError,
            load_frame_sync_map,
        )

        source = self._find_source(project_id, recording_id, source_id)
        if source is None or source.kind != "synced_external":
            return None
        path = self._artifact_path_for_source(
            project_id, recording_id, source_id, "frame_sync_map_csv"
        )
        marker = self._file_marker(path)
        if path is None or marker is None:
            return None
        cache_key = ("scene_clock", marker)
        with self._table_row_cache_lock:
            cached = self._table_row_cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            clock = SceneToSourceClock.from_frame_sync_map(load_frame_sync_map(path))
        except (FrameSyncMapError, ValueError):
            logger.warning("Unusable frame sync map in source %s (%s)", source_id, path, exc_info=True)
            return None
        with self._table_row_cache_lock:
            if len(self._table_row_cache) > 64:
                self._table_row_cache.pop(next(iter(self._table_row_cache)))
            self._table_row_cache[cache_key] = clock
        return clock

    def gaze_transfer_display_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        *,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """Return real gaze rows plus derived, display-only fixation points.

        The analytical ``gaze_transfer_rows`` contract remains unchanged.
        This view reads a small anchor margin around a requested window, then
        filters real and synthetic display rows back to the exclusive window.
        """

        source = self._find_source(project_id, recording_id, source_id)
        if source is None or source.kind != "synced_external" or not source.available:
            return ()
        count = int(frame_count) if frame_count is not None else None
        start = int(start_frame_index) if start_frame_index is not None else None
        pad = 3
        padded_start = max(0, start - pad) if start is not None else None
        padded_count = count + pad * 2 if count is not None else None
        real_rows = self.gaze_transfer_rows(
            project_id,
            recording_id,
            source_id,
            start_frame_index=padded_start,
            frame_count=padded_count,
        )
        if not real_rows:
            return ()

        fixation_rows = self.fixation_transfer_rows(project_id, recording_id, source_id)
        event_rows = self.event_time_projection_rows(project_id, recording_id, source_id)
        frame_sync_path = self._artifact_path_for_source(
            project_id, recording_id, source_id, "frame_sync_map_csv"
        )
        sync_marker = self._file_marker(frame_sync_path)
        sync_cache_key = ("frame_sync", sync_marker)
        frame_sync_rows: tuple[dict[str, Any], ...] | None = None
        if sync_marker is not None:
            with self._table_row_cache_lock:
                frame_sync_rows = self._table_row_cache.get(sync_cache_key)
        if frame_sync_rows is None:
            frame_sync_rows = tuple(self._read_csv_window(frame_sync_path, None, None, None))
            if sync_marker is not None:
                with self._table_row_cache_lock:
                    if len(self._table_row_cache) > 64:
                        self._table_row_cache.pop(next(iter(self._table_row_cache)))
                    self._table_row_cache[sync_cache_key] = frame_sync_rows
        action_pts_by_frame = self._action_pts_by_frame(source)
        if not frame_sync_rows or not action_pts_by_frame:
            # No guessed FPS or unrelated alignment map: the original rows
            # remain visible, while display interpolation fails closed.
            synthetic_rows: tuple[dict[str, Any], ...] = ()
        else:
            synthetic_rows = derive_fixation_display_points(
                real_rows,
                fixation_rows,
                event_rows,
                frame_sync_rows,
                action_pts_by_frame,
                start_frame_index=start,
                frame_count=count,
            )

        real_display: list[dict[str, Any]] = []
        for original in real_rows:
            row = dict(original)
            frame = _as_int(row.get("action_frame_index", row.get("action_frame")))
            if frame is None:
                continue
            if start is not None and frame < start:
                continue
            if start is not None and count is not None and frame >= start + count:
                continue
            pts_us = action_pts_by_frame.get(frame)
            if pts_us is not None:
                # Add presentation metadata on this display copy only.  The
                # analytical row, source timestamps, and membership stay as
                # published in the source artifact.
                row["display_time_us"] = int(pts_us)
            row["display_action_frame_index"] = frame
            row["is_synthetic"] = False
            real_display.append(row)

        combined = [*real_display, *synthetic_rows]
        return tuple(
            sorted(
                combined,
                key=lambda row: (
                    _as_int(row.get("action_frame_index", row.get("action_frame"))) or 0,
                    _as_int(row.get("sample_id"))
                    if _as_int(row.get("sample_id")) is not None
                    else 2**63 - 1,
                    str(row.get("transfer_fixation_id") or ""),
                ),
            )
        )

    def _action_pts_by_frame(self, source: AnalysisSourceDTO) -> dict[int, int]:
        pts_raw = (
            source.artifact_paths.get("action_pts_frame_map_csv")
            or source.artifact_paths.get("action_pts_frame_map")
        )
        pts_path = Path(pts_raw) if pts_raw else None
        if (pts_path is None or not pts_path.is_file()) and source.manifest_path:
            candidate_pts = Path(source.manifest_path).parent / "action_pts_frame_map.csv"
            if candidate_pts.is_file():
                pts_path = candidate_pts
        video_path = Path(source.video_path) if source.video_path else None
        pts_marker = self._file_marker(pts_path)
        video_marker = self._file_marker(video_path)
        cache_key = (pts_marker, video_marker)
        with self._action_pts_cache_lock:
            if cache_key in self._action_pts_cache:
                return dict(self._action_pts_cache[cache_key] or {})

            mapping: dict[int, int] = {}
            if pts_path is not None and pts_path.is_file():
                raw: list[tuple[int, int]] = []
                try:
                    with pts_path.open("r", encoding="utf-8", newline="") as stream:
                        for row in csv.DictReader(stream):
                            frame = _as_int(
                                row.get("frame_index")
                                or row.get("frame_idx")
                                or row.get("action_frame")
                                or row.get("frame")
                            )
                            time_us = _as_int(
                                row.get("frame_time_us")
                                or row.get("pts_us")
                                or row.get("timestamp_us")
                                or row.get("time_us")
                            )
                            if frame is not None and time_us is not None:
                                raw.append((frame, time_us))
                except OSError:
                    logger.debug(
                        "Action PTS CSV unreadable; display interpolation "
                        "falls back to the video PTS probe only (path=%s)",
                        pts_path,
                        exc_info=True,
                    )
                    raw = []
                if raw:
                    origin_us = min(value for _frame, value in raw)
                    mapping = {frame: value - origin_us for frame, value in raw}
            if not mapping and video_path is not None and video_path.is_file():
                cache_dir = self._media_cache_dir(source.project_id, source.recording_id)
                expected_hash = str(source.video_sha256 or "").strip().casefold()
                if not expected_hash or video_sha256_fingerprint(video_path, cache_dir).casefold() == expected_hash:
                    mapping = self._probe_action_pts_by_frame(video_path, cache_dir=cache_dir)
            self._action_pts_cache[cache_key] = dict(mapping) if mapping else None
            # This cache is process-local and bounded; source/video markers
            # make an updated or replaced file produce a distinct entry.
            if len(self._action_pts_cache) > 8:
                self._action_pts_cache.pop(next(iter(self._action_pts_cache)))
            return dict(mapping)

    @staticmethod
    def _file_marker(path: Path | None) -> tuple[str, int, int] | None:
        if path is None:
            return None
        try:
            stat = path.stat()
            return (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
        except OSError:
            return None

    @staticmethod
    def _probe_action_pts_by_frame(
        video_path: Path, cache_dir: Path | None = None
    ) -> dict[int, int]:
        # Packet-level PTS avoids decoding the whole video; the frame index is
        # the presentation-order position, normalized to the first PTS.
        pts_us = probe_video_frame_pts_us(video_path, cache_dir=cache_dir)
        if not pts_us:
            logger.debug(
                "ffprobe packet PTS probe unavailable; the action PTS map falls "
                "back to the recorded CSV (video=%s)",
                video_path,
            )
            return {}
        origin_us = pts_us[0]
        return {frame: value - origin_us for frame, value in enumerate(pts_us)}

    def _media_cache_dir(self, project_id: str, recording_id: str) -> Path | None:
        recording = self._recording_dir(project_id, recording_id)
        if recording is None:
            return None
        return recording / "derived" / MEDIA_CACHE_DIRNAME

    def event_time_projection_rows(
        self, project_id: str, recording_id: str, source_id: str
    ) -> tuple[dict[str, Any], ...]:
        source = self._find_source(project_id, recording_id, source_id)
        if source is None or source.kind != "synced_external" or not source.available:
            if not (source_id and str(source_id).startswith("sync:")) and not (
                source is not None and getattr(source, "kind", "") == "synced_external"
            ):
                return ()
        path = self._artifact_path_for_source(project_id, recording_id, source_id, "event_time_projection_csv")
        transfer_run_id = str(getattr(source, "transfer_run_id", "") or "").strip()
        alignment_id = str(getattr(source, "alignment_id", "") or "").strip()
        event_projection_id = str(getattr(source, "event_projection_id", "") or "").strip()
        event_run_id = str(getattr(source, "event_run_id", "") or "").strip()
        event_source_kind = str(
            (getattr(source, "provenance", None) or {}).get("event_source_kind") or ""
        ).strip()
        marker = self._file_marker(path)
        cache_key = (
            "event_proj",
            marker,
            transfer_run_id,
            alignment_id,
            event_projection_id,
            event_run_id,
            event_source_kind,
        )
        if marker is not None:
            with self._table_row_cache_lock:
                cached = self._table_row_cache.get(cache_key)
                if cached is not None:
                    return cached
        raw_rows = tuple(self._read_csv_window(path, None, None, None))
        normalized = self._normalize_event_rows(raw_rows, path)
        if (
            transfer_run_id
            or alignment_id
            or event_projection_id
            or event_run_id
            or event_source_kind
        ):
            normalized = tuple(
                {
                    **row,
                    **(
                        {"transfer_run_id": str(row.get("transfer_run_id") or transfer_run_id)}
                        if transfer_run_id
                        else {}
                    ),
                    **(
                        {"alignment_id": str(row.get("alignment_id") or alignment_id)}
                        if alignment_id
                        else {}
                    ),
                    **(
                        {
                            "event_projection_id": str(
                                row.get("event_projection_id") or event_projection_id
                            )
                        }
                        if event_projection_id
                        else {}
                    ),
                    **(
                        {"event_run_id": str(row.get("event_run_id") or event_run_id)}
                        if event_run_id
                        else {}
                    ),
                    **(
                        {"event_source_kind": str(row.get("event_source_kind") or event_source_kind)}
                        if event_source_kind
                        else {}
                    ),
                }
                for row in normalized
            )
        if marker is not None:
            with self._table_row_cache_lock:
                if len(self._table_row_cache) > 64:
                    self._table_row_cache.pop(next(iter(self._table_row_cache)))
                self._table_row_cache[cache_key] = normalized
        return normalized

    # ------------------------------------------------------------------
    # Source construction
    # ------------------------------------------------------------------
    def _original_source(self, source) -> AnalysisSourceDTO:
        return AnalysisSourceDTO(
            project_id=source.project_id,
            recording_id=source.recording_id,
            source_id="original_scene",
            kind="original_scene",
            display_name=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Original eye-tracker scene")),
            status="ORIGINAL_READY" if source.video_available else "ORIGINAL_UNAVAILABLE",
            available=bool(source.video_available),
            unavailable_reason=source.unavailable_reason,
            video_path=source.local_video_path or None,
            video_file_name=source.file_name,
            video_sha256=source.video_sha256,
            width_px=source.width_px,
            height_px=source.height_px,
            duration_us=source.duration_us,
            fps=source.fps,
            total_frames=source.total_frames,
            frame_index_base=source.frame_index_base,
            coordinate_space="scene_px",
            gaze_capabilities=["raw_gaze", "fixation"],
            event_capabilities=["event_run"],
            provenance={"raw_source_read_only": True, "source_schema_version": _SCHEMA_VERSION},
            video_identity_key=compute_video_identity_key("original_scene", "scene", source.file_name),
        )

    def _materialized_view_source(self, project_id: str, recording_id: str) -> AnalysisSourceDTO | None:
        recording = self._recording_dir(project_id, recording_id)
        candidates: list[Path] = []
        if recording is not None:
            candidates.append(recording / "views" / "action_external")
        try:
            canonical_root = self._store.prepare_project_derived_runs(project_id)
            candidates.append(canonical_root / recording_id / "views" / "action_external")
        except Exception:
            # A materialized view under the canonical derived-runs root is
            # skipped without any other signal when this probe fails.
            logger.info(
                "Derived-runs canonical root probe failed; materialized views "
                "under it are invisible (project_id=%s, recording_id=%s, "
                "root=prepare_project_derived_runs)",
                project_id,
                recording_id,
                exc_info=True,
            )
        try:
            for legacy_root in self._store.legacy_project_derived_runs_roots(project_id):
                candidates.append(legacy_root / recording_id / "views" / "action_external")
        except Exception:
            logger.debug(
                "Derived-runs legacy roots probe failed; legacy materialized "
                "views are invisible (project_id=%s, recording_id=%s)",
                project_id,
                recording_id,
                exc_info=True,
            )
        for view_dir in candidates:
            meta_path = view_dir / "dataset_meta.json"
            if meta_path.is_file():
                meta = self._read_json(meta_path)
                if meta.get("status") == "VERIFIED":
                    action_video = Path(meta.get("video_path", ""))
                    if not action_video.is_file() and recording is not None:
                        action_video = recording / "source" / str(meta.get("video_file", "sceneaction.mp4"))
                    if not action_video.is_file():
                        action_video = self._external_video(project_id, recording_id)
                    if action_video is not None and action_video.is_file():
                        transfer_run_id = str(meta.get("transfer_run_id") or "").strip()
                        fixation_path = view_dir / "fixations.csv"
                        # A materialized Action view is sufficient for the
                        # first, fixation-guided AOI pass: it supplies action
                        # frame ranges, positions, and durations. It is not an
                        # event/Statistics-ready Sync publication.
                        mapping_ready = bool(
                            transfer_run_id
                            and fixation_path.is_file()
                            and fixation_path.stat().st_size > 0
                        )
                        artifact_paths = {
                            "fixation_transfer_csv": str(fixation_path),
                            "event_time_projection_csv": str(view_dir / "events.csv"),
                            "gaze_transfer_csv": str(view_dir / "gaze.csv"),
                            "gaze_parquet": str(view_dir / "gaze_samples.parquet"),
                            "saccades_csv": str(view_dir / "saccades.csv"),
                            "blinks_csv": str(view_dir / "blinks.csv"),
                        }
                        return AnalysisSourceDTO(
                            project_id=project_id,
                            recording_id=recording_id,
                            source_id="sync:action_external",
                            kind="synced_external",
                            display_name=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "External action camera (pinned full package)")),
                            status="SYNC_MAPPING_READY" if mapping_ready else "SYNC_QA_BLOCKED",
                            available=mapping_ready,
                            unavailable_reason=(
                                None
                                if mapping_ready
                                else "The materialized external view has no transfer-pinned fixation table."
                            ),
                            video_path=str(action_video),
                            video_file_name=action_video.name,
                            video_sha256=video_sha256_fingerprint(
                                action_video, self._media_cache_dir(project_id, recording_id)
                            ),
                            width_px=int(meta.get("width_px") or 2160),
                            height_px=int(meta.get("height_px") or 3840),
                            duration_us=int(meta.get("total_frames", 0) / max(0.1, float(meta.get("fps", 29.97))) * 1_000_000),
                            fps=float(meta.get("fps") or 29.97),
                            total_frames=int(meta.get("total_frames") or 0),
                            coordinate_space="action_px",
                            gaze_capabilities=["fixation_transfer", "gaze_samples"],
                            event_capabilities=[],
                            transfer_run_id=transfer_run_id or None,
                            artifact_paths=artifact_paths,
                            provenance={**meta, "mapping_input_mode": "fixation_only"},
                            video_identity_key=compute_video_identity_key("synced_external", "action_scene", action_video.name),
                        )
        return None

    def _synced_sources(
        self,
        project_id: str,
        recording_id: str,
        *,
        include_workspace_root: bool = False,
        include_shared_roots: bool = True,
        additional_manifest_paths: tuple[Path, ...] = (),
        diagnostic_roots: tuple[Path, ...] | None = None,
        extra_diagnostic_candidates: tuple[Path, ...] = (),
    ) -> list[AnalysisSourceDTO]:
        result: list[AnalysisSourceDTO] = []
        materialized = self._materialized_view_source(project_id, recording_id)
        if materialized is not None:
            result.append(materialized)
        manifest_paths = self._candidate_manifests(
            project_id,
            recording_id,
            include_workspace_root=include_workspace_root,
            include_shared_roots=include_shared_roots,
            additional_paths=additional_manifest_paths,
        )
        for manifest_path in manifest_paths:
            source = self._source_from_manifest(project_id, recording_id, manifest_path)
            if source is not None:
                result.append(source)
        result.extend(
            self._diagnostic_sources(
                project_id,
                recording_id,
                manifest_paths,
                roots=diagnostic_roots,
                extra_candidates=extra_diagnostic_candidates,
            )
        )
        # Versioned immutable revisions are ordered newest-first.  Keep the
        # fixed historical view discoverable, but visibly last so it cannot
        # masquerade as the current full source.
        result.sort(
            key=lambda item: (
                0 if item.source_id == "sync:action_external" else 1,
                item.created_at_utc,
                item.source_id,
            ),
            reverse=True,
        )
        seen: set[str] = set()
        return [item for item in result if not (item.source_id in seen or seen.add(item.source_id))]

    def _diagnostic_sources(
        self,
        project_id: str,
        recording_id: str,
        manifest_paths: tuple[Path, ...],
        roots: tuple[Path, ...] | None = None,
        extra_candidates: tuple[Path, ...] = (),
    ) -> list[AnalysisSourceDTO]:
        """Expose incomplete Sync attempts as disabled, truthful catalog rows.

        A transfer directory without a published manifest is diagnostic state,
        not an analysis source.  Keeping it in the catalog makes the recording
        card explain why external analysis is disabled while preserving the
        invariant that only ``READY`` + ``READY`` marker artifacts are
        selectable.  This also covers legacy attempts created before the
        immutable publisher was introduced.

        ``roots`` narrows the loose-file scan (project-level listings pass the
        recording-scoped roots only); ``extra_candidates`` injects
        ownership-attributed candidates from roots that were scanned once for
        the whole project.
        """
        action_video = self._external_video(project_id, recording_id)
        if action_video is None:
            return []
        published_roots = {path.parent.resolve() for path in manifest_paths}
        candidates: list[Path] = list(extra_candidates)
        recording = self._recording_dir(project_id, recording_id)
        scoped_roots: list[Path] = []
        for root in (
            roots
            if roots is not None
            else self._candidate_sync_roots(project_id, recording_id)
        ):
            if not root.is_dir():
                continue
            # Loose diagnostic files have no manifest ownership gate. Never
            # scan the workspace fallback and attribute peer attempts here.
            if root.resolve() == self._store.workspace_root.resolve():
                continue
            resolved_root = root.resolve()
            if (
                recording is not None
                and resolved_root.is_relative_to(recording.resolve())
            ) or (root.name == "sync" and root.parent.name == recording_id):
                scoped_roots.append(resolved_root)
            try:
                for status_path in root.rglob("run_status.json"):
                    run_root = status_path.parent.parent
                    if run_root.resolve() in published_roots:
                        continue
                    if run_root not in candidates:
                        candidates.append(run_root)
                for alignment_path in root.rglob("alignment_result.json"):
                    run_root = alignment_path.parent
                    if run_root.resolve() in published_roots:
                        continue
                    if run_root not in candidates:
                        candidates.append(run_root)
            except OSError:
                continue
        if not candidates:
            # The external camera is present, but no transfer attempt has
            # created a diagnostic directory yet.  Keep this identity cheap:
            # listing sources must not read the loose video before playback.
            fingerprint = _diagnostic_video_fingerprint(action_video)
            candidates = [Path(f"__unpublished__:{fingerprint}")]

        result: list[AnalysisSourceDTO] = []
        for run_root in sorted(candidates, key=lambda path: str(path)):
            status = "SYNC_PENDING"
            reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "An external video was found, but the synced derived source is not published yet."))
            created_at = ""
            source_id_suffix = run_root.name
            if run_root.name.startswith("__unpublished__:"):
                source_id_suffix = run_root.name
            else:
                status_payload = self._read_json(run_root / "checkpoints" / "run_status.json")
                alignment_payload = self._read_json(run_root / "alignment_result.json")
                owners = (status_payload, alignment_payload)
                if any(
                    str(payload.get(field) or "").strip() not in ("", expected)
                    for payload in owners
                    for field, expected in (
                        ("project_id", project_id),
                        ("recording_id", recording_id),
                    )
                ):
                    continue
                path_is_scoped = any(
                    run_root.resolve().is_relative_to(root) for root in scoped_roots
                )
                has_explicit_owner = all(
                    any(str(payload.get(field) or "").strip() == expected for payload in owners)
                    for field, expected in (
                        ("project_id", project_id),
                        ("recording_id", recording_id),
                    )
                )
                if not path_is_scoped and not has_explicit_owner:
                    continue
                raw_status = str(status_payload.get("status") or "").casefold()
                created_at = str(
                    status_payload.get("completed")
                    or status_payload.get("started")
                    or alignment_payload.get("created_at_utc")
                    or ""
                )
                if raw_status in {"failed", "aborted", "cancelled", "canceled"}:
                    status = "SYNC_FAILED"
                    reason = str(
                        status_payload.get("reason")
                        or CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The sync run failed or was cancelled. Run it again and publish a derived source that passes QA."))
                    )
                elif raw_status in {"completed", "complete", "success", "succeeded"}:
                    status = "SYNC_QA_BLOCKED"
                    reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Sync computation finished, but no validated READY derived source was produced yet."))
                elif str(alignment_payload.get("status") or "").casefold() == "ok":
                    status = "SYNC_QA_BLOCKED"
                    reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Time alignment has a result, but the spatial transfer is not published as a READY data source yet."))
                elif raw_status:
                    status = "SYNC_PENDING"
                    reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The sync task is still running or has not finished QA."))
            result.append(
                AnalysisSourceDTO(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=f"sync:diagnostic:{source_id_suffix}",
                    kind="synced_external",
                    display_name=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "External camera · unavailable")),
                    status=status,
                    available=False,
                    unavailable_reason=reason,
                    video_path=str(action_video),
                    video_file_name=action_video.name,
                    video_sha256="",
                    coordinate_space="action_px",
                    created_at_utc=created_at,
                    provenance={
                        "raw_source_read_only": True,
                        "diagnostic_only": True,
                        "external_video": str(action_video),
                    },
                    video_identity_key=compute_video_identity_key("synced_external", "action_scene", action_video.name),
                )
            )
        return result

    def _recording_dir(self, project_id: str, recording_id: str) -> Path | None:
        try:
            p = self._store.recording_path(project_id, recording_id)
            if p.is_dir():
                return p
        except Exception:
            pass
        try:
            recs_dir = self._store.recordings_dir(project_id)
            if recs_dir.is_dir():
                for child in recs_dir.iterdir():
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    if child.name == recording_id:
                        return child
                    mf = child / "manifest.json"
                    if mf.is_file():
                        m = self._read_json(mf)
                        for k in ("participant_id", "display_label", "name"):
                            if str(m.get(k) or "").strip().lower() == str(recording_id).strip().lower():
                                return child
        except Exception:
            pass
        repo_root = getattr(self._store, "workspace_root", Path("."))
        for root in (
            repo_root / "materials" / "demo_data" / "Demo_DataSol",
            repo_root.parent / "materials" / "demo_data" / "Demo_DataSol",
        ):
            cand = root / recording_id
            if cand.is_dir():
                return cand
        return None

    def _attribute_shared_manifests(
        self,
        roots: tuple[Path, ...],
        recording_ids: tuple[str, ...],
    ) -> dict[str, list[Path]]:
        """One shared-root scan, attributed to recordings by ownership.

        Attribution prefers the manifest's own ``recording_id``; manifests
        without one (e.g. immutable v2 bundles, whose identity is their
        directory) fall back to a path component match.  Unattributable
        manifests are skipped — the per-recording catalog contract would
        reject them anyway.
        """
        result: dict[str, list[Path]] = {}
        known = set(recording_ids)
        for root in roots:
            if not root.is_dir():
                continue
            try:
                paths = [path for path in root.rglob("manifest.json") if path.is_file()]
            except OSError:
                continue
            for path in paths:
                payload = self._read_json(path)
                recording_id = str(payload.get("recording_id") or "").strip()
                if recording_id not in known:
                    recording_id = next(
                        (
                            candidate
                            for candidate in known
                            if candidate in path.parts
                        ),
                        "",
                    )
                if not recording_id:
                    continue
                result.setdefault(recording_id, []).append(path)
        return result

    def _collect_shared_diagnostic_candidates(
        self,
        roots: tuple[Path, ...],
        project_id: str,
        recording_ids: tuple[str, ...],
    ) -> dict[str, list[Path]]:
        """One shared-root diagnostic scan, attributed by payload ownership.

        Mirrors the ownership gate in :meth:`_diagnostic_sources`: a loose
        run directory below a shared root is only attributed when its status
        or alignment payload names this project and one of its recordings.
        Unowned candidates stay invisible, exactly as the per-recording scan
        would drop them.
        """
        result: dict[str, list[Path]] = {}
        known = set(recording_ids)
        for root in roots:
            if not root.is_dir():
                continue
            try:
                status_paths = list(root.rglob("run_status.json"))
                alignment_paths = list(root.rglob("alignment_result.json"))
            except OSError:
                continue
            for status_path in status_paths:
                run_root = status_path.parent.parent
                payload = self._read_json(status_path)
                if str(payload.get("project_id") or "").strip() != project_id:
                    continue
                recording_id = str(payload.get("recording_id") or "").strip()
                if recording_id in known:
                    result.setdefault(recording_id, []).append(run_root)
            for alignment_path in alignment_paths:
                run_root = alignment_path.parent
                payload = self._read_json(alignment_path)
                if str(payload.get("project_id") or "").strip() != project_id:
                    continue
                recording_id = str(payload.get("recording_id") or "").strip()
                if recording_id in known:
                    result.setdefault(recording_id, []).append(run_root)
        return result

    def _project_shared_sync_roots(
        self, project_id: str, *, include_legacy_workspace: bool = False
    ) -> tuple[Path, ...]:
        """Roots shared by every recording of a project.

        ``<project>/derived/sync`` hosts transfer runs for the whole project;
        scanning it once per recording (the historical behaviour) re-walks the
        same tree N times during one project listing.  The recursive
        ``workspace_root`` fallback is a legacy-layout compatibility scan and
        is only included through the explicit legacy discovery entry.
        """
        try:
            project = self._store.project_path(project_id)
        except Exception:
            project = self._store.workspace_root / "projects" / project_id
        roots: list[Path] = [project / "derived" / "sync"]
        if include_legacy_workspace:
            roots.append(self._store.workspace_root)
        return tuple(roots)

    def _recording_scoped_sync_roots(
        self, project_id: str, recording_id: str
    ) -> tuple[Path, ...]:
        """Roots that can only belong to one recording."""
        try:
            project = self._store.project_path(project_id)
        except Exception:
            project = self._store.workspace_root / "projects" / project_id
        recording = self._recording_dir(project_id, recording_id)
        res: list[Path] = []
        try:
            canonical_root = self._store.prepare_project_derived_runs(project_id)
            res.append(canonical_root / recording_id / "sync")
        except Exception:
            logger.info(
                "Derived-runs canonical root probe failed; sync transfer runs "
                "under it are invisible (project_id=%s, recording_id=%s, "
                "root=prepare_project_derived_runs)",
                project_id,
                recording_id,
                exc_info=True,
            )
        if recording is not None and recording.is_dir():
            res.append(recording / "derived" / "sync")
            res.append(recording)
            res.append(recording / "gaze_transfer_output")
            for d in recording.iterdir():
                if d.is_dir() and any(k in d.name.lower() for k in ("sync", "transfer", "gaze")):
                    res.append(d)
        try:
            for legacy_root in self._store.legacy_project_derived_runs_roots(project_id):
                res.append(legacy_root / recording_id / "sync")
        except Exception:
            logger.debug(
                "Derived-runs legacy roots probe failed; legacy sync transfer "
                "runs are invisible (project_id=%s, recording_id=%s)",
                project_id,
                recording_id,
                exc_info=True,
            )
        return tuple(res)

    def _candidate_sync_roots(
        self,
        project_id: str,
        recording_id: str,
        *,
        include_workspace_root: bool = False,
        include_shared_roots: bool = True,
    ) -> tuple[Path, ...]:
        scoped = self._recording_scoped_sync_roots(project_id, recording_id)
        if not include_shared_roots:
            return scoped
        res: list[Path] = list(scoped)
        try:
            project = self._store.project_path(project_id)
        except Exception:
            project = self._store.workspace_root / "projects" / project_id
        res.append(project / "derived" / "sync")
        if include_workspace_root:
            res.append(self._store.workspace_root)
        return tuple(res)

    def _external_video(self, project_id: str, recording_id: str) -> Path | None:
        recording = self._recording_dir(project_id, recording_id)
        if recording is None:
            return None
        # Shared resolver (settings batch B): one basename list with
        # case-insensitive matching for every consumer; a configured stem
        # provider can widen discovery without touching this service again.
        stems = stems_from_provider(
            getattr(self, "external_video_stems_provider", None)
        )
        return resolve_external_video(recording, stems)

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _candidate_manifests(
        self,
        project_id: str,
        recording_id: str,
        *,
        include_workspace_root: bool = False,
        include_shared_roots: bool = True,
        additional_paths: tuple[Path, ...] = (),
    ) -> tuple[Path, ...]:
        candidates: list[Path] = list(additional_paths)
        roots = self._candidate_sync_roots(
            project_id,
            recording_id,
            include_workspace_root=include_workspace_root,
            include_shared_roots=include_shared_roots,
        )
        for root in roots:
            if not root.is_dir():
                continue
            try:
                candidates.extend(path for path in root.rglob("manifest.json") if path.is_file())
            except OSError:
                continue
        return tuple(dict.fromkeys(path.resolve() for path in candidates))

    def _source_from_manifest(
        self, project_id: str, recording_id: str, manifest_path: Path
    ) -> AnalysisSourceDTO | None:
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return None
        if payload.get("schema_version") == _IMMUTABLE_SOURCE_SCHEMA_VERSION:
            revision_id = str(payload.get("source_revision_id") or "").strip()
            source_id = str(payload.get("source_id") or "").strip()
            if revision_id and source_id == f"sync:{revision_id}":
                cache_key = (str(project_id), str(recording_id), source_id)
                marker = self._immutable_manifest_marker(manifest_path)
                if marker is not None:
                    with self._immutable_source_cache_lock:
                        cached = self._immutable_source_cache.get(cache_key)
                        if cached is not None and cached[0] == marker:
                            return cached[1]
                        source = self._source_from_immutable_manifest(
                            project_id, recording_id, manifest_path, payload
                        )
                        self._immutable_source_cache[cache_key] = (marker, source)
                        return source
            return self._source_from_immutable_manifest(
                project_id, recording_id, manifest_path, payload
            )
        if payload.get("schema_version") != _SCHEMA_VERSION:
            return None
        if str(payload.get("project_id", project_id)) != project_id or str(
            payload.get("recording_id", recording_id)
        ) != recording_id:
            return None
        if str(payload.get("source_kind", "synced_external")) != "synced_external":
            return None
        transfer_run_id = str(payload.get("transfer_run_id", "")).strip()
        source_id = str(payload.get("source_id") or (f"sync:{transfer_run_id}" if transfer_run_id else "")).strip()
        if not source_id:
            return None
        ready_marker = manifest_path.parent / "READY"
        raw_status = str(payload.get("status", "SYNC_QA_BLOCKED")).upper()
        status_aliases = {
            "PENDING": "SYNC_PENDING",
            "RUNNING": "SYNC_PENDING",
            "COMPLETED": "SYNC_QA_BLOCKED",
            "FAILED": "SYNC_FAILED",
            "CANCELLED": "SYNC_FAILED",
            "QA_BLOCKED": "SYNC_QA_BLOCKED",
            # Accept the public catalog vocabulary when a manifest was
            # produced by a newer publisher, while retaining the on-disk
            # READY marker as the authoritative availability gate.
            "SYNC_READY": "READY",
            "SYNC_PENDING": "SYNC_PENDING",
            "SYNC_FAILED": "SYNC_FAILED",
            "SYNC_QA_BLOCKED": "SYNC_QA_BLOCKED",
        }
        normalized_status = status_aliases.get(raw_status, raw_status)
        available = normalized_status == "READY" and ready_marker.is_file()
        status = "SYNC_READY" if available else normalized_status
        missing = self._missing_artifacts(manifest_path.parent, payload)
        # A selectable external source must carry the complete Sync lineage.
        # The transfer ID alone is not enough to identify the temporal map or
        # the EVT projection consumed by downstream AOI/Epoch/Statistics
        # services.  Keep incomplete manifests visible for diagnostics, but
        # never expose them as READY/selectable sources.
        expected_source_id = f"sync:{transfer_run_id}" if transfer_run_id else ""
        if expected_source_id and source_id != expected_source_id:
            missing.append("source_id/transfer_run_id")
        for field in (
            "alignment_id",
            "event_projection_id",
        ):
            if not str(payload.get(field) or "").strip():
                missing.append(f"manifest.{field}")
        has_transfer_data = (
            (manifest_path.parent / "gaze_transfer_results.csv").is_file()
            or (manifest_path.parent / "fixation_transfer.csv").is_file()
        )
        if not str(payload.get("event_run_id") or "").strip() and not has_transfer_data:
            missing.append("manifest.event_run_id")
        # The marker and the manifest status are both gates.  Transfer files
        # alone do not upgrade a QA-blocked/completed attempt into a runnable
        # source; doing so would re-expose the pre-materialized bundle that
        # lacks the fixation-only publication contract.
        if not ready_marker.is_file():
            missing.append("READY marker")
            if normalized_status == "READY":
                status = "SYNC_QA_BLOCKED"
        if missing:
            available = False
            status = "SYNC_QA_BLOCKED" if normalized_status == "READY" else status
        video = payload.get("video", {}) if isinstance(payload.get("video"), dict) else {}
        video_path = self._resolve_manifest_path(manifest_path.parent, video.get("path"))
        # A manifest is an untrusted derived file.  Even though it is found
        # below one of the catalog roots, its path fields must not let a
        # corrupted/hand-edited bundle make the application read arbitrary
        # files outside the configured workspace.
        try:
            if video_path is not None:
                video_path.relative_to(self._store.workspace_root.resolve())
        except (OSError, ValueError):
            video_path = None
        if video_path is None or not video_path.is_file():
            video_path = self._external_video(project_id, recording_id)
        if video_path is None or not video_path.is_file():
            available = False
            status = "SYNC_QA_BLOCKED" if raw_status == "READY" else status
            missing = [*missing, "external video"]

        if (
            not missing
            and normalized_status == "READY"
            and ready_marker.is_file()
            and video_path is not None
            and video_path.is_file()
            and has_transfer_data
        ):
            available = True
            status = "SYNC_READY"

        legacy_cache_dir = self._media_cache_dir(project_id, recording_id)
        if not str(video.get("sha256") or "").strip() and video_path is not None and video_path.is_file():
            video["sha256"] = video_sha256_fingerprint(video_path, legacy_cache_dir)
            status = "SYNC_QA_BLOCKED" if raw_status == "READY" else status
            missing.append("video.sha256")
        # A READY marker is not sufficient if an immutable input/artifact was
        # replaced after publication.  Prefer an explicit STALE state so the
        # selector can explain why the source is disabled instead of silently
        # falling back to a different run.
        fingerprints = (
            payload.get("provenance", {})
            if isinstance(payload.get("provenance"), dict)
            else {}
        ).get("artifact_files_sha256", {})
        fingerprints = _posix_checksum_map(fingerprints)
        if isinstance(fingerprints, dict):
            for artifact_name, expected in fingerprints.items():
                if not expected:
                    continue
                artifact_path = self._resolve_artifact_path(
                    manifest_path.parent, artifact_name
                )
                if artifact_path is not None and artifact_name == VIDEO_LINK_ARTIFACT:
                    actual = self._bundle_video_sha256(
                        manifest_path.parent, artifact_path, legacy_cache_dir
                    )
                else:
                    actual = _sha256(artifact_path) if artifact_path is not None and artifact_path.is_file() else ""
                if artifact_path is None or not artifact_path.is_file() or actual != str(expected):
                    available = False
                    status = "STALE"
                    missing.append(f"checksum:{artifact_name}")
        expected_video_sha = str(video.get("sha256") or "")
        if expected_video_sha and video_path is not None and video_path.is_file():
            if video_sha256_fingerprint(video_path, legacy_cache_dir) != expected_video_sha:
                available = False
                status = "STALE"
                missing.append("checksum:external video")
        qa_payload = payload.get("qa") if isinstance(payload.get("qa"), dict) else {}
        reason = None if available else str(
            payload.get("unavailable_reason")
            or qa_payload.get("reason")
            or ("Missing: " + ", ".join(missing) if missing else "Sync artifact is not READY.")
        )
        return AnalysisSourceDTO(
            project_id=project_id,
            recording_id=recording_id,
            source_id=source_id,
            kind="synced_external",
            display_name=str(payload.get("display_name") or CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "External camera · synced"))),
            status=status,
            available=available,
            unavailable_reason=reason,
            video_path=str(video_path) if video_path else None,
            video_file_name=str(video.get("file_name") or (video_path.name if video_path else "")),
            video_sha256=str(video.get("sha256") or ""),
            width_px=int(video.get("width_px") or 0),
            height_px=int(video.get("height_px") or 0),
            duration_us=int(video.get("duration_us") or 0),
            fps=float(video.get("fps") or 0.0),
            total_frames=int(video.get("total_frames") or 0),
            frame_index_base=int(video.get("frame_index_base") or 0),
            coordinate_space="action_px",
            gaze_capabilities=list(
                payload["gaze_capabilities"]
                if isinstance(payload.get("gaze_capabilities"), list)
                else ["fixation_transfer"]
            ),
            event_capabilities=list(
                payload["event_capabilities"]
                if isinstance(payload.get("event_capabilities"), list)
                else ["event_time_projection"]
            ),
            transfer_run_id=transfer_run_id or None,
            event_run_id=str(payload.get("event_run_id") or "") or None,
            alignment_id=str(payload.get("alignment_id") or "") or None,
            event_projection_id=str(payload.get("event_projection_id") or "") or None,
            manifest_sha256=_sha256(manifest_path),
            manifest_path=str(manifest_path),
            artifact_paths={
                str(key): str(self._resolve_artifact_path(manifest_path.parent, value) or "")
                for key, value in (payload.get("artifacts") or {}).items()
            },
            created_at_utc=str(payload.get("created_at_utc") or ""),
            provenance=dict(payload.get("provenance") or {}),
            video_identity_key=str(
                payload.get("video_identity_key")
                or compute_video_identity_key(
                    "synced_external",
                    str(payload.get("video_role") or "action_scene"),
                    str(video.get("file_name") or (video_path.name if video_path else "")),
                )
            ),
        )

    def _source_from_immutable_manifest(
        self,
        project_id: str,
        recording_id: str,
        manifest_path: Path,
        payload: dict[str, Any],
    ) -> AnalysisSourceDTO | None:
        """Resolve the v2 full source without any legacy path fallbacks.

        A v2 bundle is self-contained.  Its action video, projected tables,
        event crosswalk, PTS map and input snapshots all live below the
        manifest directory and are authenticated by the manifest checksum
        map.  In particular, an unavailable/corrupt v2 source must never be
        replaced with the recording's loose ``action.mp4`` or another run's
        latest artifact.
        """
        root = manifest_path.parent.resolve()
        if str(payload.get("project_id", project_id)) != project_id or str(
            payload.get("recording_id", recording_id)
        ) != recording_id:
            return None
        if str(payload.get("source_kind") or "") != "synced_external":
            return None

        revision_id = str(payload.get("source_revision_id") or "").strip()
        source_id = str(payload.get("source_id") or "").strip()
        if not revision_id or source_id != f"sync:{revision_id}":
            return None

        lineage = payload.get("lineage") if isinstance(payload.get("lineage"), dict) else {}
        alignment = payload.get("alignment") if isinstance(payload.get("alignment"), dict) else {}
        transfer = payload.get("transfer") if isinstance(payload.get("transfer"), dict) else {}
        event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
        video = payload.get("video") if isinstance(payload.get("video"), dict) else {}
        provenance = payload.get("provenance") if isinstance(payload.get("provenance"), dict) else {}
        qa = payload.get("qa") if isinstance(payload.get("qa"), dict) else {}

        parent_source_id = str(
            payload.get("parent_source_id") or lineage.get("parent_source_id") or ""
        ).strip()
        alignment_id = str(
            alignment.get("alignment_id") or lineage.get("alignment_id") or ""
        ).strip()
        transfer_run_id = str(
            transfer.get("transfer_run_id") or lineage.get("transfer_run_id") or ""
        ).strip()
        event_run_id = str(
            event.get("event_run_id") or lineage.get("event_run_id") or ""
        ).strip()
        event_source_kind = str(
            event.get("source_kind")
            or lineage.get("event_source_kind")
            or provenance.get("event_identity_source")
            or ""
        ).strip()
        vendor_fallback = event_source_kind == "vendor_native_fallback"
        event_projection_id = str(
            event.get("event_projection_id")
            or payload.get("event_projection_id")
            or ""
        ).strip()
        missing = self._missing_immutable_artifacts(
            root, payload, workspace_root=self._store.workspace_root
        )
        for name, value in (
            ("parent_source_id", parent_source_id),
            ("alignment_id", alignment_id),
            ("transfer_run_id", transfer_run_id),
            ("event_projection_id", event_projection_id),
            ("lineage.action_video_sha256", lineage.get("action_video_sha256")),
            ("lineage.action_pts_frame_map_sha256", lineage.get("action_pts_frame_map_sha256")),
            ("lineage.transfer_manifest_sha256", lineage.get("transfer_manifest_sha256")),
        ):
            if not str(value or "").strip():
                missing.append(name)
        if not event_run_id and not vendor_fallback:
            missing.append("event_run_id")
        if vendor_fallback:
            source_lineage = event.get("source_lineage")
            if not isinstance(source_lineage, dict):
                source_lineage = lineage.get("event_source_lineage")
            if not isinstance(source_lineage, dict):
                source_lineage = {}
            for name, value in (
                ("event.source_kind", event_source_kind),
                ("event.source_lineage.project_id", source_lineage.get("project_id")),
                ("event.source_lineage.recording_id", source_lineage.get("recording_id")),
                ("event.source_lineage.source_gaze_sha256", source_lineage.get("source_gaze_sha256")),
            ):
                if not str(value or "").strip():
                    missing.append(name)
        if parent_source_id != "original_scene":
            missing.append("parent_source_id=original_scene")

        ready_marker = root / "READY"
        raw_status = str(payload.get("status") or "").upper()
        if raw_status != "READY":
            missing.append("manifest.status=READY")
        if not ready_marker.is_file():
            missing.append("READY marker")

        artifacts = payload.get("artifacts") if isinstance(payload.get("artifacts"), dict) else {}
        fingerprints = _posix_checksum_map(provenance.get("artifact_files_sha256"))
        workspace_root = self._store.workspace_root
        cache_dir = self._media_cache_dir(project_id, recording_id)
        checksum_failure = False
        try:
            publication_mtime_ns = max(
                int(manifest_path.stat().st_mtime_ns),
                int(ready_marker.stat().st_mtime_ns) if ready_marker.is_file() else 0,
            )
        except OSError:
            publication_mtime_ns = 0
        if isinstance(fingerprints, dict):
            for relative, expected in fingerprints.items():
                if relative == VIDEO_LINK_ARTIFACT:
                    path = self._resolve_linked_video_path(root, relative, workspace_root)
                    actual = self._bundle_video_sha256(root, path, cache_dir)
                else:
                    path = self._resolve_artifact_path(root, relative)
                    actual = ""
                    if path is not None and path.is_file():
                        try:
                            st = path.stat()
                            if (
                                publication_mtime_ns > 0
                                and int(st.st_size) > _FAST_IMMUTABLE_ARTIFACT_BYTES
                                and int(st.st_mtime_ns) <= publication_mtime_ns
                                and str(expected or "").strip()
                            ):
                                actual = str(expected)
                            else:
                                actual = _sha256(path)
                        except OSError:
                            actual = _sha256(path)
                if (
                    path is None
                    or not path.is_file()
                    or not str(expected or "").strip()
                    or actual != str(expected)
                ):
                    checksum_failure = True
                    missing.append(f"checksum:{relative}")

        video_path = self._resolve_linked_video_path(
            root, artifacts.get("video"), workspace_root
        )
        if video_path is None or not video_path.is_file():
            missing.append("artifacts.video")
        expected_video_sha = str(
            video.get("sha256") or lineage.get("action_video_sha256") or ""
        ).strip()
        if video_path is not None and video_path.is_file() and expected_video_sha:
            if self._bundle_video_sha256(root, video_path, cache_dir) != expected_video_sha:
                checksum_failure = True
                missing.append("checksum:video")

        snapshot_path = self._resolve_artifact_path(root, artifacts.get("alignment_snapshot_json"))
        snapshot = self._read_json(snapshot_path) if snapshot_path is not None else {}
        time_map = snapshot.get("time_map") if isinstance(snapshot.get("time_map"), dict) else {}
        snapshot_status = str(snapshot.get("status") or "").casefold()
        snapshot_alignment = str(snapshot.get("alignment_id") or "").strip()
        if snapshot.get("accepted") is not True or snapshot_status not in {"ok", "accepted", "completed"}:
            missing.append("accepted alignment snapshot")
        if snapshot_alignment and snapshot_alignment != alignment_id:
            missing.append("alignment snapshot identity")
        if _as_float(time_map.get("alpha")) is None or (_as_float(time_map.get("alpha")) or 0) <= 0:
            missing.append("alignment snapshot time_map.alpha")
        if _as_float(time_map.get("beta_sec")) is None:
            missing.append("alignment snapshot time_map.beta_sec")

        # Preserve the semantic distinction between a stale immutable bundle
        # and an unpublished/QA-blocked attempt in the catalog.
        if checksum_failure:
            status = "STALE"
        elif raw_status == "READY" and ready_marker.is_file() and not missing:
            status = "SYNC_READY"
        else:
            status = "SYNC_QA_BLOCKED"
        available = status == "SYNC_READY"
        reason = None if available else (
            str(payload.get("unavailable_reason") or qa.get("reason") or "").strip()
            or "Missing: " + ", ".join(dict.fromkeys(missing))
        )
        artifact_paths = {
            str(key): str(self._resolve_artifact_path(root, value) or "")
            for key, value in artifacts.items()
        }
        source_provenance = {
            **provenance,
            "immutable_source": True,
            "source_schema_version": str(payload.get("schema_version") or ""),
            "lineage": lineage,
            "event_identity_preserved": bool(event.get("identity_preserved")),
            "event_membership_preserved": bool(event.get("membership_preserved")),
            "event_source_kind": event_source_kind,
            "event_source_lineage": event.get("source_lineage") or lineage.get("event_source_lineage") or {},
        }
        return AnalysisSourceDTO(
            project_id=project_id,
            recording_id=recording_id,
            source_id=source_id,
            kind="synced_external",
            display_name=str(payload.get("display_name") or CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "External camera · full synced analysis source"))),
            status=status,
            available=available,
            unavailable_reason=reason,
            video_path=str(video_path) if video_path is not None and video_path.is_file() else None,
            video_file_name=str(video.get("file_name") or (video_path.name if video_path else "")),
            video_sha256=expected_video_sha,
            width_px=int(video.get("width_px") or 0),
            height_px=int(video.get("height_px") or 0),
            duration_us=int(video.get("duration_us") or 0),
            fps=float(video.get("fps") or 0.0),
            total_frames=int(video.get("total_frames") or 0),
            frame_index_base=int(video.get("frame_index_base") or 0),
            coordinate_space=str(
                (payload.get("coordinates") or {}).get("effective_space") or "action_px"
            ),
            gaze_capabilities=list(payload.get("gaze_capabilities") or []),
            event_capabilities=list(payload.get("event_capabilities") or []),
            transfer_run_id=transfer_run_id,
            # Vendor-native fallback is source-local event identity, not an
            # EventService run.  Keep the optional field truly null at the
            # API boundary so consumers cannot mistake an empty string for a
            # selected/local EVT run.
            event_run_id=event_run_id or None,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
            manifest_sha256=_sha256(manifest_path),
            manifest_path=str(manifest_path),
            artifact_paths=artifact_paths,
            created_at_utc=str(payload.get("created_at_utc") or ""),
            provenance=source_provenance,
            video_identity_key=str(
                payload.get("video_identity_key")
                or compute_video_identity_key(
                    "synced_external",
                    str(payload.get("video_role") or "action_scene"),
                    str(video.get("file_name") or (video_path.name if video_path else "")),
                )
            ),
        )

    @staticmethod
    def _resolve_manifest_path(root: Path, value: Any) -> Path | None:
        if not value:
            return None
        path = Path(str(value))
        if not path.is_absolute():
            path = root / path
        try:
            return path.resolve()
        except OSError:
            return path

    @staticmethod
    def _resolve_artifact_path(root: Path, value: Any) -> Path | None:
        """Resolve a bundle artifact without permitting path traversal.

        Artifact entries are intentionally relative to the immutable bundle
        root.  Absolute paths and ``..`` escapes are invalid even when the
        resulting file happens to exist, because a source must be auditable
        from its own manifest and cannot alias another run's output.
        """
        if not value:
            return None
        path = Path(str(value))
        if path.is_absolute():
            return None
        try:
            resolved_root = root.resolve()
            resolved = (resolved_root / path).resolve()
            resolved.relative_to(resolved_root)
            return resolved
        except (OSError, ValueError):
            return None

    @staticmethod
    def _resolve_linked_video_path(
        root: Path, value: Any, workspace_root: Path | None
    ) -> Path | None:
        """Resolve the bundle video, which may be a link to the workspace original.

        Other artifacts keep the strict in-bundle rule. The video entry is the
        only artifact the builder links to the recording, so a link is accepted
        only when the link sits inside the bundle and its target is a file
        inside the workspace (the same boundary the builder enforces).
        """
        if not value or workspace_root is None:
            return AnalysisSourceService._resolve_artifact_path(root, value)
        path = Path(str(value))
        if path.is_absolute() or ".." in path.parts:
            return None
        link = root / path
        if not link.is_symlink():
            return AnalysisSourceService._resolve_artifact_path(root, value)
        try:
            link.parent.resolve().relative_to(root.resolve())
            target = link.resolve(strict=True)
            target.relative_to(workspace_root.resolve())
        except (OSError, ValueError, RuntimeError):
            return None
        return target if target.is_file() else None

    @staticmethod
    def _bundle_video_sha256(root: Path, path: Path | None, cache_dir: Path | None) -> str:
        """Fingerprint a bundle video through the persistent cache.

        Symlink, hard-link and regular-file bundles all use the cache, so a
        repeated read does not re-hash a multi-GB video. ``root`` is kept for
        call-site compatibility.
        """
        if path is None or not path.is_file():
            return ""
        return video_sha256_fingerprint(path, cache_dir)

    @staticmethod
    def _missing_immutable_artifacts(
        root: Path, payload: dict[str, Any], *, workspace_root: Path | None = None
    ) -> list[str]:
        """Return missing v2 bundle artifacts without consulting other roots."""
        artifacts = payload.get("artifacts")
        if not isinstance(artifacts, dict):
            return ["manifest.artifacts"]
        required = (
            "video",
            "scene_gaze_samples",
            "gaze_parquet",
            "gaze_labeled_parquet",
            "gaze_csv",
            "events_parquet",
            "sample_membership_parquet",
            "fixations_csv",
            "fixation_transfer_csv",
            "saccades_csv",
            "blinks_csv",
            "events_csv",
            "event_time_projection_csv",
            "action_pts_frame_map_csv",
            "event_input_dir",
            "alignment_snapshot_json",
            "source_video_snapshot_json",
            "transfer_manifest_json",
        )
        event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
        if str(event.get("source_kind") or "").strip() == "vendor_native_fallback":
            required = (*required, "vendor_events_parquet", "vendor_event_crosswalk_csv", "vendor_event_lineage_json")
        def _resolve(key: str) -> Path | None:
            if key == "video":
                return AnalysisSourceService._resolve_linked_video_path(
                    root, artifacts.get(key), workspace_root
                )
            return AnalysisSourceService._resolve_artifact_path(root, artifacts.get(key))

        missing: list[str] = []
        for key in required:
            path = _resolve(key)
            if path is None or not path.exists():
                missing.append(key)
        checksums = _posix_checksum_map(
            payload.get("provenance", {}).get("artifact_files_sha256")
            if isinstance(payload.get("provenance"), dict)
            else None
        )
        if not isinstance(checksums, dict) or not checksums:
            missing.append("manifest.provenance.artifact_files_sha256")
        else:
            # Every file artifact required for a complete source must have a
            # checksum entry.  Directory artifacts (event_input_dir) are
            # authenticated by the individual entries below that directory.
            for key in required:
                path = _resolve(key)
                if path is None or not path.is_file():
                    continue
                # A linked video is keyed by its bundle path, not the target's.
                relative = (
                    str(artifacts.get(key)).replace("\\", "/")
                    if key == "video"
                    else path.relative_to(root).as_posix()
                )
                if not str(checksums.get(relative) or "").strip():
                    missing.append(f"checksum:{relative}")
        return missing

    @staticmethod
    def _missing_artifacts(root: Path, payload: dict[str, Any]) -> list[str]:
        missing: list[str] = []
        artifacts = payload.get("artifacts")
        if not isinstance(artifacts, dict):
            return ["manifest.artifacts"]
        for key in ("fixation_transfer_csv", "event_time_projection_csv"):
            path = AnalysisSourceService._resolve_artifact_path(root, artifacts.get(key))
            if path is None or not path.is_file():
                missing.append(key)
        provenance = payload.get("provenance")
        checksums = _posix_checksum_map(
            provenance.get("artifact_files_sha256") if isinstance(provenance, dict) else None
        )
        if not isinstance(checksums, dict):
            missing.append("manifest.provenance.artifact_files_sha256")
        else:
            for key in ("fixation_transfer.csv", "event_time_projection.csv"):
                if not str(checksums.get(key) or "").strip():
                    missing.append(f"checksum:{key}")
        return missing

    def _find_source(self, project_id: str, recording_id: str, source_id: str) -> AnalysisSourceDTO | None:
        direct_manifest = self._direct_immutable_manifest_path(
            project_id, recording_id, source_id
        )
        if direct_manifest is not None:
            cache_key = (str(project_id), str(recording_id), str(source_id))
            marker = self._immutable_manifest_marker(direct_manifest)
            if marker is not None:
                # Hold the lock while building the first entry: source
                # resolution is expensive, and two simultaneous Review
                # workers must not both perform the full checksum pass.
                with self._immutable_source_cache_lock:
                    cached = self._immutable_source_cache.get(cache_key)
                    if cached is not None and cached[0] == marker:
                        return cached[1]
                    source = self._source_from_manifest(
                        project_id, recording_id, direct_manifest
                    )
                    self._immutable_source_cache[cache_key] = (marker, source)
                    return source

        sources = self.list_sources(ListAnalysisSourcesRequest(project_id=project_id, recording_id=recording_id)).sources
        match = next((item for item in sources if item.source_id == source_id), None)
        if match is not None:
            return match
        # Diagnostic migration: if source_id is of form sync:sync_<transfer_id> or sync_<transfer_id>,
        # try to resolve by matching transfer_run_id among ready sources.
        clean_id = str(source_id or "").strip()
        transfer_cand = ""
        if clean_id.startswith("sync:sync_"):
            transfer_cand = clean_id[len("sync:"):]
        elif clean_id.startswith("sync_"):
            transfer_cand = clean_id
        if transfer_cand:
            transfer_matches = [
                item for item in sources
                if item.transfer_run_id == transfer_cand and item.available
            ]
            if len(transfer_matches) == 1:
                return transfer_matches[0]
        return None

    def _direct_immutable_manifest_path(
        self, project_id: str, recording_id: str, source_id: str
    ) -> Path | None:
        """Resolve a v2 source revision without scanning sibling runs."""
        normalized = str(source_id or "").strip()
        prefix = "sync:"
        if not normalized.startswith(prefix):
            return None
        revision = normalized[len(prefix) :].strip()
        if not revision or revision.startswith("diagnostic:"):
            return None
        recording = self._recording_dir(project_id, recording_id)
        if recording is None:
            return None
        candidate = recording / "derived" / "analysis_sources" / revision / "manifest.json"
        try:
            candidate = candidate.resolve()
        except OSError:
            return None
        if not candidate.is_file():
            return None
        return candidate

    @staticmethod
    def _immutable_manifest_marker(path: Path) -> tuple[object, ...] | None:
        """Return a cheap publication marker for the immutable source root."""
        try:
            manifest_stat = path.stat()
            ready_path = path.parent / "READY"
            ready_stat = ready_path.stat() if ready_path.is_file() else None
            return (
                str(path),
                int(manifest_stat.st_mtime_ns),
                int(manifest_stat.st_size),
                int(ready_stat.st_mtime_ns) if ready_stat is not None else None,
                int(ready_stat.st_size) if ready_stat is not None else None,
            )
        except OSError:
            return None

    def _artifact_path_for_source(
        self, project_id: str, recording_id: str, source_id: str, key: str
    ) -> Path | None:
        source = self._find_source(project_id, recording_id, source_id)
        if source is not None:
            value = source.artifact_paths.get(key)
            if value and Path(value).is_file():
                return Path(value)
            # A published source is self-contained.  Searching a recording or
            # another Sync run after an artifact lookup misses would break
            # lineage and can silently attach the wrong coordinates/events.
            # Only the explicitly legacy fixation-only view retains its old
            # loose-file compatibility lookup.
            if source.source_id != "sync:action_external":
                return None
        elif source_id != "sync:action_external":
            return None
        # Fallback to search candidate sync roots / recording directory
        file_names = {
            "fixation_transfer_csv": (
                "fixation_transfer.csv",
                "gaze_transfer.csv",
                "gaze_transfer_results.csv",
            ),
            "gaze_transfer_csv": (
                "gaze.csv",
                "gaze_transfer_results.csv",
                "gaze_transfer.csv",
            ),
            "event_time_projection_csv": (
                "event_time_projection.csv",
                "projected_events.csv",
                "fixation_summary.csv",
                "events_output.csv",
            ),
        }.get(key, ())
        for sync_root in self._candidate_sync_roots(project_id, recording_id):
            if sync_root.is_dir():
                for name in file_names:
                    cand = sync_root / name
                    if cand.is_file():
                        return cand.resolve()
                for name in file_names:
                    for match in sync_root.glob(f"**/{name}"):
                        if match.is_file():
                            return match.resolve()
        return None

    @staticmethod
    def _normalize_fixation_rows(
        rows: tuple[dict[str, Any], ...], path: Path | None
    ) -> tuple[dict[str, Any], ...]:
        if not rows:
            return ()

        t0 = None
        if path is not None and path.parent.is_dir():
            for parent_dir in (path.parent, path.parent.parent):
                vt = parent_dir / "video_timestamp.csv"
                if vt.is_file():
                    try:
                        with vt.open("r", encoding="utf-8") as f:
                            for line in f:
                                parts = [p.strip() for p in line.split(",")]
                                if len(parts) >= 2 and parts[1] == "0":
                                    t0 = float(parts[0])
                                    break
                    except Exception:
                        pass
                if t0 is not None:
                    break

        if t0 is None:
            for r in rows:
                ts = r.get("timestamp") or r.get("start_timestamp")
                if ts:
                    try:
                        val = float(ts)
                        if val > 1_000_000_000:
                            t0 = min(t0, val) if t0 is not None else val
                    except (ValueError, TypeError):
                        pass

        normalized: list[dict[str, Any]] = []
        for index, r in enumerate(rows):
            if index and index % _ROWS_PER_PAUSE == 0:
                sleep(_PAUSE_S)  # let the GUI thread run; see _ROW_CHUNK
            item = dict(r)
            # ``scene_gaze_*`` is deliberately not an action-camera alias:
            # copying it would fabricate a projected coordinate for an
            # unprojected row.  Preserve finite zero coordinates as well.
            x = _first_coordinate(
                r,
                "action_gaze_x",
                "position_x",
                "gaze_x",
                "action_gaze_x_median",
                "action_gaze_x_px",
            )
            y = _first_coordinate(
                r,
                "action_gaze_y",
                "position_y",
                "gaze_y",
                "action_gaze_y_median",
                "action_gaze_y_px",
            )
            if x is not None:
                item["action_gaze_x"] = str(x)
                item["position_x"] = str(x)
            if y is not None:
                item["action_gaze_y"] = str(y)
                item["position_y"] = str(y)

            has_coords = x is not None and y is not None
            is_valid = (
                ("valid" not in r or _as_bool(r.get("valid")))
                and ("gaze_valid" not in r or _as_bool(r.get("gaze_valid")))
                and has_coords
            )
            if "mapping_status" not in item:
                item["mapping_status"] = "MAPPED" if is_valid else "UNMAPPED"
            if "mapping_confidence" not in item:
                confidence = _first_coordinate(
                    r, "mapping_confidence", "match_confidence", "track_confidence"
                )
                item["mapping_confidence"] = str(confidence) if confidence is not None else ""
            if "confidence_level" not in item:
                confidence = _as_float(item.get("mapping_confidence")) or 0.0
                item["confidence_level"] = (
                    "HIGH"
                    if confidence >= 0.8
                    else "MEDIUM"
                    if confidence >= 0.5
                    else "LOW"
                    if has_coords
                    else "UNAVAILABLE"
                )
            if "manual_review_required" not in item:
                item["manual_review_required"] = _as_bool(r.get("manual_review_required"))
            if "evidence_backed" not in item:
                item["evidence_backed"] = bool(
                    has_coords
                    and not item["manual_review_required"]
                    and str(item.get("confidence_level") or "").upper() != "VERY_LOW"
                )
            if "mapping_reason" not in item:
                item["mapping_reason"] = str(
                    r.get("mapping_reason") or r.get("reason") or ""
                )

            if "action_onset_us" not in item:
                onset_us = r.get("onset_us")
                if onset_us is None and r.get("action_frame") is not None:
                    try:
                        frame_idx = float(r["action_frame"])
                        onset_us = int(round((frame_idx / 29.97) * 1_000_000))
                    except (ValueError, TypeError):
                        pass
                if onset_us is None and r.get("timestamp"):
                    try:
                        ts_val = float(r["timestamp"])
                        base = t0 if (t0 and ts_val >= t0) else 0.0
                        onset_us = int(round((ts_val - base) * 1000))
                    except (ValueError, TypeError):
                        pass
                if onset_us is not None:
                    item["action_onset_us"] = str(onset_us)

            if "action_offset_us" not in item and r.get("offset_us") is not None:
                item["action_offset_us"] = str(r["offset_us"])

            if "track_confidence_median" not in item:
                conf = _first_coordinate(r, "track_confidence", "match_confidence")
                item["track_confidence_median"] = str(conf) if conf is not None else ""

            if "transfer_fixation_id" not in item:
                fid = r.get("fixation_id") or r.get("sample_id") or r.get("event_id")
                if fid not in (None, ""):
                    item["transfer_fixation_id"] = str(fid)

            normalized.append(item)
        return tuple(normalized)

    @staticmethod
    def _normalize_gaze_rows(
        rows: tuple[dict[str, Any], ...], path: Path | None
    ) -> tuple[dict[str, Any], ...]:
        if not rows:
            return ()
        normalized: list[dict[str, Any]] = []
        for index, r in enumerate(rows):
            if index and index % _ROWS_PER_PAUSE == 0:
                sleep(_PAUSE_S)  # let the GUI thread run; see _ROW_CHUNK
            item = dict(r)
            # The v2 materialized source preserves the canonical parquet
            # names (``gaze_x_px``/``gaze_y_px``) and adds explicit action
            # aliases.  Accept both here so the application adapter exposes
            # the same mapped samples that the immutable bundle validated.
            gx = _first_coordinate(
                r,
                "gaze_x",
                "action_gaze_x",
                "gaze_x_px",
                "action_gaze_x_px",
                "position_x",
            )
            gy = _first_coordinate(
                r,
                "gaze_y",
                "action_gaze_y",
                "gaze_y_px",
                "action_gaze_y_px",
                "position_y",
            )
            if gx is not None and str(gx).strip():
                item["action_gaze_x"] = str(gx)
                item["gaze_x"] = str(gx)
                item["position_x"] = str(gx)
            if gy is not None and str(gy).strip():
                item["action_gaze_y"] = str(gy)
                item["gaze_y"] = str(gy)
                item["position_y"] = str(gy)

            valid_flag = _as_bool(r.get("valid")) if "valid" in r else True
            gaze_flag = _as_bool(r.get("gaze_valid")) if "gaze_valid" in r else None
            has_coords = _as_float(gx) is not None and _as_float(gy) is not None
            # Keep raw gaze validity, finite candidate availability, mapping
            # validity, and evidence provenance as separate facts.  Older
            # transfer artifacts without candidate_available can still expose
            # finite coordinates when their source gaze itself was valid.
            if "valid" in r:
                item["source_valid"] = valid_flag
            if "gaze_valid" in r:
                item["source_gaze_valid"] = bool(gaze_flag)
            gaze_valid = (
                bool(gaze_flag)
                if gaze_flag is not None
                else valid_flag if "valid" in r else has_coords
            )
            explicit_candidate = (
                _as_bool(r.get("candidate_available"))
                if "candidate_available" in r
                else has_coords and gaze_valid
            )
            candidate_available = bool(explicit_candidate and has_coords)
            item["candidate_available"] = candidate_available
            item["gaze_valid"] = gaze_valid
            has_mapping_fields = any(
                key in r
                for key in (
                    "candidate_available",
                    "mapping_status",
                    "mapping_method",
                    "mapping_evidence_backed",
                )
            )
            item["mapping_valid"] = (
                valid_flag if "valid" in r and has_mapping_fields else None
            )
            if "valid" in r or "gaze_valid" in r:
                item["valid"] = valid_flag and (
                    bool(gaze_flag) if gaze_flag is not None else True
                )
            else:
                item["valid"] = has_coords
            if "mapping_status" not in item:
                item["mapping_status"] = "MAPPED" if candidate_available else "UNMAPPED"
            else:
                item["mapping_status"] = str(item["mapping_status"] or "UNMAPPED").upper()
            if "mapping_confidence" not in item:
                confidence = _first_coordinate(
                    r, "mapping_confidence", "match_confidence", "track_confidence"
                )
                item["mapping_confidence"] = str(confidence) if confidence is not None else ""
            manual_review_value = r.get(
                "manual_review_required", r.get("mapping_manual_review_required")
            )
            item["manual_review_required"] = _as_bool(manual_review_value)
            evidence_value = r.get(
                "evidence_backed", r.get("mapping_evidence_backed")
            )
            if evidence_value not in (None, ""):
                item["evidence_backed"] = _as_bool(evidence_value)
            else:
                item["evidence_backed"] = bool(
                    candidate_available
                    and not item["manual_review_required"]
                    and str(item.get("confidence_level") or "").upper() != "VERY_LOW"
                )

            sec = r.get("action_time_sec") or r.get("time_sec")
            us = r.get("timestamp_us") or r.get("action_onset_us")
            if sec is not None and str(sec).strip():
                item["action_time_sec"] = str(sec)
                if us is None or not str(us).strip():
                    item["timestamp_us"] = str(round(float(sec) * 1_000_000))
            elif us is not None and str(us).strip():
                item["timestamp_us"] = str(us)
                if sec is None or not str(sec).strip():
                    item["action_time_sec"] = str(float(us) / 1_000_000.0)

            normalized.append(item)
        return tuple(normalized)

    @staticmethod
    def _normalize_event_rows(
        rows: tuple[dict[str, Any], ...], path: Path | None
    ) -> tuple[dict[str, Any], ...]:
        if not rows:
            return ()
        t0 = None
        if path is not None and path.parent.is_dir():
            for parent_dir in (path.parent, path.parent.parent):
                vt = parent_dir / "video_timestamp.csv"
                if vt.is_file():
                    try:
                        with vt.open("r", encoding="utf-8") as f:
                            for line in f:
                                parts = [p.strip() for p in line.split(",")]
                                if len(parts) >= 2 and parts[1] == "0":
                                    t0 = float(parts[0])
                                    break
                    except Exception:
                        pass
                if t0 is not None:
                    break

        if t0 is None:
            for r in rows:
                ts = r.get("start_timestamp") or r.get("timestamp")
                if ts:
                    try:
                        val = float(ts)
                        if val > 1_000_000_000:
                            t0 = min(t0, val) if t0 is not None else val
                    except (ValueError, TypeError):
                        pass

        normalized: list[dict[str, Any]] = []
        for index, r in enumerate(rows):
            if index and index % _ROWS_PER_PAUSE == 0:
                sleep(_PAUSE_S)  # let the GUI thread run; see _ROW_CHUNK
            item = dict(r)
            # Event identity is owned by the canonical event source.  Keep a
            # missing identity visible for diagnostics instead of inventing a
            # fixation/index based ID that cannot be joined downstream.
            eid = r.get("event_id") or r.get("event_uid") or r.get("event_key") or r.get("id")
            if eid not in (None, ""):
                item["event_id"] = str(eid)
            item["event_type"] = str(r.get("event_type") or "fixation")

            start_us = None
            end_us = None
            if r.get("action_onset_us") and r.get("action_offset_us"):
                try:
                    start_us = int(float(r["action_onset_us"]))
                    end_us = int(float(r["action_offset_us"]))
                except (ValueError, TypeError):
                    pass
            if start_us is None and r.get("start_timestamp") and r.get("end_timestamp"):
                try:
                    s_ts = float(r["start_timestamp"])
                    e_ts = float(r["end_timestamp"])
                    base = t0 if (t0 and s_ts >= t0) else 0.0
                    start_us = int(round((s_ts - base) * 1000))
                    end_us = int(round((e_ts - base) * 1000))
                except (ValueError, TypeError):
                    pass
            if start_us is None and r.get("onset_us") and r.get("offset_us"):
                try:
                    start_us = int(float(r["onset_us"]))
                    end_us = int(float(r["offset_us"]))
                except (ValueError, TypeError):
                    pass
            if start_us is None and r.get("onset_ms") and r.get("offset_ms"):
                try:
                    start_us = int(round(float(r["onset_ms"]) * 1000))
                    end_us = int(round(float(r["offset_ms"]) * 1000))
                except (ValueError, TypeError):
                    pass

            if start_us is not None and end_us is not None:
                item["action_onset_us"] = str(start_us)
                item["action_offset_us"] = str(end_us)
                if not str(item.get("projection_status") or "").strip():
                    item["projection_status"] = "MAPPED"
                if not str(item.get("action_frame_start") or "").strip():
                    item["action_frame_start"] = str(int(round((start_us / 1_000_000) * 29.97)))
                if not str(item.get("action_frame_end") or "").strip():
                    item["action_frame_end"] = str(int(round((end_us / 1_000_000) * 29.97)))
            elif not str(item.get("projection_status") or "").strip():
                item["projection_status"] = "UNMAPPED"
            # Every canonical event row remains addressable, including an
            # unprojected row with no action time/frame.
            normalized.append(item)
        return tuple(normalized)

    @staticmethod
    def _read_csv_window(
        path: Path | None,
        start_frame_index: int | None,
        frame_count: int | None,
        frame_column: str | tuple[str, ...] | None,
    ) -> Iterable[dict[str, Any]]:
        if path is None or not path.is_file():
            return ()
        upper = None if start_frame_index is None or frame_count is None else start_frame_index + max(0, frame_count)
        rows: list[dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8", newline="") as stream:
                for row in csv.DictReader(stream):
                    if frame_column and start_frame_index is not None:
                        frame_column_names = (
                            (frame_column,)
                            if isinstance(frame_column, str)
                            else frame_column
                        )
                        frame_value = next(
                            (
                                row.get(name)
                                for name in frame_column_names
                                if row.get(name) not in (None, "")
                            ),
                            None,
                        )
                        frame = _as_int(frame_value)
                        # A missing projected frame is source data, not a
                        # reason to discard the canonical row.  Keep it in a
                        # requested window so callers can distinguish an
                        # absent transfer from a filtered-out transfer.
                        if frame is not None and (
                            frame < start_frame_index
                            or (upper is not None and frame >= upper)
                        ):
                            continue
                    rows.append(row)
        except OSError:
            logger.warning(
                "Transfer CSV exists but could not be read; its rows are "
                "treated as absent (path=%s)",
                path,
                exc_info=True,
            )
            return ()
        return rows

    def _read_selections(self, project_id: str) -> dict[str, str]:
        path = self._store.project_path(project_id) / "derived" / _SELECTION_FILE
        if not path.is_file():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            logger.warning(
                "Persisted analysis-source selections unreadable; selection "
                "defaults are used (path=%s)",
                path,
                exc_info=True,
            )
            return {}
        selections = payload.get("selections", payload) if isinstance(payload, dict) else {}
        return {
            str(recording_id): str(source_id)
            for recording_id, source_id in selections.items()
            if str(recording_id).strip() and str(source_id).strip()
        }

    def _write_selections(self, project_id: str, selections: dict[str, str]) -> None:
        path = self._store.project_path(project_id) / "derived" / _SELECTION_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": _SCHEMA_VERSION, "updated_at_utc": _utc_now(), "selections": selections}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
