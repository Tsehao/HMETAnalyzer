"""Backend boundary for validated scene-to-action gaze transfer.

The GUI never imports the Software-owned transfer pipeline or reads its CSV
outputs directly. This service performs the optional-runtime preflight,
invokes the packaged pipeline with the selected motion-DTW time map (an exact
frame table when the alignment declares one, otherwise its historical affine
map), and exposes only stable DTOs and derived-artifact paths to the adapter.
"""

from __future__ import annotations

import csv
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
import hashlib
import importlib.util
import json
import logging
import math
import shutil
import sys
import time
from pathlib import Path
from threading import RLock
from typing import Any, Callable, Mapping, Optional

from headgaze_v01.api.contracts import (
    GetSyncGazeTransferWindowRequest,
    RunSyncGazeTransferRequest,
    SyncGazeTransferResultDTO,
    SyncGazeTransferSampleDTO,
    SyncGazeTransferWindowResponse,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.cuda_memory_policy import (
    build_cuda_memory_plan,
    build_sync_cuda_workload,
)
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.application.model_asset_import_service import (
    ASSET_KEY_COTRACKER,
    ASSET_KEY_MAST3R,
)
from headgaze_v01.application.sync_frame_map import (
    FrameSyncMap,
    FrameSyncMapError,
    load_frame_sync_map,
    selected_frame_sync_map_path,
    selected_frame_sync_metadata_path,
    selected_frame_sync_relations_path,
    snapshot_frame_sync_map,
    validate_required_scene_frames,
)
from headgaze_v01.application.stream_bindings import (
    STREAM_IMU,
    load_stream_bindings,
    resolve_stream,
)
from headgaze_v01.application.media_resolver import (
    resolve_external_video,
    stems_from_provider,
)
from headgaze_v01.application.sync_artifact_publisher import SyncArtifactPublisher
from headgaze_v01.application.fixation_display_fill import (
    derive_fixation_display_points,
)
from headgaze_v01.domain.ids import new_short_id
from headgaze_v01.infrastructure.cuda_memory import is_cuda_oom, probe_cuda_memory
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import ensure_path_budget


# Routed by the app to pipeline.log; errors also reach error.log.
_LOGGER = logging.getLogger("headgaze_v01.gaze_transfer_service")


@dataclass(frozen=True)
class _ActionPtsProbeOutcome:
    file_signature: tuple[str, int, int, int, int, int] | None
    mapping: dict[int, int]
    elapsed_sec: float
    reusable: bool


def _action_video_file_signature(
    path: Path,
) -> tuple[str, int, int, int, int, int] | None:
    """Identify one unchanged local video without reading its contents."""

    try:
        resolved = path.resolve()
        stat = resolved.stat()
    except (OSError, RuntimeError):
        return None
    return (
        str(resolved),
        int(stat.st_dev),
        int(stat.st_ino),
        int(stat.st_size),
        int(stat.st_mtime_ns),
        int(stat.st_ctime_ns),
    )


def _probe_action_pts_snapshot(path: Path) -> _ActionPtsProbeOutcome:
    """Read exact frame PTS on a worker and reject a changed source file."""

    started = time.perf_counter()
    before = _action_video_file_signature(path)
    if before is None:
        return _ActionPtsProbeOutcome(None, {}, time.perf_counter() - started, False)
    mapping: dict[int, int] = {}
    try:
        from headgaze_v01.application.analysis_source_service import (
            AnalysisSourceService,
        )

        mapping = AnalysisSourceService._probe_action_pts_by_frame(path)
    except Exception:
        # The publisher retains its established synchronous probe fallback.
        pass
    elapsed_sec = time.perf_counter() - started
    after = _action_video_file_signature(path)
    reusable = bool(mapping) and before == after
    return _ActionPtsProbeOutcome(
        before if reusable else None,
        dict(mapping) if reusable else {},
        elapsed_sec,
        reusable,
    )


# Mapping modes whose fixation stage exports control snapshots, so a separate
# post-fixation stage can complete the per-sample table.
POST_FIXATION_STAGE_MODES = frozenset({"keyframe_mast3r", "cross_fixation_keyframe_mast3r"})

class _ResultRowIndex:
    """Byte-offset index of gaze_transfer_results.csv rows by action frame.

    The full per-sample table holds every gaze sample (~120 Hz), so reading the
    whole CSV for every player window is too slow. The index keeps only two
    integers per row and reads the requested rows on demand.
    """

    _lock = RLock()
    _cache: dict[str, tuple[tuple[int, int], "_ResultRowIndex"]] = {}

    def __init__(self, path: Path, header: list[str], frames: list[int], offsets: list[int]) -> None:
        order = sorted(range(len(frames)), key=lambda index: (frames[index], offsets[index]))
        self.path = path
        self.header = header
        self.frames = [frames[index] for index in order]
        self.offsets = [offsets[index] for index in order]

    @classmethod
    def for_path(cls, path: Path) -> Optional["_ResultRowIndex"]:
        try:
            stat = path.stat()
        except OSError:
            return None
        key = (int(stat.st_mtime_ns), int(stat.st_size))
        cache_key = str(path)
        with cls._lock:
            cached = cls._cache.get(cache_key)
            if cached is not None and cached[0] == key:
                return cached[1]
        index = cls._build(path)
        if index is None:
            return None
        with cls._lock:
            if len(cls._cache) >= 4:
                cls._cache.pop(next(iter(cls._cache)))
            cls._cache[cache_key] = (key, index)
        return index

    @classmethod
    def _build(cls, path: Path) -> Optional["_ResultRowIndex"]:
        try:
            with path.open("rb") as stream:
                header_line = stream.readline()
                header = next(csv.reader([header_line.decode("utf-8-sig")]))
                if "action_frame" not in header:
                    return None
                column = header.index("action_frame")
                width = len(header)
                frames: list[int] = []
                offsets: list[int] = []
                offset = stream.tell()
                for line in stream:
                    text = line.decode("utf-8")
                    if '"' in text:
                        fields = next(csv.reader([text]))
                    else:
                        fields = text.rstrip("\r\n").split(",")
                    if len(fields) != width:
                        return None  # multi-line field: use the plain reader
                    try:
                        frame = int(float(fields[column]))
                    except (TypeError, ValueError):
                        frame = None
                    if frame is not None:
                        frames.append(frame)
                        offsets.append(offset)
                    offset += len(line)
        except (OSError, UnicodeDecodeError, StopIteration):
            return None
        return cls(path, header, frames, offsets)

    def rows_between(self, start_frame: int, end_frame: int) -> list[dict[str, str]]:
        import bisect

        lo = bisect.bisect_left(self.frames, int(start_frame))
        hi = bisect.bisect_left(self.frames, int(end_frame))
        if hi <= lo:
            return []
        selected = sorted(self.offsets[lo:hi])
        rows: list[dict[str, str]] = []
        with self.path.open("rb") as stream:
            for offset in selected:
                stream.seek(offset)
                text = stream.readline().decode("utf-8")
                fields = next(csv.reader([text]))
                rows.append(dict(zip(self.header, fields)))
        return rows


class GazeTransferService:
    """Run the Software-owned local-transfer pipeline behind the V01 API."""

    METHOD = "mast3r_local_affine_knn_cotracker"
    PIPELINE_MODULE_NAME = "headgaze_v01._software_gaze_transfer_pipeline"

    def __init__(
        self,
        store: FilesystemStore,
        *,
        sync_weight_overrides: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._store = store
        # Verified settings import links for the MASt3R / CoTracker checkpoints
        # (asset key -> local file).  They win over the bundled package_root
        # layout; the source modules always stay on the bundled package_root.
        self._sync_weight_overrides = dict(sync_weight_overrides or {})
        self._artifact_publisher = SyncArtifactPublisher()
        self._display_pts_cache: dict[tuple[str, int, int, str], dict[int, int]] = {}
        self._display_pts_cache_lock = RLock()

    def _linked_sync_weight(self, asset_key: str) -> Optional[Path]:
        linked = str(self._sync_weight_overrides.get(asset_key, "") or "").strip()
        return Path(linked).expanduser().resolve() if linked else None

    def update_sync_weight_overrides(
        self, overrides: Optional[Mapping[str, str | Path]]
    ) -> None:
        """Hot-update verified MASt3R/CoTracker weight paths without restart."""
        self._sync_weight_overrides = {
            str(key): str(val) for key, val in dict(overrides or {}).items()
        }

    def _seed_display_pts_cache_after_publication(
        self,
        *,
        action_video: Path,
        file_signature: tuple[str, int, int, int, int, int] | None,
        action_pts_by_frame: dict[int, int] | None,
        manifest_video_path: str,
        manifest_video_sha256: str,
        ready: bool,
        pts_reused: bool,
    ) -> None:
        """Reuse the exact publication probe in this service's display cache.

        Seed only after READY and only when the publisher consumed the map and
        the action video still has the same stat identity used by the worker.
        The manifest digest is the same digest required by the normal window
        cache lookup, so the next preview avoids a duplicate frame scan.
        """

        expected_hash = str(manifest_video_sha256 or "").strip().casefold()
        if (
            not ready
            or not pts_reused
            or not action_pts_by_frame
            or file_signature is None
            or not expected_hash
        ):
            return
        try:
            resolved_path = str(action_video.resolve())
        except (OSError, RuntimeError):
            return
        if (
            resolved_path != file_signature[0]
            or str(manifest_video_path or "").strip() != resolved_path
            or _action_video_file_signature(action_video) != file_signature
        ):
            return
        try:
            stat = action_video.stat()
        except OSError:
            return
        cache_key = (
            resolved_path,
            int(stat.st_mtime_ns),
            int(stat.st_size),
            expected_hash,
        )
        with self._display_pts_cache_lock:
            self._display_pts_cache[cache_key] = dict(action_pts_by_frame)
            if len(self._display_pts_cache) > 8:
                self._display_pts_cache.pop(next(iter(self._display_pts_cache)))

    def _load_canonical_transfer_input(
        self,
        recording_path: Path,
        *,
        project_id: str,
        recording_id: str,
        scene_fps: float,
        event_run_id: str | None,
        event_source_kind: str,
        event_source_id: str | None,
    ) -> dict[str, Any] | None:
        """Load the canonical V01 input contract for the frozen transfer core.

        Legacy CSV input stays on the pipeline's existing loader.  This helper
        is used only when that complete CSV set is absent.  It resolves the
        explicitly selected event source through the publisher's shared
        resolver, then joins its actual membership to canonical sample IDs.
        """
        import pyarrow.parquet as pq

        recording_path = Path(recording_path)
        canonical_path = next(
            (
                candidate
                for candidate in (
                    recording_path / "gaze_samples.parquet",
                    recording_path / "canonical" / "gaze_samples.parquet",
                    recording_path / "source" / "gaze_samples.parquet",
                )
                if candidate.is_file()
            ),
            None,
        )
        if canonical_path is None:
            return None

        fps = self._finite_number(scene_fps)
        if fps is None or fps <= 0:
            raise ValueError("Canonical gaze transfer requires a finite positive scene video FPS.")

        required = {
            "sample_id",
            "t_session_us",
            "gaze_x_px",
            "gaze_y_px",
            "gaze_valid",
            "scene_frame_index",
        }
        try:
            schema_names = set(pq.read_schema(canonical_path).names)
        except Exception as exc:
            raise ValueError(f"Canonical gaze_samples.parquet schema is unreadable: {exc}") from exc
        missing = sorted(required - schema_names)
        if missing:
            raise ValueError(
                "Canonical gaze_samples.parquet is missing required transfer fields: "
                + ", ".join(missing)
            )

        try:
            table = pq.read_table(canonical_path, columns=sorted(required))
            canonical_rows = table.to_pylist()
        except Exception as exc:
            raise ValueError(f"Canonical gaze_samples.parquet could not be read: {exc}") from exc
        if not canonical_rows:
            raise ValueError("Canonical gaze_samples.parquet contains no samples.")

        sample_rows: list[dict[str, Any]] = []
        seen_sample_ids: set[int] = set()
        for source_row in canonical_rows:
            sample_id = self._required_integer(source_row.get("sample_id"), "sample_id")
            if sample_id in seen_sample_ids:
                raise ValueError(f"Canonical gaze_samples.parquet contains duplicate sample_id {sample_id}.")
            seen_sample_ids.add(sample_id)
            frame_index = self._required_integer(
                source_row.get("scene_frame_index"),
                f"scene_frame_index for sample_id {sample_id}",
            )
            if frame_index < 0:
                raise ValueError(f"Canonical scene_frame_index is negative for sample_id {sample_id}.")
            t_session_us = self._required_integer(
                source_row.get("t_session_us"),
                f"t_session_us for sample_id {sample_id}",
            )
            raw_valid = source_row.get("gaze_valid")
            if not isinstance(raw_valid, bool):
                raise ValueError(f"Canonical gaze_valid is not boolean for sample_id {sample_id}.")
            sample_rows.append(
                {
                    "sample_id": sample_id,
                    "t_session_us": t_session_us,
                    "scene_frame_index": frame_index,
                    # The accepted affine is defined in MP4 time.  Frame index
                    # at the probed scene-video FPS is the authoritative media
                    # axis; scene_frame_time_us and t_session_us use the
                    # acquisition/session clock and must not drive transfer.
                    "timestamp_us": int(round(frame_index / fps * 1_000_000.0)),
                    "gaze_x_px": self._optional_finite_number(source_row.get("gaze_x_px")),
                    "gaze_y_px": self._optional_finite_number(source_row.get("gaze_y_px")),
                    "gaze_valid": raw_valid,
                }
            )
        sample_rows.sort(key=lambda row: row["sample_id"])

        # Keep this exact resolver as the authority for both local Event Runs
        # and source-local vendor events.  An unreadable selected local source
        # never falls through to canonical vendor columns.
        event_source = self._artifact_publisher._load_event_source(
            recording_path,
            event_run_id,
            project_id=project_id,
            recording_id=recording_id,
            event_source_kind=event_source_kind,
            event_source_id=event_source_id,
        )
        if event_source.kind != event_source_kind:
            reason = str(event_source.lineage.get("reason") or "selected event source is unavailable")
            raise ValueError(reason)
        if event_source_id and event_source.source_id != event_source_id:
            raise ValueError("Resolved event source identity does not match the selected source ID.")

        known_sample_ids = {row["sample_id"] for row in sample_rows}
        event_type_by_id: dict[str, str] = {}
        for event in event_source.rows:
            event_id = str(event.get("event_id") or "").strip()
            if not event_id or event_id in event_type_by_id:
                raise ValueError("Selected event source contains missing or duplicate event identity.")
            event_type_by_id[event_id] = self._normalize_transfer_event_type(event.get("event_type"))

        event_id_by_sample: dict[int, str] = {}
        for membership in event_source.membership_rows or []:
            sample_id = self._required_integer(membership.get("sample_id"), "event sample_id")
            event_id = str(membership.get("event_id") or "").strip()
            if sample_id not in known_sample_ids:
                raise ValueError(
                    f"Selected event source membership references unknown sample_id {sample_id}."
                )
            if not event_id or event_id not in event_type_by_id:
                raise ValueError("Selected event source membership has no matching event identity.")
            if sample_id in event_id_by_sample:
                raise ValueError(
                    f"Selected event source has duplicate membership for sample_id {sample_id}."
                )
            event_id_by_sample[sample_id] = event_id

        for row in sample_rows:
            event_id = event_id_by_sample.get(row["sample_id"])
            row["event_id"] = event_id
            row["event_type"] = event_type_by_id.get(event_id, "unknown")
            row["event_source_kind"] = event_source.kind
            row["event_source_id"] = event_source.source_id

        return {
            "contract": "v01_canonical_gaze_transfer/v1",
            "canonical_gaze_path": str(canonical_path.resolve()),
            "scene_fps": fps,
            "timestamp_scale_raw_per_sec": 1_000_000.0,
            "event_source_kind": event_source.kind,
            "event_source_id": event_source.source_id,
            "event_run_id": event_source.event_run_id,
            "event_source_lineage": dict(event_source.lineage),
            "sample_rows": sample_rows,
            "sample_frame_indices": {
                row["sample_id"]: row["scene_frame_index"] for row in sample_rows
            },
            "_resolved_event_source": event_source,
        }

    @staticmethod
    def _finite_number(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @classmethod
    def _required_integer(cls, value: Any, field: str) -> int:
        number = cls._finite_number(value)
        if number is None or not number.is_integer():
            raise ValueError(f"Canonical {field} must be a finite integer.")
        return int(number)

    @classmethod
    def _optional_finite_number(cls, value: Any) -> float | None:
        return cls._finite_number(value)

    @staticmethod
    def _normalize_transfer_event_type(value: Any) -> str:
        label = str(value or "").strip().casefold()
        if "fixation" in label:
            return "fixation"
        if "saccade" in label:
            return "saccade"
        if "blink" in label:
            return "blink"
        return "unknown"

    @staticmethod
    def _legacy_csv_input_available(source_dir: Path) -> bool:
        return (
            (source_dir / "gaze_data.csv").is_file()
            and any(
                (source_dir / name).is_file()
                for name in ("rawGazeDataOnScene.csv", "rawGazeDataOnScence.csv")
            )
            and (source_dir / "video_timestamp.csv").is_file()
        )

    def run(
        self,
        request: RunSyncGazeTransferRequest,
        cancellation: CancellationToken | None = None,
        progress_callback: Optional[Callable[[Any], None]] = None,
    ) -> SyncGazeTransferResultDTO:
        run_started = time.perf_counter()
        mapping_mode = str(request.mapping_mode or "cross_fixation_keyframe_mast3r")
        # Older API callers may send only the former CoTracker boolean. Keep
        # that explicit request reproducible as the named legacy algorithm;
        # new callers select one of the mapping modes directly.
        if "mapping_mode" not in request.model_fields_set and request.enable_cotracker:
            mapping_mode = "legacy_anchor_tracking"
        cotracker_required = mapping_mode in {
            "visual_control_cotracker",
            "legacy_anchor_tracking",
        }
        request = request.model_copy(
            update={
                "mapping_mode": mapping_mode,
                "enable_cotracker": cotracker_required,
            }
        )
        alignment = request.alignment
        accepted = self._alignment_accepted(alignment)
        if not accepted:
            return self._result(
                request,
                status="unavailable",
                alignment_accepted=False,
                reason=(
                    alignment.ambiguity_reason
                    or "Temporal alignment must be completed with status=ok and finite alpha/beta."
                ),
            )

        if not request.output_dir or not str(request.output_dir).strip():
            return self._result(
                request,
                status="unavailable",
                alignment_accepted=True,
                reason="An explicit isolated output_dir is required; formal recording data is read-only.",
            )

        event_source_kind, event_source_id = self._event_source_selection(request)
        if event_source_kind not in {"event_run", "vendor_native_fallback"}:
            return self._result(
                request,
                status="unavailable",
                alignment_accepted=True,
                reason=f"Unsupported event source kind: {event_source_kind}.",
                event_source_kind=event_source_kind,
                event_source_id=event_source_id,
            )
        if event_source_kind == "event_run" and not request.event_run_id:
            return self._result(
                request,
                status="unavailable",
                alignment_accepted=True,
                reason="A local Event Run source requires an explicit event_run_id.",
                event_source_kind=event_source_kind,
                event_source_id=event_source_id,
            )
        if event_source_kind == "vendor_native_fallback" and request.event_run_id:
            return self._result(
                request,
                status="unavailable",
                alignment_accepted=True,
                reason="A vendor-native event source cannot carry a local event_run_id.",
                event_source_kind=event_source_kind,
                event_source_id=event_source_id,
            )

        # Create the progress sink before runtime preflight so the UI can
        # observe the task even when an optional ML dependency is unavailable.
        progress = ProgressSink(
            f"gaze_transfer_{request.recording_id}", callback=progress_callback
        )
        progress.emit(
            "runtime_preflight",
            0,
            100,
            "percent",
            0.0,
            "sync.gaze_transfer_preflight",
        )
        output_root = self._isolated_output_dir(
            request.project_id, request.recording_id, request.output_dir
        )
        # Every transfer attempt gets its own immutable directory.  Reusing a
        # deterministic ``gaze_transfer`` directory would let a later retry
        # replace the manifest/CSV behind an already selected source ID.  The
        # caller's path is therefore a run root, while the returned
        # ``output_dir`` identifies this concrete attempt.
        # Short IDs (10 characters, not 26): these two names sit in the deepest sync
        # paths, which must stay under the Windows path limit.
        output_dir = output_root / f"transfer_{new_short_id()}"
        while output_dir.exists():
            output_dir = output_root / f"transfer_{new_short_id()}"
        # V2 writes its source lineage into sample-level results.  Allocate it
        # before running so the CSV and the immutable manifest agree without a
        # post-publish rewrite that would invalidate artifact checksums.
        transfer_run_id = f"sync_{new_short_id()}"
        analysis_source_id = f"sync:{transfer_run_id}"
        generated_paths = [
            output_dir / "manifest.json",
            output_dir / "gaze_transfer_results.csv",
            output_dir / "fixation_transfer.csv",
            output_dir / "event_time_projection.csv",
            output_dir / "post_fixation_mapping_lineage.json",
        ]
        if mapping_mode in POST_FIXATION_STAGE_MODES:
            sidecar_dir = output_dir.parent / "postfix" / transfer_run_id
            generated_paths.extend(
                (
                    output_dir / "gaze_transfer_results_fixation_stage.csv",
                    output_dir / "postfix_manifest.json",
                    sidecar_dir / "gaze_transfer_results_postfixation.csv",
                    sidecar_dir / "post_fixation_mapping_manifest.json",
                )
            )
        ensure_path_budget(
            generated_paths,
            operation="run sync gaze transfer",
        )
        frame_sync_map: FrameSyncMap | None = None
        frame_sync_map_snapshot: Path | None = None
        pts_probe_executor: ThreadPoolExecutor | None = None
        pts_probe_future: Future[_ActionPtsProbeOutcome] | None = None
        pipeline_elapsed_sec = 0.0
        try:
            selected_map_path = selected_frame_sync_map_path(alignment)
            if selected_map_path is not None:
                selected_relation_path = selected_frame_sync_relations_path(alignment)
                selected_metadata_path = selected_frame_sync_metadata_path(alignment)
                selected_map = load_frame_sync_map(
                    selected_map_path,
                    relation_path=selected_relation_path,
                    metadata_path=selected_metadata_path,
                )
                frame_sync_map_snapshot, _frame_sync_lineage_path = snapshot_frame_sync_map(
                    selected_map,
                    output_dir,
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    alignment=alignment,
                )
                # Consume the pinned copy so later writes to the alignment
                # directory cannot change this transfer attempt.
                relation_snapshot = output_dir / "frame_sync_relations.csv"
                frame_sync_map = load_frame_sync_map(
                    frame_sync_map_snapshot,
                    relation_path=(
                        relation_snapshot
                        if relation_snapshot.is_file()
                        else None
                    ),
                    metadata_path=(
                        output_dir / "frame_sync_map_metadata.json"
                        if (output_dir / "frame_sync_map_metadata.json").is_file()
                        else None
                    ),
                )
        except (FrameSyncMapError, OSError) as exc:
            return self._result(
                request,
                status="failed",
                alignment_accepted=True,
                reason=f"Declared frame_sync_map failed validation: {exc}",
                output_dir=output_dir,
                event_source_kind=event_source_kind,
                event_source_id=event_source_id,
            )
        package_root, dependencies = self._runtime_preflight(
            request.model_root,
            enable_cotracker=cotracker_required,
            device=request.device,
            weight_overrides=self._sync_weight_overrides,
        )
        if dependencies:
            progress.emit(
                "runtime_unavailable",
                100,
                100,
                "percent",
                100.0,
                "sync.gaze_transfer_unavailable",
            )
            return self._result(
                request,
                status="unavailable",
                alignment_accepted=True,
                reason="; ".join(dependencies),
                output_dir=output_dir,
            )

        if cancellation is not None and cancellation.is_cancelled():
            return self._result(
                request,
                status="cancelled",
                alignment_accepted=True,
                reason="Gaze transfer was cancelled before model initialization.",
                output_dir=output_dir,
            )

        progress.emit(
            "runtime_preflight",
            5,
            100,
            "preflight",
            5.0,
            "sync.gaze_transfer_preflight",
        )
        try:
            module = self._load_pipeline()
            recording_path = self._store.recording_path(
                request.project_id, request.recording_id
            )
            source_dir = recording_path / "source"
            canonical_input = None
            if not self._legacy_csv_input_available(source_dir):
                try:
                    canonical_input = self._load_canonical_transfer_input(
                        recording_path,
                        project_id=request.project_id,
                        recording_id=request.recording_id,
                        scene_fps=float(alignment.scene_fps),
                        event_run_id=request.event_run_id,
                        event_source_kind=event_source_kind,
                        event_source_id=event_source_id,
                    )
                    if frame_sync_map is not None and canonical_input is not None:
                        validate_required_scene_frames(
                            frame_sync_map,
                            canonical_input["sample_frame_indices"].values(),
                        )
                except (OSError, ValueError) as exc:
                    return self._result(
                        request,
                        status="unavailable",
                        alignment_accepted=True,
                        reason=f"Canonical gaze-transfer input is unavailable: {exc}",
                        output_dir=output_dir,
                        event_source_kind=event_source_kind,
                        event_source_id=event_source_id,
                    )
            # One discovery pass shared by the descriptor/publisher and the
            # pipeline input (settings batch B): both see the same files.
            scene_discovery_video, action_discovery_video = (
                self._find_transfer_videos(recording_path)
            )
            # ``_find_transfer_videos`` uses ``Path("")`` as its "absent"
            # marker for legacy callers; the explicit Config fields must be
            # ``None`` so the pipeline falls back to its own lookup instead
            # of trying to read the current directory as a video.
            scene_video_explicit = (
                scene_discovery_video if str(scene_discovery_video) not in ("", ".") else None
            )
            action_video_explicit = (
                action_discovery_video if str(action_discovery_video) not in ("", ".") else None
            )
            # A bound or unbound IMU stream decides the file; without a
            # binding the pipeline keeps its own imu.csv lookup.
            imu_bindings = load_stream_bindings(recording_path)
            imu_path_explicit = STREAM_IMU in imu_bindings.bindings
            imu_stream = resolve_stream(recording_path, STREAM_IMU, bindings=imu_bindings)
            imu_path = (
                (imu_stream.standard_path or imu_stream.path)
                if imu_path_explicit and imu_stream.usable
                else None
            )

            def report_pipeline_progress(stage: str, percent: float, message: str) -> None:
                # Reserve the final 12% for post-fixation mapping, publication,
                # and the optional merged display export. The underlying
                # pipeline's final 100% event therefore cannot make the GUI
                # appear complete before these service stages finish.
                outer_percent = max(0.0, min(88.0, float(percent) * 0.88))
                reported_stage = (
                    "pipeline_finished"
                    if str(stage).casefold() == "completed"
                    else stage
                )
                progress.emit(
                    reported_stage,
                    int(round(outer_percent)),
                    100,
                    "percent",
                    outer_percent,
                    message,
                )

            config = module.Config(
                input_dir=source_dir.resolve(),
                output_dir=output_dir,
                device=request.device,
                # Explicit media identity (settings batch B): the shared
                # resolver picked these files once; the pipeline consumes
                # exactly these paths instead of re-scanning the directory
                # with its legacy two-name subset.  Absent files keep ``None``
                # and the pipeline's own lookup (old behaviour) as fallback.
                scene_video_path=scene_video_explicit,
                action_video_path=action_video_explicit,
                imu_path=imu_path,
                imu_path_explicit=imu_path_explicit,
                frame_sync_map_path=frame_sync_map_snapshot,
                frame_sync_expected_scene_fps=(
                    float(alignment.scene_fps) if frame_sync_map is not None else None
                ),
                frame_sync_expected_action_fps=(
                    float(alignment.action_fps) if frame_sync_map is not None else None
                ),
                frame_sync_expected_scene_frame_count=(
                    int(alignment.scene_frame_count) if frame_sync_map is not None else None
                ),
                frame_sync_expected_action_frame_count=(
                    int(alignment.action_frame_count) if frame_sync_map is not None else None
                ),
                frame_sync_frame_index_base=(
                    int(alignment.frame_index_base) if frame_sync_map is not None else 0
                ),
                action_time_scale=float(alignment.action_time_per_scene_time),
                action_time_intercept_sec=float(alignment.action_time_at_scene_zero_sec),
                canonical_input=canonical_input,
                analysis_source_id=analysis_source_id,
                # Use the tested implementation's device-aware selector:
                # CUDA inference also searches correspondences on CUDA, while
                # CPU and MPS inference retain the safe CPU matcher.
                mast3r_match_device="auto",
                mapping_phase=request.mapping_phase,
                mapping_mode=request.mapping_mode,
                output_profile=request.mapping_output_profile,
                local_homography_ransac_threshold_norm=request.local_homography_ransac_threshold_norm,
                mast3r_size=int(request.mast3r_input_size),
                mast3r_precision=str(request.mast3r_precision),
                enable_cotracker=cotracker_required,
                render_videos=request.render_videos,
                save_debug_frames=request.save_debug_frames,
                mast3r_weights=(
                    self._linked_sync_weight(ASSET_KEY_MAST3R)
                    or (package_root / "mast3r" / "MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth")
                ),
                cotracker_weights=(
                    self._linked_sync_weight(ASSET_KEY_COTRACKER)
                    or (package_root / "co-tracker" / "checkpoints" / "scaled_offline.pth")
                ),
                package_root=package_root,
                progress_callback=report_pipeline_progress,
                cancellation_callback=(
                    cancellation.is_cancelled if cancellation is not None else None
                ),
            )
            # The publisher needs exact action-video presentation timestamps
            # for display-only fixation interpolation. Decode them while the
            # model pipeline already has the application busy; the guarded
            # snapshot is reused only if the input video stays unchanged.
            if (
                frame_sync_map is not None
                and action_video_explicit is not None
                and action_video_explicit.is_file()
            ):
                pts_probe_executor = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix="sync-action-pts",
                )
                pts_probe_future = pts_probe_executor.submit(
                    _probe_action_pts_snapshot,
                    action_video_explicit,
                )
            # ``run_pipeline`` reports its own ordered stages (8% input
            # loading, 15% temporal mapping, 25% model initialisation, ...).
            # Do not publish an artificial 20% event here: doing so makes the
            # progress bar jump backwards when the reference pipeline emits
            # its first 8% update and makes a healthy run look stalled.
            pipeline_started = time.perf_counter()
            exit_code = int(module.run_pipeline(config))
            pipeline_elapsed_sec = time.perf_counter() - pipeline_started
            if cancellation is not None and cancellation.is_cancelled():
                return self._result(
                    request,
                    status="cancelled",
                    alignment_accepted=True,
                    reason="Gaze transfer was cancelled.",
                    output_dir=output_dir,
                )
            result_csv = output_dir / "gaze_transfer_results.csv"
            if exit_code != 0 or not result_csv.is_file():
                structured_reason = self._extract_pipeline_failure_reason(output_dir)
                return self._result(
                    request,
                    status="failed",
                    alignment_accepted=True,
                    reason=structured_reason
                    or (
                        "Software gaze-transfer pipeline failed; inspect "
                        f"{output_dir / 'logs' / 'error_log.csv'}"
                    ),
                    output_dir=output_dir,
                    result_csv=result_csv if result_csv.is_file() else None,
                )
            valid_count, total_count = self._count_result_rows(result_csv)
            recording_path = self._store.recording_path(
                request.project_id, request.recording_id
            )
            scene_video, action_video = self._find_transfer_videos(recording_path)
            post_fixation_cancelled = False
            post_fixation_stage = None
            post_fixation_state: dict[str, Any] = {
                "status": "unsupported_mode",
                "mapping_mode": mapping_mode,
                "reason": (
                    f"Mapping mode '{mapping_mode}' does not export saved visual controls for the "
                    "post-fixation stage; this source contains fixation-stage samples only."
                ),
            }
            if mapping_mode in POST_FIXATION_STAGE_MODES:
                post_fixation_state = {"status": "pending", "mapping_mode": mapping_mode}

                def run_post_fixation_stage(
                    stage_output_dir: Path,
                    event_rows: list[dict[str, Any]],
                ) -> dict[str, Any]:
                    nonlocal post_fixation_cancelled
                    progress.emit(
                        "post_fixation_mapping",
                        90,
                        100,
                        "percent",
                        90.0,
                        "sync.gaze_transfer_post_fixation",
                    )
                    if cancellation is not None and cancellation.is_cancelled():
                        post_fixation_cancelled = True
                        return {
                            "status": "cancelled",
                            "mapping_mode": mapping_mode,
                            "reason": "Post-fixation sample mapping was cancelled before it started.",
                        }

                    canonical_samples_path = (
                        Path(str(canonical_input["canonical_gaze_path"]))
                        if canonical_input and canonical_input.get("canonical_gaze_path")
                        else next(
                            (
                                candidate
                                for candidate in (
                                    recording_path / "gaze_samples.parquet",
                                    recording_path / "canonical" / "gaze_samples.parquet",
                                    recording_path / "source" / "gaze_samples.parquet",
                                )
                                if candidate.is_file()
                            ),
                            None,
                        )
                    )
                    frame_map_path = stage_output_dir / "frame_sync_map.csv"
                    controls_path = stage_output_dir / "post_fixation_visual_controls.json"
                    missing_inputs = [
                        label
                        for label, available in (
                            ("canonical gaze_samples.parquet", canonical_samples_path is not None and canonical_samples_path.is_file()),
                            ("pinned frame_sync_map.csv", frame_map_path.is_file()),
                            ("post_fixation_visual_controls.json", controls_path.is_file()),
                            ("event_time_projection.csv", (stage_output_dir / "event_time_projection.csv").is_file()),
                            ("selected event rows", bool(event_rows)),
                        )
                        if not available
                    ]
                    if missing_inputs:
                        return {
                            "status": "unavailable",
                            "mapping_mode": mapping_mode,
                            "reason": "Post-fixation mapping requires " + ", ".join(missing_inputs) + ".",
                        }

                    base_result_path = stage_output_dir / "gaze_transfer_results.csv"
                    fixation_stage_path = stage_output_dir / "gaze_transfer_results_fixation_stage.csv"
                    if fixation_stage_path.exists():
                        return {
                            "status": "failed",
                            "mapping_mode": mapping_mode,
                            "reason": "Fixation-stage result snapshot already exists in the new run directory.",
                        }
                    shutil.copyfile(base_result_path, fixation_stage_path)
                    base_digest = hashlib.sha256()
                    with fixation_stage_path.open("rb") as base_stream:
                        for chunk in iter(lambda: base_stream.read(1024 * 1024), b""):
                            base_digest.update(chunk)

                    started = time.perf_counter()
                    sidecar_output_dir = (
                        stage_output_dir.parent / "postfix" / transfer_run_id
                    )
                    try:
                        from headgaze_v01.application.post_fixation_mapping import (
                            postprocess_completed_run,
                        )

                        post_result = postprocess_completed_run(
                            run_dir=stage_output_dir,
                            canonical_samples=canonical_samples_path,
                            event_projection=stage_output_dir / "event_time_projection.csv",
                            # The selected source rows carry exact sample/event
                            # membership for both local Event Runs and the
                            # vendor-native fallback.
                            vendor_events=event_rows,
                            frame_sync_map=frame_map_path,
                            output_dir=sidecar_output_dir,
                            action_frame_count=self._int(
                                getattr(alignment, "action_frame_count", None)
                            ),
                            # One output row per canonical gaze sample, with a
                            # flagged low-confidence coordinate wherever the
                            # scene gaze is valid.
                            keep_pre_first_fixation_samples=True,
                            fill_unmapped_samples=True,
                        )
                        elapsed_sec = time.perf_counter() - started
                        if cancellation is not None and cancellation.is_cancelled():
                            post_fixation_cancelled = True
                            return {
                                "status": "cancelled",
                                "mapping_mode": mapping_mode,
                                "reason": "Post-fixation sample mapping was cancelled before publication.",
                                "elapsed_sec": elapsed_sec,
                            }
                        if not post_result.result_csv.is_file() or not post_result.manifest_json.is_file():
                            raise ValueError("Post-fixation mapper did not produce both required artifacts.")

                        published_sidecar_manifest = (
                            stage_output_dir / "postfix_manifest.json"
                        )
                        published_manifest_digest = self._pin_post_fixation_manifest_input(
                            post_result.manifest_json,
                            fixation_stage_path,
                            published_sidecar_manifest,
                        )
                        published_sidecar_payload = json.loads(
                            published_sidecar_manifest.read_text(encoding="utf-8")
                        )

                        temporary_result = stage_output_dir / "gaze_transfer_results.csv.postfix.tmp"
                        shutil.copyfile(post_result.result_csv, temporary_result)
                        temporary_result.replace(base_result_path)
                        progress.emit(
                            "post_fixation_mapping",
                            94,
                            100,
                            "percent",
                            94.0,
                            "sync.gaze_transfer_post_fixation",
                        )
                        relative_sidecar_root = f"../postfix/{transfer_run_id}"
                        return {
                            "status": "completed",
                            "mapping_mode": mapping_mode,
                            "sidecar_result_path": f"{relative_sidecar_root}/{post_result.result_csv.name}",
                            "sidecar_manifest_path": f"{relative_sidecar_root}/{post_result.manifest_json.name}",
                            "published_manifest_artifact": published_sidecar_manifest.name,
                            "published_manifest_sha256": published_manifest_digest,
                            "sample_count": post_result.sample_count,
                            "mapped_post_fixation_sample_count": post_result.mapped_poststage_count,
                            "transform_count": post_result.transform_count,
                            "dropped_pre_first_fixation_count": post_result.dropped_pre_first_count,
                            "fixation_stage_result_sha256": base_digest.hexdigest(),
                            "elapsed_sec": elapsed_sec,
                            "model_calls": published_sidecar_payload.get(
                                "model_calls_in_poststage", {}
                            ),
                        }
                    except Exception as exc:
                        return {
                            "status": "failed",
                            "mapping_mode": mapping_mode,
                            "reason": f"{type(exc).__name__}: {exc}",
                            "elapsed_sec": time.perf_counter() - started,
                            "fixation_stage_result_sha256": base_digest.hexdigest(),
                        }

                post_fixation_stage = run_post_fixation_stage
            else:
                progress.emit(
                    "post_fixation_mapping",
                    92,
                    100,
                    "percent",
                    92.0,
                    "sync.gaze_transfer_fixation_only",
                )
            action_pts_probe_outcome: _ActionPtsProbeOutcome | None = None
            action_pts_by_frame: dict[int, int] | None = None
            action_pts_wait_sec = 0.0
            action_pts_file_signature: tuple[str, int, int, int, int, int] | None = None
            if pts_probe_future is not None:
                pts_wait_started = time.perf_counter()
                while True:
                    try:
                        action_pts_probe_outcome = pts_probe_future.result(timeout=0.1)
                        break
                    except FutureTimeout:
                        if cancellation is not None and cancellation.is_cancelled():
                            return self._result(
                                request,
                                status="cancelled",
                                alignment_accepted=True,
                                reason="Gaze transfer was cancelled while preparing exact action-video timestamps.",
                                output_dir=output_dir,
                            )
                    except Exception:
                        # Preserve the publisher's normal exact-probe fallback.
                        action_pts_probe_outcome = None
                        break
                action_pts_wait_sec = time.perf_counter() - pts_wait_started
                if (
                    action_pts_probe_outcome is not None
                    and action_pts_probe_outcome.reusable
                    and action_pts_probe_outcome.file_signature
                    == _action_video_file_signature(action_video)
                ):
                    action_pts_by_frame = dict(action_pts_probe_outcome.mapping)
                    action_pts_file_signature = action_pts_probe_outcome.file_signature
            if cancellation is not None and cancellation.is_cancelled():
                return self._result(
                    request,
                    status="cancelled",
                    alignment_accepted=True,
                    reason="Gaze transfer was cancelled before publication.",
                    output_dir=output_dir,
                )
            def action_pts_snapshot_is_current(path: Path) -> bool:
                return (
                    action_pts_file_signature is not None
                    and _action_video_file_signature(path) == action_pts_file_signature
                )

            artifact = self._artifact_publisher.publish(
                output_dir=output_dir,
                project_id=request.project_id,
                recording_id=request.recording_id,
                alignment=alignment,
                action_video=action_video,
                scene_video=scene_video,
                event_run_id=request.event_run_id,
                event_source_kind=event_source_kind,
                event_source_id=event_source_id,
                transfer_run_id=transfer_run_id,
                resolved_event_source=(
                    canonical_input.get("_resolved_event_source")
                    if canonical_input is not None
                    else None
                ),
                canonical_sample_frames=(
                    canonical_input.get("sample_frame_indices")
                    if canonical_input is not None
                    else None
                ),
                scene_fps=(canonical_input.get("scene_fps") if canonical_input else None),
                frame_sync_map=frame_sync_map,
                post_fixation_stage=post_fixation_stage,
                post_fixation_state=post_fixation_state,
                action_pts_by_frame=action_pts_by_frame,
                action_pts_validator=(
                    action_pts_snapshot_is_current
                    if action_pts_by_frame is not None
                    else None
                ),
                performance_timings={
                    "pipeline_sec": pipeline_elapsed_sec,
                    "action_pts_probe_sec": (
                        action_pts_probe_outcome.elapsed_sec
                        if action_pts_probe_outcome is not None
                        else None
                    ),
                    "action_pts_wait_sec": action_pts_wait_sec,
                    "elapsed_before_publisher_sec": time.perf_counter() - run_started,
                },
            )
            published_video = artifact.get("video")
            if not isinstance(published_video, dict):
                published_video = {}
            published_performance = artifact.get("performance")
            if not isinstance(published_performance, dict):
                published_performance = {}
            self._seed_display_pts_cache_after_publication(
                action_video=action_video,
                file_signature=action_pts_file_signature,
                action_pts_by_frame=action_pts_by_frame,
                manifest_video_path=str(published_video.get("path") or ""),
                manifest_video_sha256=str(published_video.get("sha256") or ""),
                ready=bool(artifact.get("ready")) and (output_dir / "READY").is_file(),
                pts_reused=bool(published_performance.get("action_pts_reused")),
            )
            progress.emit(
                "sync_publication",
                96,
                100,
                "percent",
                96.0,
                "sync.gaze_transfer_publish",
            )
            valid_count, total_count = self._count_result_rows(result_csv)
            if post_fixation_cancelled:
                return self._result(
                    request,
                    status="cancelled",
                    alignment_accepted=True,
                    reason="Post-fixation sample mapping was cancelled; no READY external source was published.",
                    output_dir=output_dir,
                    result_csv=result_csv,
                    valid_sample_count=valid_count,
                    total_sample_count=total_count,
                    transfer_run_id=artifact.get("transfer_run_id"),
                    source_id=artifact.get("source_id"),
                    alignment_id=artifact.get("alignment_id"),
                    source_ready=False,
                    manifest_path=artifact.get("manifest_path"),
                    fixation_transfer_csv=str(output_dir / "fixation_transfer.csv"),
                    event_time_projection_csv=str(output_dir / "event_time_projection.csv"),
                    event_run_id=artifact.get("event_run_id"),
                    event_source_kind=artifact.get("event_source"),
                    event_source_id=artifact.get("event_source_id"),
                    event_projection_id=artifact.get("event_projection_id"),
                )
            published_post_fixation = artifact.get("post_fixation_sample_mapping") or {}
            if (
                post_fixation_stage is not None
                and str(published_post_fixation.get("status") or "").casefold() != "completed"
            ):
                return self._result(
                    request,
                    status="failed",
                    alignment_accepted=True,
                    reason=str(
                        artifact.get("qa_reason")
                        or published_post_fixation.get("reason")
                        or "Required post-fixation mapping did not complete; no READY full-sample source was published."
                    ),
                    output_dir=output_dir,
                    result_csv=result_csv,
                    external_gaze_available=False,
                    valid_sample_count=valid_count,
                    total_sample_count=total_count,
                    transfer_run_id=artifact.get("transfer_run_id"),
                    source_id=artifact.get("source_id"),
                    alignment_id=artifact.get("alignment_id"),
                    source_ready=False,
                    manifest_path=artifact.get("manifest_path"),
                    fixation_transfer_csv=str(output_dir / "fixation_transfer.csv"),
                    event_time_projection_csv=str(output_dir / "event_time_projection.csv"),
                    event_run_id=artifact.get("event_run_id"),
                    event_source_kind=artifact.get("event_source"),
                    event_source_id=artifact.get("event_source_id"),
                    event_projection_id=artifact.get("event_projection_id"),
                )
            display_export_video = None
            display_export_error = None
            display_points_csv = output_dir / "fixation_display_points.csv"
            if artifact.get("ready") and request.render_videos:
                display_points = self._read_csv_rows(display_points_csv)
                if display_points:
                    try:
                        export_dir = (
                            output_dir.parent
                            / "display_exports"
                            / str(artifact.get("transfer_run_id") or transfer_run_id)
                        )
                        export_dir.mkdir(parents=True, exist_ok=False)
                        export_csv = export_dir / "fixation_display_points.csv"
                        shutil.copyfile(display_points_csv, export_csv)
                        result_table = module.pd.read_csv(result_csv)
                        _scene_annotations, action_annotations = (
                            module.build_frame_annotations(
                                result_table,
                                display_points=display_points,
                            )
                        )
                        display_video = export_dir / "action_gaze_transfer_display.mp4"
                        display_logger = module.CsvLogger(export_dir)
                        module.render_video(
                            action_video,
                            display_video,
                            float(alignment.action_fps),
                            action_annotations,
                            int(config.render_max_side),
                            "action",
                            display_logger,
                            progress_callback=lambda fraction: progress.emit(
                                "display_export",
                                97,
                                100,
                                "render_display_export",
                                97.0 + 2.0 * float(fraction),
                                "sync.gaze_transfer_display_export",
                            ),
                            cancellation_callback=(
                                cancellation.is_cancelled
                                if cancellation is not None
                                else None
                            ),
                        )
                        if display_video.is_file() and display_video.stat().st_size > 0:
                            (export_dir / "display_export.json").write_text(
                                json.dumps(
                                    {
                                        "schema": "fixation-display-export/v1",
                                        "transfer_run_id": artifact.get("transfer_run_id"),
                                        "source_manifest": artifact.get("manifest_path"),
                                        "source_video": str(action_video.resolve()),
                                        "display_points_csv": str(export_csv.resolve()),
                                        "display_point_count": len(display_points),
                                        "output_video": str(display_video.resolve()),
                                    },
                                    ensure_ascii=False,
                                    indent=2,
                                ),
                                encoding="utf-8",
                            )
                            display_export_video = str(display_video.resolve())
                        else:
                            display_export_error = (
                                "The separate display overlay video was not produced."
                            )
                    except Exception as exc:
                        # A secondary display export must not change the
                        # completed analytical run or its immutable READY
                        # artifact. The separate CSV remains available and
                        # the API reports why the video export is absent.
                        display_export_video = None
                        display_export_error = str(exc) or type(exc).__name__
            if request.event_source_kind and artifact.get("event_source") == "none":
                reason = str(
                    artifact.get("qa_reason")
                    or "Selected event source could not be resolved; no source fallback was applied."
                )
                return self._result(
                    request,
                    status="unavailable",
                    alignment_accepted=True,
                    reason=reason,
                    output_dir=output_dir,
                    result_csv=result_csv,
                    transfer_run_id=artifact.get("transfer_run_id"),
                    source_id=artifact.get("source_id"),
                    alignment_id=artifact.get("alignment_id"),
                    source_ready=False,
                    manifest_path=artifact.get("manifest_path"),
                    fixation_transfer_csv=str(output_dir / "fixation_transfer.csv"),
                    event_time_projection_csv=str(output_dir / "event_time_projection.csv"),
                    event_run_id=artifact.get("event_run_id"),
                    event_source_kind=artifact.get("event_source"),
                    event_source_id=artifact.get("event_source_id"),
                    event_projection_id=artifact.get("event_projection_id"),
                )
            progress.emit(
                "completed",
                100,
                100,
                "result",
                100.0,
                "sync.gaze_transfer_completed",
            )
            return self._result(
                request,
                status="completed",
                alignment_accepted=True,
                # Availability is structural: a completed transfer artifact
                # remains consumable for review even when strict valid/mapped
                # diagnostics are zero.
                external_gaze_available=result_csv.is_file(),
                valid_sample_count=valid_count,
                total_sample_count=total_count,
                output_dir=output_dir,
                result_csv=result_csv,
                transfer_run_id=artifact.get("transfer_run_id"),
                source_id=artifact.get("source_id"),
                alignment_id=artifact.get("alignment_id"),
                source_ready=bool(artifact.get("ready")),
                manifest_path=artifact.get("manifest_path"),
                fixation_transfer_csv=str(output_dir / "fixation_transfer.csv"),
                event_time_projection_csv=str(output_dir / "event_time_projection.csv"),
                fixation_display_points_csv=str(display_points_csv),
                display_export_video=display_export_video,
                display_export_error=display_export_error,
                event_run_id=artifact.get("event_run_id"),
                event_source_kind=artifact.get("event_source"),
                event_source_id=artifact.get("event_source_id"),
                event_projection_id=artifact.get("event_projection_id"),
                reason=(
                    str(published_post_fixation.get("reason") or "")
                    if str(published_post_fixation.get("status") or "").casefold()
                    not in {"completed", "not_requested"}
                    else "No sample passed local-transfer and tracking quality gates."
                    if valid_count == 0
                    else None
                ),
            )
        except (ImportError, ModuleNotFoundError) as exc:
            return self._result(
                request,
                status="unavailable",
                alignment_accepted=True,
                reason=f"Gaze-transfer runtime import unavailable: {exc}",
                output_dir=output_dir,
            )
        except Exception as exc:
            _LOGGER.exception(
                "Sync gaze transfer raised for recording %s (output %s)",
                request.recording_id,
                output_dir,
            )
            formatted_reason = self._format_cuda_failure_message(
                f"{type(exc).__name__}: {exc}", exc=exc
            )
            return self._result(
                request,
                status="failed",
                alignment_accepted=True,
                reason=formatted_reason or f"Gaze transfer failed: {type(exc).__name__}: {exc}",
                output_dir=output_dir,
            )
        finally:
            if pts_probe_executor is not None:
                # Failure/cancellation must not wait for an independent ffprobe
                # process. If it is already running, its existing 120-second
                # timeout bounds the worker's remaining lifetime.
                pts_probe_executor.shutdown(wait=False, cancel_futures=True)

    def get_window(
        self, request: GetSyncGazeTransferWindowRequest
    ) -> SyncGazeTransferWindowResponse:
        output_dir = self._isolated_output_dir(
            request.project_id, request.recording_id, request.output_dir
        )
        # Fail closed when a previous worker was interrupted or is still
        # running.  A partially written CSV must never make the external pane
        # look transferable; only an explicit completed checkpoint can publish
        # gaze samples to the UI.
        status_path = output_dir / "checkpoints" / "run_status.json"
        if not status_path.is_file():
            return SyncGazeTransferWindowResponse(
                project_id=request.project_id,
                recording_id=request.recording_id,
                start_frame_index=request.start_frame_index,
                end_frame_index=request.start_frame_index,
                samples=[],
            )
        try:
            run_status = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            run_status = {}
        if run_status.get("status") != "completed":
            return SyncGazeTransferWindowResponse(
                project_id=request.project_id,
                recording_id=request.recording_id,
                start_frame_index=request.start_frame_index,
                end_frame_index=request.start_frame_index,
                samples=[],
            )
        post_fixation_lineage_path = output_dir / "post_fixation_mapping_lineage.json"
        if post_fixation_lineage_path.is_file():
            post_fixation_lineage = self._read_json(post_fixation_lineage_path)
            if (
                post_fixation_lineage.get("required_for_selected_mapping_mode")
                and str(post_fixation_lineage.get("status") or "").casefold() != "completed"
            ):
                return SyncGazeTransferWindowResponse(
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    start_frame_index=request.start_frame_index,
                    end_frame_index=request.start_frame_index,
                    samples=[],
                )
        csv_path = output_dir / "gaze_transfer_results.csv"
        window_start = int(request.start_frame_index)
        window_end = window_start + max(0, int(request.frame_count))
        anchor_margin = 3
        anchor_start = max(0, window_start - anchor_margin)
        anchor_end = window_end + anchor_margin
        anchor_rows: list[dict[str, Any]] = []
        rows: list[SyncGazeTransferSampleDTO] = []
        end_frame = window_start
        if csv_path.is_file():
            row_index = _ResultRowIndex.for_path(csv_path)
            if row_index is not None:
                raw_source = row_index.rows_between(anchor_start, anchor_end)
            else:
                handle = csv_path.open("r", encoding="utf-8", newline="")
                raw_source = csv.DictReader(handle)
            try:
                for raw_item in raw_source:
                    raw = dict(raw_item)
                    action_frame = self._int(raw.get("action_frame"))
                    if action_frame is None:
                        continue
                    if anchor_start <= action_frame < anchor_end:
                        anchor_rows.append(raw)
                    if not window_start <= action_frame < window_end:
                        continue
                    scene_frame = self._int(raw.get("scene_frame"))
                    if scene_frame is None:
                        continue
                    end_frame = max(end_frame, action_frame + 1)
                    gaze_x = self._float(raw.get("action_gaze_x"))
                    gaze_y = self._float(raw.get("action_gaze_y"))
                    raw_gaze_valid = (
                        self._bool(raw.get("gaze_valid"))
                        if "gaze_valid" in raw
                        else self._bool(raw.get("valid"))
                    )
                    candidate_available = (
                        self._bool(raw.get("candidate_available"))
                        if "candidate_available" in raw
                        else gaze_x is not None and gaze_y is not None
                    )
                    raw_event_type = str(raw.get("event_type") or "").strip().casefold()
                    event_type = (
                        raw_event_type
                        if raw_event_type in {"fixation", "saccade", "blink", "unknown"}
                        else "fixation"
                        if not raw_event_type
                        else "unknown"
                    )
                    rows.append(
                        SyncGazeTransferSampleDTO(
                            event_type=event_type,
                            scene_frame_index=scene_frame,
                            action_frame_index=action_frame,
                            scene_time_us=self._sec_to_us(raw.get("scene_time_sec")),
                            action_time_us=self._sec_to_us(raw.get("action_time_sec")),
                            gaze_x=gaze_x,
                            gaze_y=gaze_y,
                            gaze_valid=raw_gaze_valid,
                            candidate_available=candidate_available,
                            mapping_valid=(
                                self._bool(raw.get("valid")) if "valid" in raw else None
                            ),
                            method=(raw.get("transfer_source") or "invalid"),
                            match_confidence=self._float(raw.get("match_confidence")),
                            track_confidence=self._float(raw.get("track_confidence")),
                            mapping_confidence=self._float(raw.get("mapping_confidence")),
                            confidence_level=(raw.get("confidence_level") or "UNAVAILABLE"),
                            manual_review_required=self._bool(raw.get("manual_review_required")),
                            evidence_backed=self._bool(raw.get("evidence_backed")),
                            mapping_reason=(raw.get("mapping_reason") or None),
                            rejection_reason=(
                                raw.get("mapping_reason")
                                or raw.get("frame_quality_reason")
                                or raw.get("tracking_rejection_reason")
                                or raw.get("keyframe_rejection_reason")
                                or None
                            ),
                            sample_id=self._int(raw.get("sample_id")),
                            event_id=raw.get("event_id") or None,
                            transfer_fixation_id=(raw.get("transfer_fixation_id") or raw.get("fixation_id") or None),
                        )
                    )
            finally:
                if row_index is None:
                    handle.close()

        frame_sync_rows: list[dict[str, Any]] = []
        primary_map_path = output_dir / "frame_sync_map.csv"
        if primary_map_path.is_file():
            snapshot_relation_path = output_dir / "frame_sync_relations.csv"
            snapshot_metadata_path = output_dir / "frame_sync_map_metadata.json"
            selected_map = load_frame_sync_map(
                primary_map_path,
                relation_path=(snapshot_relation_path if snapshot_relation_path.is_file() else None),
                metadata_path=(snapshot_metadata_path if snapshot_metadata_path.is_file() else None),
            )
            if selected_map.relation_rows:
                frame_sync_rows = [dict(row) for row in selected_map.relation_rows]
            else:
                frame_sync_rows = self._read_csv_rows(primary_map_path)
        fixation_rows = self._read_csv_rows(output_dir / "fixation_transfer.csv")
        event_rows = self._read_csv_rows(output_dir / "event_time_projection.csv")
        action_pts_by_frame = self._run_action_pts_by_frame(output_dir)
        synthetic_rows: tuple[dict[str, Any], ...] = ()
        if frame_sync_rows and action_pts_by_frame:
            synthetic_rows = derive_fixation_display_points(
                anchor_rows,
                fixation_rows,
                event_rows,
                frame_sync_rows,
                action_pts_by_frame,
                start_frame_index=window_start,
                frame_count=max(0, int(request.frame_count)),
            )
        for synthetic in synthetic_rows:
            action_frame = int(synthetic["action_frame_index"])
            end_frame = max(end_frame, action_frame + 1)
            rows.append(
                SyncGazeTransferSampleDTO(
                    scene_frame_index=None,
                    action_frame_index=action_frame,
                    scene_time_us=None,
                    action_time_us=None,
                    display_time_us=int(synthetic["timestamp_us"]),
                    gaze_x=float(synthetic["action_gaze_x"]),
                    gaze_y=float(synthetic["action_gaze_y"]),
                    gaze_valid=bool(synthetic.get("gaze_valid", True)),
                    candidate_available=bool(synthetic.get("candidate_available", True)),
                    mapping_valid=(
                        bool(synthetic.get("mapping_valid"))
                        if synthetic.get("mapping_valid") is not None
                        else None
                    ),
                    method=str(synthetic["display_method"]),
                    confidence_level=str(synthetic.get("confidence_level") or "DISPLAY_ONLY"),
                    manual_review_required=bool(synthetic.get("manual_review_required", False)),
                    evidence_backed=bool(synthetic.get("evidence_backed", False)),
                    mapping_reason=(synthetic.get("mapping_reason") or None),
                    sample_id=None,
                    event_id=str(synthetic["event_id"]),
                    transfer_fixation_id=str(synthetic["transfer_fixation_id"]),
                    is_synthetic=True,
                    display_only=True,
                    exclude_from_statistics=True,
                    source_sample_ids=list(synthetic["source_sample_ids"]),
                    display_method=str(synthetic["display_method"]),
                )
            )
        for sample in rows:
            if sample.display_time_us is None:
                sample.display_time_us = action_pts_by_frame.get(sample.action_frame_index)
        rows.sort(
            key=lambda sample: (
                sample.action_frame_index,
                sample.sample_id if sample.sample_id is not None else 2**63 - 1,
            )
        )
        return SyncGazeTransferWindowResponse(
            project_id=request.project_id,
            recording_id=request.recording_id,
            start_frame_index=request.start_frame_index,
            end_frame_index=end_frame,
            samples=rows,
        )

    @staticmethod
    def _read_csv_rows(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        try:
            with path.open("r", encoding="utf-8", newline="") as stream:
                return [dict(row) for row in csv.DictReader(stream)]
        except OSError:
            return []

    def _run_action_pts_by_frame(self, output_dir: Path) -> dict[int, int]:
        snapshot = self._read_json(output_dir / "source_video_snapshot.json")
        action = snapshot.get("action") if isinstance(snapshot.get("action"), dict) else {}
        raw_path = str(action.get("path") or "").strip()
        video_path = Path(raw_path) if raw_path else None
        if video_path is None or not video_path.is_file():
            return {}
        try:
            stat = video_path.stat()
        except OSError:
            return {}
        expected_hash = str(action.get("sha256") or "").strip().casefold()
        cache_key = (str(video_path.resolve()), int(stat.st_mtime_ns), int(stat.st_size), expected_hash)
        with self._display_pts_cache_lock:
            cached = self._display_pts_cache.get(cache_key)
            if cached is not None:
                return dict(cached)
            from headgaze_v01.application.analysis_source_service import (
                AnalysisSourceService,
                _sha256,
            )

            if expected_hash and _sha256(video_path).casefold() != expected_hash:
                self._display_pts_cache[cache_key] = {}
                return {}
            mapping = AnalysisSourceService._probe_action_pts_by_frame(video_path)
            self._display_pts_cache[cache_key] = dict(mapping)
            if len(self._display_pts_cache) > 8:
                self._display_pts_cache.pop(next(iter(self._display_pts_cache)))
            return mapping

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _alignment_accepted(alignment) -> bool:
        try:
            alpha = float(alignment.action_time_per_scene_time)
            beta = float(alignment.action_time_at_scene_zero_sec)
        except (TypeError, ValueError):
            return False
        return alignment.status == "ok" and math.isfinite(alpha) and alpha > 0 and math.isfinite(beta)

    def _isolated_output_dir(
        self, project_id: str, recording_id: str, output_dir: str
    ) -> Path:
        self._store.prepare_project_derived_runs(project_id)
        path = Path(output_dir).expanduser().resolve()
        recording_root = self._store.project_derived_runs_recording_dir(
            project_id, recording_id
        ).resolve()
        try:
            path.relative_to(recording_root)
        except ValueError as exc:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Gaze-transfer output must be inside this project's recording derived-runs directory.",
            ) from exc
        return path

    def _runtime_preflight(
        self,
        model_root: str | None,
        *,
        enable_cotracker: bool = True,
        device: str = "auto",
        weight_overrides: Optional[Mapping[str, str]] = None,
    ) -> tuple[Path, list[str]]:
        missing: list[str] = []
        torch_mod: Any = None
        required_imports = (
            ("cv2", "opencv-python"),
            ("numpy", "numpy"),
            ("pandas", "pandas"),
            ("torch", "torch"),
            ("torchvision", "torchvision"),
            ("PIL", "Pillow"),
            ("scipy", "scipy"),
            # MASt3R/DUSt3R import these submodules from the bundled third-party
            # tree, which packagers cannot see; check them here so a missing one
            # is reported before the run instead of during model loading.
            ("scipy.sparse", "scipy"),
            ("scipy.spatial", "scipy"),
            ("scipy.spatial.distance", "scipy"),
            ("scipy.spatial.transform", "scipy"),
            ("scipy.cluster.hierarchy", "scipy"),
            ("tqdm", "tqdm"),
            ("packaging", "packaging"),
            ("huggingface_hub", "huggingface-hub"),
            ("roma", "roma"),
            ("einops", "einops"),
        )
        for module_name, distribution_name in required_imports:
            try:
                imported = __import__(module_name)
                if module_name == "torch":
                    torch_mod = imported
            except Exception as exc:
                missing.append(
                    f"Required Sync model dependency '{distribution_name}' "
                    f"(import '{module_name}') is unavailable ({exc}); install or repair "
                    f"'{distribution_name}' in the Python environment running HMET, then restart and retry."
                )
        root = self._resolve_model_root(model_root)
        # Verified settings links win over the bundled package layout; a moved
        # file reports the linked path instead of silently falling back.
        overrides = dict(weight_overrides or {})
        linked_mast3r = str(overrides.get(ASSET_KEY_MAST3R, "") or "").strip()
        mast3r_weights = (
            Path(linked_mast3r).expanduser().resolve()
            if linked_mast3r
            else root / "mast3r" / "MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth"
        )
        linked_cotracker = str(overrides.get(ASSET_KEY_COTRACKER, "") or "").strip()
        cotracker_weights = (
            Path(linked_cotracker).expanduser().resolve()
            if linked_cotracker
            else root / "co-tracker" / "checkpoints" / "scaled_offline.pth"
        )
        required_mast3r_sources = (
            root / "mast3r" / "mast3r" / "model.py",
            root / "mast3r" / "mast3r" / "cloud_opt" / "sparse_ga.py",
            root / "mast3r" / "dust3r" / "dust3r" / "utils" / "image.py",
            root / "mast3r" / "dust3r" / "croco" / "models" / "croco.py",
        )
        for source in required_mast3r_sources:
            if not source.is_file():
                missing.append(f"MASt3R source module missing: {source}")
        if not mast3r_weights.is_file():
            missing.append(f"MASt3R checkpoint missing: {mast3r_weights}")
        if enable_cotracker:
            cotracker_source = root / "co-tracker" / "cotracker" / "models" / "build_cotracker.py"
            if not cotracker_source.is_file():
                missing.append(f"CoTracker source module missing: {cotracker_source}")
            if not cotracker_weights.is_file():
                missing.append(f"CoTracker checkpoint missing: {cotracker_weights}")
        if not missing and torch_mod is not None:
            requested_device = str(device or "auto").strip().lower()
            cuda_api = getattr(torch_mod, "cuda", None)
            has_cuda = bool(
                cuda_api is not None
                and callable(getattr(cuda_api, "is_available", None))
                and cuda_api.is_available()
            )
            resolved_device = (
                ("cuda" if has_cuda else "cpu")
                if requested_device == "auto"
                else requested_device
            )
            if resolved_device.startswith("cuda"):
                snapshot = probe_cuda_memory(
                    resolved_device,
                    requested_device=requested_device,
                    torch_module=torch_mod,
                )
                if snapshot.available:
                    workload = build_sync_cuda_workload(
                        requested_device=requested_device,
                        resolved_device=resolved_device,
                        enable_cotracker=enable_cotracker,
                    )
                    plan = build_cuda_memory_plan(snapshot, workload)
                    if not plan.can_initialize_required:
                        missing.append(
                            f"[CUDA_VRAM_INSUFFICIENT] {plan.reason_message} "
                            "Close other GPU tasks, pause video preview, or switch device to CPU and retry."
                        )
        return root, missing

    @classmethod
    def _extract_pipeline_failure_reason(cls, output_dir: Path) -> str | None:
        candidates: list[str] = []
        status_path = output_dir / "checkpoints" / "run_status.json"
        if status_path.is_file():
            try:
                status_payload = json.loads(status_path.read_text(encoding="utf-8"))
                err_text = str(status_payload.get("error") or "").strip()
                if err_text:
                    candidates.append(err_text)
            except Exception:
                pass
        error_log_path = output_dir / "logs" / "error_log.csv"
        if error_log_path.is_file():
            try:
                with error_log_path.open("r", encoding="utf-8", newline="") as handle:
                    for row in csv.DictReader(handle):
                        msg = str(row.get("message") or "").strip()
                        if msg:
                            candidates.append(msg)
            except Exception:
                pass
        for message in candidates:
            normalized = message.casefold()
            if (
                message.startswith("FrameSyncMapError:")
                or "frame_sync_map" in normalized
                or "rerun motion-dtw" in normalized
            ):
                return message
            formatted = cls._format_cuda_failure_message(message)
            if formatted is not None:
                return formatted
        # Any other failure: show the first recorded error (usually the cause) instead
        # of only a pointer to the log, so a failure on another computer can be read
        # from the message the user sees.
        if candidates:
            first = " ".join(candidates[0].split())
            if len(first) > 600:
                first = first[:600] + "…"
            return f"Gaze transfer failed: {first} (details: {error_log_path})"
        return None

    @staticmethod
    def _format_cuda_failure_message(
        message: str,
        *,
        exc: BaseException | None = None,
    ) -> str | None:
        structured_codes = (
            "CUDA_VRAM_INSUFFICIENT",
            "MAST3R_INIT_CUDA_OOM",
            "MAST3R_MATCH_CUDA_OOM",
        )
        matched_code = next((code for code in structured_codes if code in message), None)
        if matched_code is None and (
            is_cuda_oom(exc) if exc is not None else is_cuda_oom(RuntimeError(message))
        ):
            matched_code = "CUDA_OOM"
        if matched_code is None:
            return None
        prefix = "" if matched_code in message else f"[{matched_code}] "
        suggestion = (
            "Close other GPU tasks, pause video preview, or switch device to CPU and retry."
        )
        if suggestion in message:
            return f"{prefix}{message}"
        return f"{prefix}{message}. {suggestion}"

    @classmethod
    def _resolve_model_root(cls, model_root: str | None) -> Path:
        """Resolve explicit assets first, then user overrides, HMET_ASSET_ROOT, bundle & source."""
        if model_root and str(model_root).strip():
            return Path(model_root).expanduser().resolve()

        from headgaze_v01.application.asset_paths import sync_mapping_root

        override_or_asset_root = sync_mapping_root()
        if override_or_asset_root.is_dir():
            return override_or_asset_root

        software_root = Path(__file__).resolve().parents[3]
        source_root = software_root / "materials" / "sync_mapping"
        bundle_root = getattr(sys, "_MEIPASS", None)
        candidates = (
            (Path(bundle_root) / "materials" / "sync_mapping", source_root)
            if bundle_root
            else (source_root,)
        )
        for candidate in candidates:
            if candidate.is_dir():
                return candidate.resolve()
        return override_or_asset_root

    @classmethod
    def _pipeline_script_path(cls) -> Path:
        """Resolve the dynamic pipeline from a bundle or the Software source tree."""
        bundle_root = getattr(sys, "_MEIPASS", None)
        candidates = []
        if bundle_root:
            candidates.append(
                Path(bundle_root)
                / "headgaze_v01"
                / "application"
                / "gaze_transfer_pipeline.py"
            )
        candidates.append(Path(__file__).resolve().with_name("gaze_transfer_pipeline.py"))
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        return candidates[0].resolve()

    @classmethod
    def _load_pipeline(cls):
        script_path = cls._pipeline_script_path()
        if not script_path.is_file():
            raise ModuleNotFoundError(f"Software gaze-transfer pipeline not found: {script_path}")
        module_name = cls.PIPELINE_MODULE_NAME
        existing = sys.modules.get(module_name)
        if existing is not None:
            return existing
        spec = importlib.util.spec_from_file_location(module_name, script_path)
        if spec is None or spec.loader is None:
            raise ModuleNotFoundError(f"unable to load Software gaze-transfer pipeline: {script_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _result(
        request: RunSyncGazeTransferRequest,
        *,
        status: str,
        alignment_accepted: bool,
        reason: str | None,
        output_dir: Path | None = None,
        result_csv: Path | None = None,
        external_gaze_available: bool = False,
        valid_sample_count: int = 0,
        total_sample_count: int = 0,
        transfer_run_id: str | None = None,
        source_id: str | None = None,
        alignment_id: str | None = None,
        source_ready: bool = False,
        manifest_path: str | None = None,
        fixation_transfer_csv: str | None = None,
        event_time_projection_csv: str | None = None,
        event_run_id: str | None = None,
        event_source_kind: str | None = None,
        event_source_id: str | None = None,
        event_projection_id: str | None = None,
        fixation_display_points_csv: str | None = None,
        display_export_video: str | None = None,
        display_export_error: str | None = None,
    ) -> SyncGazeTransferResultDTO:
        if status in {"failed", "unavailable"}:
            # One line per failed run in the app logs, with where the run's own
            # processing_log.csv / error_log.csv are kept (failed runs are not deleted).
            _LOGGER.log(
                logging.ERROR if status == "failed" else logging.WARNING,
                "Sync gaze transfer %s for recording %s: %s | run folder: %s",
                status,
                getattr(request, "recording_id", ""),
                reason,
                output_dir,
            )
        diagnostics = getattr(request.alignment, "diagnostic_files", {}) or {}
        frame_map_declared = isinstance(diagnostics, dict) and "frame_sync_map" in diagnostics
        temporal_map_provenance = (
            "frame_sync_map_exact_scene_frame_lookup"
            if frame_map_declared and status == "completed"
            else "declared_frame_sync_map_not_consumed"
            if frame_map_declared
            else "accepted_motion_dtw_affine"
        )
        mapping_algorithm = GazeTransferService._mapping_algorithm(
            request.mapping_mode, request.mapping_phase
        )
        return SyncGazeTransferResultDTO(
            project_id=request.project_id,
            recording_id=request.recording_id,
            status=status,
            alignment_accepted=alignment_accepted,
            external_gaze_available=external_gaze_available,
            method=request.method,
            model_version=(
                "software/src/headgaze_v01/application/gaze_transfer_pipeline.py; "
                f"{mapping_algorithm}"
            ),
            valid_sample_count=valid_sample_count,
            total_sample_count=total_sample_count,
            output_dir=str(output_dir) if output_dir else None,
            result_csv=str(result_csv) if result_csv else None,
            transfer_run_id=transfer_run_id,
            source_id=source_id,
            alignment_id=alignment_id,
            source_ready=source_ready,
            manifest_path=manifest_path,
            fixation_transfer_csv=fixation_transfer_csv,
            event_time_projection_csv=event_time_projection_csv,
            fixation_display_points_csv=fixation_display_points_csv,
            display_export_video=display_export_video,
            display_export_error=display_export_error,
            event_run_id=event_run_id,
            event_source_kind=event_source_kind,
            event_source_id=event_source_id,
            event_projection_id=event_projection_id,
            unavailable_reason=reason,
            provenance=(
                "raw_source_read_only=true; isolated_derived_output=true; "
                f"temporal_map={temporal_map_provenance}; "
                f"mapping_mode={request.mapping_mode}; "
                f"spatial_model={mapping_algorithm}; "
                + (
                    "tracking=paired_keyframe_lk_controls"
                    if request.mapping_mode == "keyframe_mast3r"
                    else "tracking=paired_cross_fixation_keyframe_lk_controls_origin_age_1s_control_hull_propagation_budget_2"
                    if request.mapping_mode == "cross_fixation_keyframe_mast3r"
                    else
                    "tracking=paired_visual_control_points"
                    if request.mapping_mode == "visual_control_cotracker"
                    else "tracking=legacy_anchor_centred_trajectory"
                    if request.mapping_mode == "legacy_anchor_tracking"
                    else "tracking=disabled"
                )
            ),
            notes=(
                ([reason] if reason else [])
                + ([f"Display overlay export failed: {display_export_error}"] if display_export_error else [])
            ),
        )

    @staticmethod
    def _event_source_selection(
        request: RunSyncGazeTransferRequest,
    ) -> tuple[str, str | None]:
        """Normalize the explicit event-source selection without discovery."""
        kind = str(request.event_source_kind or "").strip()
        if kind == "local_event_run":
            kind = "event_run"
        if not kind:
            # Compatibility for direct API callers from before the selector:
            # no local ID means the canonical vendor-native event source.
            kind = "event_run" if request.event_run_id else "vendor_native_fallback"
        if kind == "event_run":
            return kind, request.event_source_id or request.event_run_id
        if kind == "vendor_native_fallback":
            return kind, request.event_source_id or "vendor_native"
        return kind, request.event_source_id

    @staticmethod
    def _mapping_algorithm(mapping_mode: str, mapping_phase: str) -> str:
        phase = str(mapping_phase)
        return {
            "samplewise_mast3r": f"fixation-samplewise-v1-{phase}",
            "keyframe_mast3r": f"fixation-keyframe-mast3r-v1-{phase}",
            "cross_fixation_keyframe_mast3r": f"fixation-cross-keyframe-mast3r-v1-{phase}",
            "visual_control_cotracker": (
                f"fixation-samplewise-visual-control-cotracker-v1-{phase}"
            ),
            "legacy_anchor_tracking": f"fixation-centric-v2-{phase}",
        }[str(mapping_mode)]

    @staticmethod
    def _find_transfer_videos(recording_path: Path) -> tuple[Path, Path]:
        def find(names: tuple[str, ...]) -> Path | None:
            for parent in (recording_path / "source", recording_path):
                for name in names:
                    candidate = parent / name
                    if candidate.is_file():
                        return candidate.resolve()
            return None

        scene = find(("sceneview.mp4", "scene_view.mp4"))
        # Shared resolver (settings batch B): the action video uses the same
        # unified basename list as every other consumer instead of the old
        # three-name subset, and honours a configured stem provider when one
        # has been installed on this service.
        stems = stems_from_provider(
            getattr(GazeTransferService, "external_video_stems_provider", None)
        )
        action = resolve_external_video(recording_path, stems)
        # Fake/unit runs may not have physical videos.  The publisher still
        # creates a truthful artifact with an empty descriptor; real runs are
        # rejected by the source catalog until an external video is present.
        return scene or Path(""), action or Path("")

    @staticmethod
    def _pin_post_fixation_manifest_input(
        manifest_path: Path,
        fixation_stage_result_path: Path,
        published_manifest_path: Path,
    ) -> str:
        """Pin poststage lineage to the immutable pre-merge fixation CSV."""
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        inputs = payload.get("inputs")
        fixation_input = inputs.get("fixation_results") if isinstance(inputs, dict) else None
        if not isinstance(fixation_input, dict):
            raise ValueError("Post-fixation manifest is missing fixation-result input lineage.")
        digest = hashlib.sha256(fixation_stage_result_path.read_bytes()).hexdigest()
        fixation_input["path"] = str(fixation_stage_result_path.resolve())
        fixation_input["sha256"] = digest
        temporary_manifest = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
        temporary_manifest.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary_manifest.replace(manifest_path)
        shutil.copyfile(manifest_path, published_manifest_path)
        return hashlib.sha256(published_manifest_path.read_bytes()).hexdigest()

    @staticmethod
    def _count_result_rows(path: Path) -> tuple[int, int]:
        valid = total = 0
        with path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                total += 1
                if GazeTransferService._bool(row.get("valid")):
                    valid += 1
        return valid, total

    @staticmethod
    def _float(value: Any) -> float | None:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        return result if math.isfinite(result) else None

    @staticmethod
    def _int(value: Any) -> int | None:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    @classmethod
    def _sec_to_us(cls, value: Any) -> int | None:
        number = cls._float(value)
        return int(round(number * 1_000_000)) if number is not None else None

    @staticmethod
    def _bool(value: Any) -> bool:
        return str(value).strip().lower() in {"1", "true", "yes", "y", "t"}
