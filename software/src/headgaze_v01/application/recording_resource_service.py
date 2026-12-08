"""Per-recording resource snapshot service (``recording-resources/v1``).

A light, read-mostly inventory of the resources one recording owns: its
original scene video, the canonical gaze table, native vendor events derived
from that table, and locally recomputed event runs.  Consumers (currently the
AOI Mapping page) gate on a :class:`RecordingResourceSnapshot` plus plain file
existence via :meth:`RecordingResourceService.get_mapping_readiness` — no full
event parse, no CUDA initialization, no video hashing.

The snapshot is strictly additive: :meth:`build_legacy_snapshot` derives it
from existing artifacts without writing anywhere except
``<recording_dir>/recording_resources.json`` (atomic, revision-checked).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from headgaze_v01.application.event_input_resolution import (
    FRAME_MAPPING_COLUMNS,
    read_event_run_status,
    read_native_vendor_event_labels,
)
from headgaze_v01.application.stream_bindings import (
    load_stream_bindings,
    resolve_streams,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_EVENT_POLICY",
    "NATIVE_EVENTS_RESOURCE_ID",
    "SCENE_VIDEO_RESOURCE_ID",
    "SNAPSHOT_FILE_NAME",
    "SNAPSHOT_SCHEMA_VERSION",
    "MappingReadinessResult",
    "RecordingBundle",
    "RecordingResource",
    "RecordingResourceService",
    "RecordingResourceSnapshot",
    "SnapshotWriteConflict",
]

#: Schema marker for the on-disk snapshot document.
SNAPSHOT_SCHEMA_VERSION = "recording-resources/v1"
#: Snapshot file name inside the recording directory.
SNAPSHOT_FILE_NAME = "recording_resources.json"

SCENE_VIDEO_RESOURCE_ID = "scene_video"
CANONICAL_GAZE_RESOURCE_ID = "canonical_gaze"
NATIVE_EVENTS_RESOURCE_ID = "native_events"
ORIGINAL_SCENE_BUNDLE_ID = "original_scene"

#: Default event selection policy: prefer the newest completed recomputed
#: event run that carries fixation capability; otherwise fall back to the
#: recording's native vendor events when they contain fixation rows.
DEFAULT_EVENT_POLICY = "latest_successful_then_native"

EVENT_RUN_STATUSES_ACCEPTED = frozenset({"completed", "succeeded", "success"})
EVENTS_BASE_DIR = "events"
LEGACY_EVENTS_BASE_DIR = "event_runs"

#: Display labels for the default event identity surfaced to the page layer.
EVENT_LABEL_NATIVE = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Vendor events"))
EVENT_LABEL_RECOMPUTED = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Local event run"))


class SnapshotWriteConflict(ValueError):
    """The on-disk snapshot revision differs from the caller's expectation."""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _recording_relative(path: Path, recording_dir: Path) -> str:
    """Return ``path`` relative to the recording dir, else the absolute path.

    Absolute paths (e.g. a scene video stored outside the recording
    directory) are kept verbatim; path resolution in
    :meth:`RecordingResourceService._resolve_declared_path` handles both.
    """

    try:
        return Path(path).resolve().relative_to(Path(recording_dir).resolve()).as_posix()
    except ValueError:
        return str(path)


@dataclass
class RecordingResource:
    """One declared resource of a recording.

    ``paths`` are recording-relative (or absolute when the artifact lives
    outside the recording directory).  ``counts``/``detail`` carry bounded
    diagnostic facts recorded during the snapshot build; they are never
    required for readiness decisions.
    """

    resource_id: str
    kind: str  # scene_video | external_video | canonical_gaze | gaze_events | gaze_transfer
    origin: str  # vendor_native | recomputed | synced_projection
    status: str = "ready"  # ready | missing
    analysis_source_id: str = "original_scene"
    format: str = ""
    paths: dict[str, str] = field(default_factory=dict)
    capabilities: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "kind": self.kind,
            "origin": self.origin,
            "status": self.status,
            "analysis_source_id": self.analysis_source_id,
            "format": self.format,
            "paths": dict(self.paths),
            "capabilities": list(self.capabilities),
            "counts": dict(self.counts),
            "detail": dict(self.detail),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RecordingResource:
        known = {item.name for item in fields(cls)}
        kwargs = {key: value for key, value in payload.items() if key in known}
        return cls(
            resource_id=str(kwargs.get("resource_id", "")),
            kind=str(kwargs.get("kind", "")),
            origin=str(kwargs.get("origin", "")),
            status=str(kwargs.get("status", "ready")),
            analysis_source_id=str(kwargs.get("analysis_source_id", "original_scene")),
            format=str(kwargs.get("format", "")),
            paths={str(k): str(v) for k, v in dict(kwargs.get("paths") or {}).items()},
            capabilities=[str(v) for v in list(kwargs.get("capabilities") or [])],
            counts={str(k): int(v) for k, v in dict(kwargs.get("counts") or {}).items()},
            detail=dict(kwargs.get("detail") or {}),
        )


@dataclass
class RecordingBundle:
    """One named composition of recording resources for an analysis source."""

    bundle_id: str
    analysis_source_id: str
    video_resource_id: str
    event_resource_id: str | None = None
    gaze_resource_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_id": self.bundle_id,
            "analysis_source_id": self.analysis_source_id,
            "video_resource_id": self.video_resource_id,
            "event_resource_id": self.event_resource_id,
            "gaze_resource_id": self.gaze_resource_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RecordingBundle:
        event_id = payload.get("event_resource_id")
        gaze_id = payload.get("gaze_resource_id")
        return cls(
            bundle_id=str(payload.get("bundle_id", "")),
            analysis_source_id=str(payload.get("analysis_source_id", "original_scene")),
            video_resource_id=str(payload.get("video_resource_id", "")),
            event_resource_id=str(event_id) if event_id else None,
            gaze_resource_id=str(gaze_id) if gaze_id else None,
        )


@dataclass
class RecordingResourceSnapshot:
    """Serializable per-recording resource inventory (``recording-resources/v1``)."""

    project_id: str
    recording_id: str
    revision: int = 1
    resources: list[RecordingResource] = field(default_factory=list)
    bundles: list[RecordingBundle] = field(default_factory=list)
    defaults: dict[str, Any] = field(default_factory=dict)
    created_at_utc: str = ""
    updated_at_utc: str = ""
    schema_version: str = SNAPSHOT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        self.schema_version = str(self.schema_version or SNAPSHOT_SCHEMA_VERSION)
        if not self.created_at_utc:
            self.created_at_utc = _utc_now_iso()
        if not self.updated_at_utc:
            self.updated_at_utc = self.created_at_utc

    def resource_by_id(self, resource_id: str) -> RecordingResource | None:
        return next(
            (item for item in self.resources if item.resource_id == resource_id),
            None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "recording_id": self.recording_id,
            "revision": int(self.revision),
            "resources": [item.to_dict() for item in self.resources],
            "bundles": [item.to_dict() for item in self.bundles],
            "defaults": dict(self.defaults),
            "created_at_utc": self.created_at_utc,
            "updated_at_utc": self.updated_at_utc,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RecordingResourceSnapshot:
        return cls(
            project_id=str(payload.get("project_id", "")),
            recording_id=str(payload.get("recording_id", "")),
            revision=int(payload.get("revision") or 1),
            resources=[
                RecordingResource.from_dict(item)
                for item in list(payload.get("resources") or [])
                if isinstance(item, dict)
            ],
            bundles=[
                RecordingBundle.from_dict(item)
                for item in list(payload.get("bundles") or [])
                if isinstance(item, dict)
            ],
            defaults=dict(payload.get("defaults") or {}),
            created_at_utc=str(payload.get("created_at_utc") or ""),
            updated_at_utc=str(payload.get("updated_at_utc") or ""),
            schema_version=str(payload.get("schema_version") or SNAPSHOT_SCHEMA_VERSION),
        )


@dataclass(frozen=True)
class MappingReadinessResult:
    """Light mapping-readiness verdict for one recording.

    ``missing`` entries are ``{"role", "resource_id", "detail"}`` dictionaries;
    ``default_bundle`` carries the bundle payload plus the resolved absolute
    video path and the default event identity for display.
    """

    ready: bool
    missing: tuple[dict[str, str], ...] = ()
    default_bundle: dict[str, Any] | None = None
    revision: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "missing": [dict(item) for item in self.missing],
            "default_bundle": dict(self.default_bundle) if self.default_bundle else None,
            "revision": int(self.revision),
        }


class RecordingResourceService:
    """Build, persist and evaluate per-recording resource snapshots."""

    def __init__(
        self,
        store: FilesystemStore,
        event_service=None,
        analysis_source_service=None,
    ) -> None:
        self.store = store
        self._event_service = event_service
        self._analysis_source_service = analysis_source_service
        self._write_locks: dict[str, threading.Lock] = {}
        self._write_locks_guard = threading.Lock()

    # ------------------------------------------------------------------
    # Snapshot persistence
    # ------------------------------------------------------------------

    def _recording_dir(self, project_id: str, recording_id: str) -> Path:
        return Path(self.store.recording_path(project_id, recording_id))

    def _snapshot_path(self, project_id: str, recording_id: str) -> Path:
        return self._recording_dir(project_id, recording_id) / SNAPSHOT_FILE_NAME

    def _write_lock(self, project_id: str, recording_id: str) -> threading.Lock:
        key = f"{project_id}/{recording_id}"
        with self._write_locks_guard:
            return self._write_locks.setdefault(key, threading.Lock())

    def read_snapshot(
        self, project_id: str, recording_id: str
    ) -> RecordingResourceSnapshot | None:
        """Read the persisted snapshot; ``None`` when absent/corrupt/unknown.

        A corrupt file is logged and reported as absent — never raised to the
        page layer.  A snapshot written by an unknown (newer) schema version
        also reads as ``None`` for build purposes; :meth:`get_or_build_snapshot`
        keeps such a file untouched on disk.
        """

        snapshot, _ = self._read_snapshot_and_version(project_id, recording_id)
        return snapshot

    def _read_snapshot_and_version(
        self, project_id: str, recording_id: str
    ) -> tuple[RecordingResourceSnapshot | None, str]:
        path = self._snapshot_path(project_id, recording_id)
        if not path.is_file():
            return None, ""
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
            version = str(payload.get("schema_version") or "")
            if version != SNAPSHOT_SCHEMA_VERSION:
                logger.info(
                    "recording_resources.json for %s/%s has schema_version %r; "
                    "treating it as absent without overwriting",
                    project_id,
                    recording_id,
                    version,
                )
                return None, version
            return RecordingResourceSnapshot.from_dict(payload), version
        except Exception:
            logger.warning(
                "Ignoring corrupt recording_resources.json for %s/%s",
                project_id,
                recording_id,
                exc_info=True,
            )
            return None, ""

    def write_snapshot_atomic(
        self,
        snapshot: RecordingResourceSnapshot,
        expected_revision: int | None = None,
    ) -> RecordingResourceSnapshot:
        """Persist the snapshot atomically with a per-recording revision check.

        ``expected_revision`` is the on-disk revision the caller observed
        (``None`` performs an unconditional write).  On revision mismatch a
        :class:`SnapshotWriteConflict` (a ``ValueError``) is raised so the
        caller may re-read and retry once.
        """

        recording_dir = self._recording_dir(snapshot.project_id, snapshot.recording_id)
        path = recording_dir / SNAPSHOT_FILE_NAME
        with self._write_lock(snapshot.project_id, snapshot.recording_id):
            current_revision = self._read_snapshot_and_version(
                snapshot.project_id, snapshot.recording_id
            )[1]
            on_disk_revision = 0
            if current_revision == SNAPSHOT_SCHEMA_VERSION:
                try:
                    with path.open("r", encoding="utf-8") as handle:
                        on_disk_revision = int(json.load(handle).get("revision") or 0)
                except (OSError, ValueError, TypeError):
                    on_disk_revision = 0
            elif current_revision:
                # Unknown newer schema: never overwrite the file.
                raise SnapshotWriteConflict(
                    "recording_resources.json was written by a newer schema version "
                    f"({current_revision!r}); refusing to overwrite"
                )
            if expected_revision is not None and on_disk_revision != int(expected_revision):
                raise SnapshotWriteConflict(
                    f"recording_resources.json revision mismatch: expected "
                    f"{int(expected_revision)}, found {on_disk_revision}"
                )
            next_revision = max(on_disk_revision + 1, int(snapshot.revision) or 1)
            snapshot.revision = next_revision
            snapshot.updated_at_utc = _utc_now_iso()

            recording_dir.mkdir(parents=True, exist_ok=True)
            temp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            try:
                with temp_path.open("w", encoding="utf-8") as handle:
                    json.dump(
                        snapshot.to_dict(),
                        handle,
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    )
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_path, path)
            finally:
                if temp_path.exists():
                    temp_path.unlink()
            return snapshot

    def get_or_build_snapshot(
        self, project_id: str, recording_id: str
    ) -> RecordingResourceSnapshot:
        """Read the persisted snapshot, else build (and best-effort persist).

        Build failures are logged, never raised; the freshly built in-memory
        snapshot is returned even when it cannot be written.
        """

        snapshot, disk_version = self._read_snapshot_and_version(project_id, recording_id)
        if snapshot is not None:
            return self._with_current_streams(snapshot)
        built = self.build_legacy_snapshot(project_id, recording_id)
        if disk_version and disk_version != SNAPSHOT_SCHEMA_VERSION:
            # A newer writer owns this file; keep it untouched.
            return built
        try:
            self.write_snapshot_atomic(built, expected_revision=None)
        except Exception:
            logger.warning(
                "Could not persist recording_resources.json for %s/%s; "
                "returning the in-memory snapshot",
                project_id,
                recording_id,
                exc_info=True,
            )
        return built

    # ------------------------------------------------------------------
    # Legacy snapshot build (strictly read-only)
    # ------------------------------------------------------------------

    def build_legacy_snapshot(
        self, project_id: str, recording_id: str
    ) -> RecordingResourceSnapshot:
        """Derive a snapshot from existing artifacts without writing."""

        recording_dir = self._recording_dir(project_id, recording_id)
        now_iso = _utc_now_iso()
        resources: list[RecordingResource] = []

        scene_resource = self._build_scene_video_resource(
            project_id, recording_id, recording_dir
        )
        resources.append(scene_resource)

        gaze_resource = self._build_canonical_gaze_resource(recording_dir)
        resources.append(gaze_resource)

        recomputed = self._build_recomputed_event_resources(recording_dir)
        resources.extend(recomputed)

        native_resource = self._build_native_events_resource(recording_dir)
        if native_resource is not None:
            resources.append(native_resource)

        # Extra streams (GPS, IMU, external events, external video), from the
        # device or bound by the user.  They are listed for reference only;
        # bundles and mapping readiness do not use them.
        resources.extend(self._build_stream_resources(recording_dir))
        # TODO(stage-3): register gaze_transfer resources once the external
        # analysis-source integration is defined.

        default_event = self._select_default_event_resource(
            recomputed, native_resource
        )
        bundle = RecordingBundle(
            bundle_id=ORIGINAL_SCENE_BUNDLE_ID,
            analysis_source_id="original_scene",
            video_resource_id=scene_resource.resource_id,
            event_resource_id=default_event.resource_id if default_event else None,
            gaze_resource_id=gaze_resource.resource_id,
        )
        snapshot = RecordingResourceSnapshot(
            project_id=str(project_id),
            recording_id=str(recording_id),
            revision=1,
            resources=resources,
            bundles=[bundle],
            defaults={
                "event_policy": DEFAULT_EVENT_POLICY,
                "event_resource_id": default_event.resource_id if default_event else None,
                "bundle_id": bundle.bundle_id,
            },
            created_at_utc=now_iso,
            updated_at_utc=now_iso,
        )
        return snapshot

    @staticmethod
    def _build_stream_resources(recording_dir: Path) -> list[RecordingResource]:
        """One ``stream_<role>`` resource per extra stream that has a file.

        Device files are ``vendor_native``; files the user bound are
        ``user_binding``.  A bound file that is gone or changed is listed with
        status ``missing``.  Reading never fails the snapshot.
        """

        try:
            streams = resolve_streams(recording_dir)
            stale = load_stream_bindings(recording_dir).stale
        except Exception:
            logger.warning(
                "Could not read the extra streams of %s", recording_dir, exc_info=True
            )
            return []
        resources: list[RecordingResource] = []
        for role, source in streams.items():
            if source.status in ("missing", "detached"):
                continue
            paths: dict[str, str] = {}
            if source.path is not None:
                paths["file"] = _recording_relative(source.path, recording_dir)
            if source.standard_path is not None:
                paths["standard"] = _recording_relative(source.standard_path, recording_dir)
            detail: dict[str, Any] = {
                "binding_status": source.status,
                "file_name": source.file_name or "",
            }
            if source.reason:
                detail["reason"] = source.reason
            if role in stale:
                detail["stale"] = list(stale[role].kinds)
            resources.append(
                RecordingResource(
                    resource_id=f"stream_{role}",
                    kind=role,
                    origin="vendor_native" if source.status == "native" else "user_binding",
                    status="missing" if source.status == "broken" else "ready",
                    format=(Path(source.file_name).suffix.lstrip(".").lower() if source.file_name else ""),
                    paths=paths,
                    detail=detail,
                )
            )
        return resources

    def _with_current_streams(
        self, snapshot: RecordingResourceSnapshot
    ) -> RecordingResourceSnapshot:
        """Bring the ``stream_*`` resources of a saved snapshot up to date.

        Snapshots written before streams were listed, or before a device file
        changed, get the current list; the file is rewritten only when the
        list differs.
        """

        recording_dir = self._recording_dir(snapshot.project_id, snapshot.recording_id)
        current = [item.to_dict() for item in self._build_stream_resources(recording_dir)]
        saved = [
            item.to_dict()
            for item in snapshot.resources
            if item.resource_id.startswith("stream_")
        ]
        if current == saved:
            return snapshot
        self.refresh_stream_resources(snapshot.project_id, snapshot.recording_id)
        return self.read_snapshot(snapshot.project_id, snapshot.recording_id) or snapshot

    def refresh_stream_resources(self, project_id: str, recording_id: str) -> None:
        """Replace the ``stream_*`` resources of a saved snapshot after a bind change.

        Does nothing when no snapshot was saved yet (the next build lists the
        streams).  Failures are logged; the binding itself already succeeded.
        """

        try:
            for _attempt in range(2):
                snapshot = self.read_snapshot(project_id, recording_id)
                if snapshot is None:
                    return
                expected = int(snapshot.revision)
                recording_dir = self._recording_dir(project_id, recording_id)
                snapshot.resources = [
                    resource
                    for resource in snapshot.resources
                    if not resource.resource_id.startswith("stream_")
                ] + self._build_stream_resources(recording_dir)
                try:
                    self.write_snapshot_atomic(snapshot, expected_revision=expected)
                    return
                except SnapshotWriteConflict:
                    continue
        except Exception:
            logger.warning(
                "Could not update the extra streams in recording_resources.json for %s/%s",
                project_id,
                recording_id,
                exc_info=True,
            )

    def _original_scene_source(self, project_id: str, recording_id: str):
        """Return the original_scene analysis source DTO, or ``None``."""

        if self._analysis_source_service is None:
            return None
        try:
            from headgaze_v01.api.contracts import ListAnalysisSourcesRequest

            catalog = self._analysis_source_service.list_sources(
                ListAnalysisSourcesRequest(
                    project_id=str(project_id), recording_id=str(recording_id)
                )
            )
            return next(
                (
                    item
                    for item in catalog.sources
                    if str(getattr(item, "source_id", "")) == "original_scene"
                ),
                None,
            )
        except Exception:
            logger.debug(
                "Original scene source unavailable for %s/%s",
                project_id,
                recording_id,
                exc_info=True,
            )
            return None

    def _build_scene_video_resource(
        self, project_id: str, recording_id: str, recording_dir: Path
    ) -> RecordingResource:
        source = self._original_scene_source(project_id, recording_id)
        video_path = Path(str(source.video_path)) if source and source.video_path else None
        exists = bool(video_path and video_path.is_file())
        paths: dict[str, str] = {}
        if video_path is not None:
            paths["video"] = _recording_relative(video_path, recording_dir)
        detail: dict[str, Any] = {}
        if source is not None:
            if getattr(source, "video_sha256", ""):
                detail["video_sha256"] = str(source.video_sha256)
            for key in ("width_px", "height_px", "total_frames", "fps", "duration_us"):
                value = getattr(source, key, None)
                if value:
                    detail[key] = value
        return RecordingResource(
            resource_id=SCENE_VIDEO_RESOURCE_ID,
            kind="scene_video",
            origin="vendor_native",
            status="ready" if exists else "missing",
            analysis_source_id="original_scene",
            format=(video_path.suffix.lstrip(".").lower() if video_path else ""),
            paths=paths,
            capabilities=[],
            detail=detail,
        )

    def _build_canonical_gaze_resource(self, recording_dir: Path) -> RecordingResource:
        gaze_path = recording_dir / "gaze_samples.parquet"
        exists = gaze_path.is_file()
        capabilities: list[str] = []
        if exists:
            try:
                schema_names = set(pq.ParquetFile(gaze_path).schema_arrow.names)
                if any(name in schema_names for name in FRAME_MAPPING_COLUMNS):
                    capabilities.append("sample_frame_mapping")
            except Exception:
                logger.debug(
                    "Canonical gaze schema probe failed for %s",
                    recording_dir,
                    exc_info=True,
                )
        return RecordingResource(
            resource_id=CANONICAL_GAZE_RESOURCE_ID,
            kind="canonical_gaze",
            origin="vendor_native",
            status="ready" if exists else "missing",
            analysis_source_id="original_scene",
            format="parquet" if exists else "",
            paths={"gaze": "gaze_samples.parquet"} if exists else {},
            capabilities=capabilities,
        )

    def _build_native_events_resource(
        self, recording_dir: Path
    ) -> RecordingResource | None:
        """Detect native vendor events in the canonical gaze table.

        Bounded read: only the vendor label columns are loaded, nothing is
        cached in memory across calls.
        """

        gaze_path = recording_dir / "gaze_samples.parquet"
        try:
            labels = read_native_vendor_event_labels(gaze_path)
        except Exception:
            logger.debug(
                "Native vendor event detection failed for %s",
                recording_dir,
                exc_info=True,
            )
            return None
        if labels is None or not labels.groups:
            return None
        groups = labels.groups
        type_counts: dict[str, int] = {}
        for group in groups:
            type_counts[group.event_type] = type_counts.get(group.event_type, 0) + 1
        fixation_sample_count = sum(
            len(group.row_indices)
            for group in groups
            if group.event_type == "fixation"
        )
        capabilities = [
            event_type
            for event_type in ("fixation", "saccade", "blink")
            if type_counts.get(event_type)
        ]
        return RecordingResource(
            resource_id=NATIVE_EVENTS_RESOURCE_ID,
            kind="gaze_events",
            origin="vendor_native",
            status="ready",
            analysis_source_id="original_scene",
            format="canonical_gaze_labels",
            paths={"source_gaze": "gaze_samples.parquet"},
            capabilities=capabilities,
            counts={
                "event_count": len(groups),
                "fixation_event_count": type_counts.get("fixation", 0),
                "saccade_event_count": type_counts.get("saccade", 0),
                "blink_event_count": type_counts.get("blink", 0),
                "fixation_sample_count": fixation_sample_count,
            },
        )

    def _build_recomputed_event_resources(
        self, recording_dir: Path
    ) -> list[RecordingResource]:
        """Enumerate completed event runs below ``derived/events``.

        Status semantics follow :func:`read_event_run_status` (a missing
        status means ``completed`` for legacy manifests).  Ordering never
        uses file mtimes.
        """

        resources: list[RecordingResource] = []
        for base in (
            recording_dir / "derived" / EVENTS_BASE_DIR,
            recording_dir / "derived" / LEGACY_EVENTS_BASE_DIR,
        ):
            if not base.is_dir():
                continue
            for run_dir in sorted(base.iterdir()):
                if not run_dir.is_dir() or run_dir.name.startswith("."):
                    continue
                manifest_path = run_dir / "run.json"
                if not manifest_path.is_file():
                    continue
                try:
                    with manifest_path.open("r", encoding="utf-8") as handle:
                        manifest = json.load(handle)
                except Exception:
                    # Unreadable manifests are skipped, not fatal.
                    logger.debug(
                        "Skipping unreadable event run manifest %s",
                        manifest_path,
                        exc_info=True,
                    )
                    continue
                status = read_event_run_status(manifest).casefold()
                if status not in EVENT_RUN_STATUSES_ACCEPTED:
                    continue
                paths: dict[str, str] = {}
                capabilities: list[str] = []
                for role, file_name, capability in (
                    ("fixations", "fixations.csv", "fixation"),
                    ("gaze_labeled", "gaze_samples_labeled.parquet", None),
                    ("saccades", "saccades.csv", "saccade"),
                    ("blinks", "blinks.csv", "blink"),
                ):
                    artifact = run_dir / file_name
                    if artifact.is_file():
                        paths[role] = _recording_relative(artifact, recording_dir)
                        if capability:
                            capabilities.append(capability)
                detector_id = str(
                    manifest.get("detector_id") or manifest.get("algorithm_id") or ""
                )
                resources.append(
                    RecordingResource(
                        resource_id=run_dir.name,
                        kind="gaze_events",
                        origin="recomputed",
                        status="ready",
                        analysis_source_id="original_scene",
                        format="parquet_csv",
                        paths=paths,
                        capabilities=capabilities,
                        counts={
                            "event_count": int(manifest.get("total_events") or 0),
                        },
                        detail={
                            "detector_id": detector_id,
                            "created_at_utc": str(manifest.get("created_at_utc") or ""),
                            "run_status": status,
                        },
                    )
                )
        return resources

    @staticmethod
    def _event_sort_key(resource: RecordingResource) -> tuple[int, str, str]:
        """Deterministic newest-first ordering for recomputed event runs.

        Runs that declare ``created_at_utc`` sort above runs without one;
        within each group the ISO-8601 timestamp (or, failing that, the run
        directory name) orders descending.  File mtimes are never consulted.
        """

        created = str(resource.detail.get("created_at_utc") or "")
        return (1 if created else 0, created, resource.resource_id)

    def _select_default_event_resource(
        self,
        recomputed: Sequence[RecordingResource],
        native: RecordingResource | None,
    ) -> RecordingResource | None:
        fixation_capable = [
            resource for resource in recomputed if "fixation" in resource.capabilities
        ]
        if fixation_capable:
            return max(fixation_capable, key=self._event_sort_key)
        if native is not None and "fixation" in native.capabilities:
            return native
        return None

    # ------------------------------------------------------------------
    # Declared-file checks and mapping readiness
    # ------------------------------------------------------------------

    def check_declared_files(
        self, snapshot: RecordingResourceSnapshot
    ) -> list[str]:
        """Return human-readable missing-file roles for declared paths.

        Only file existence is checked; no content parsing, hashing or CUDA.
        """

        recording_dir = self._recording_dir(snapshot.project_id, snapshot.recording_id)
        missing: list[str] = []
        for resource in snapshot.resources:
            label = (
                resource.kind
                if resource.resource_id == resource.kind
                else f"{resource.kind}({resource.resource_id})"
            )
            for role in sorted(resource.paths):
                rel_path = resource.paths[role]
                if not rel_path:
                    continue
                if not self._resolve_declared_path(recording_dir, rel_path).is_file():
                    missing.append(f"{label}: {rel_path}")
        return missing

    @staticmethod
    def _resolve_declared_path(recording_dir: Path, rel_path: str) -> Path:
        candidate = Path(rel_path)
        if candidate.is_absolute():
            return candidate
        return recording_dir / candidate

    def get_mapping_readiness(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str] = (),
        required_reference_paths: Sequence[str] = (),
    ) -> MappingReadinessResult:
        """Evaluate light mapping readiness for one recording.

        Rules: ready when a snapshot exists with a present scene video file,
        a present canonical gaze file, at least one event resource carrying
        fixation capability, and every file declared by the default bundle.
        ``required_reference_paths`` (AOI library reference/mask files,
        resolved by the caller) are existence-checked only when non-empty.
        AOI ids are resolved by the caller (the service holds no library
        dependency); they participate only through the passed reference
        paths.  No parquet reads, no CUDA, no hashing.
        """

        snapshot = self.get_or_build_snapshot(project_id, recording_id)
        missing: list[dict[str, str]] = []
        recording_dir = self._recording_dir(project_id, recording_id)

        scene = snapshot.resource_by_id(SCENE_VIDEO_RESOURCE_ID)
        gaze = snapshot.resource_by_id(CANONICAL_GAZE_RESOURCE_ID)
        if scene is None or not scene.paths:
            missing.append(
                {
                    "role": "scene_video",
                    "resource_id": SCENE_VIDEO_RESOURCE_ID,
                    "detail": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Original scene video resource missing (scene video resource is not declared)")),
                }
            )
        else:
            video_role = "video"
            video_path = self._resolve_declared_path(recording_dir, scene.paths[video_role])
            if not video_path.is_file():
                missing.append(
                    {
                        "role": "scene_video",
                        "resource_id": scene.resource_id,
                        "detail": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Scene video file missing: {value}"), value=scene.paths[video_role]),
                    }
                )

        if gaze is None or not gaze.paths:
            missing.append(
                {
                    "role": "canonical_gaze",
                    "resource_id": CANONICAL_GAZE_RESOURCE_ID,
                    "detail": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Canonical gaze resource missing (gaze_samples.parquet)")),
                }
            )
        else:
            gaze_path = self._resolve_declared_path(recording_dir, gaze.paths["gaze"])
            if not gaze_path.is_file():
                missing.append(
                    {
                        "role": "canonical_gaze",
                        "resource_id": gaze.resource_id,
                        "detail": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Canonical gaze file missing: {value}"), value=gaze.paths['gaze']),
                    }
                )

        event_resources = [
            resource
            for resource in snapshot.resources
            if resource.kind == "gaze_events" and "fixation" in resource.capabilities
        ]
        if not event_resources:
            missing.append(
                {
                    "role": "fixation_events",
                    "resource_id": "",
                    "detail": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No usable fixation event resource (no event resource with fixation capability)")),
                }
            )

        default_bundle: dict[str, Any] | None = None
        bundle = next(
            (
                item
                for item in snapshot.bundles
                if item.bundle_id
                == str(snapshot.defaults.get("bundle_id") or ORIGINAL_SCENE_BUNDLE_ID)
            ),
            None,
        )
        if bundle is not None:
            event_resource = (
                snapshot.resource_by_id(bundle.event_resource_id)
                if bundle.event_resource_id
                else None
            )
            default_bundle = {
                **bundle.to_dict(),
                "video_path": (
                    str(
                        self._resolve_declared_path(
                            recording_dir,
                            scene.paths["video"],
                        )
                    )
                    if scene is not None and scene.paths.get("video")
                    else ""
                ),
                "event_run_id": (
                    bundle.event_resource_id
                    if event_resource is not None
                    and event_resource.origin == "recomputed"
                    else None
                ),
                "event_resource_id": bundle.event_resource_id,
                "event_origin": (
                    event_resource.origin if event_resource is not None else "none"
                ),
                "event_label": self._event_display_label(event_resource),
            }
            for resource_id in (
                bundle.video_resource_id,
                bundle.event_resource_id,
                bundle.gaze_resource_id,
            ):
                resource = (
                    snapshot.resource_by_id(resource_id) if resource_id else None
                )
                if resource is None:
                    continue
                label = (
                    resource.kind
                    if resource.resource_id == resource.kind
                    else f"{resource.kind}({resource.resource_id})"
                )
                for role in sorted(resource.paths):
                    rel_path = resource.paths[role]
                    if rel_path and not self._resolve_declared_path(
                        recording_dir, rel_path
                    ).is_file():
                        missing.append(
                            {
                                "role": f"{label}.{role}",
                                "resource_id": resource.resource_id,
                                "detail": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "File declared by the default bundle is missing: {rel_path}"), rel_path=rel_path),
                            }
                        )

        for ref_path in required_reference_paths:
            if ref_path and not Path(ref_path).is_file():
                missing.append(
                    {
                        "role": "aoi_reference",
                        "resource_id": "",
                        "detail": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "AOI reference file missing: {ref_path}"), ref_path=ref_path),
                    }
                )

        return MappingReadinessResult(
            ready=not missing,
            missing=tuple(missing),
            default_bundle=default_bundle,
            revision=int(snapshot.revision),
        )

    @staticmethod
    def _event_display_label(event_resource: RecordingResource | None) -> str:
        if event_resource is None:
            return ""
        if event_resource.origin == "vendor_native":
            return EVENT_LABEL_NATIVE
        if event_resource.origin == "recomputed":
            return EVENT_LABEL_RECOMPUTED
        return event_resource.resource_id
