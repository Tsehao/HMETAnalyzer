"""Versioned Page7 review edits and effective mapping snapshots.

This module is intentionally independent from the Qt/application DTO layer.
It is the single V01 boundary for the Review page's source lineage, sparse
assignment edits, and immutable child-version commits.  The legacy mapping
artifacts are normalized once per source snapshot; frame rendering can then
read a cached in-memory snapshot instead of hashing the source bundle or
decoding a full video/PNG collection for every frame.
"""

from __future__ import annotations

import copy
import csv
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
from collections.abc import Callable
from typing import Iterable, Mapping, Sequence

import pyarrow as pa
import pyarrow.parquet as pq
import numpy as np
from PIL import Image

from headgaze_v01.application.aoi.mapping_version_service import MappingVersionService
from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    EffectiveMappingSnapshot,
    FrameRangeSelection,
    MappingAssignment,
    MappingAssignmentStatus,
    MaskSource,
    MappingVersion,
    PublishedMappingPointer,
    ReviewBatch,
    ReviewBatchStatus,
    ReviewDraftStatus,
    ReviewEditDraft,
    ReviewEditType,
    ReviewFixationView,
    ReviewReference,
    ReviewSourceArtifact,
    ReviewSourceSnapshot,
)
from headgaze_v01.application.aoi.rle import decode_mask, encode_mask
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_dirs, source_aoi_path
from headgaze_v01.application.aoi.v3_review_artifacts import (
    V3ReviewArtifactError,
    read_v3_artifact_index,
    read_v3_indexed_csv,
)
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.domain.manifests import RecordingManifest, SourceFilesManifest
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.mapping_version_store import MappingVersionStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path
from headgaze_v01.infrastructure.artifact_read_cache import cached_read

_FILE_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_FILE_SHA256_LOCK = threading.RLock()
_MAX_FILE_SHA256_ENTRIES = 256


_COMPOSITE_RUN_JSON_KIND = "review_composite_run_json/v1"
_COMPOSITE_FRAME_INDEX_KIND = "review_composite_frame_index/v1"


def _load_json_document(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_composite_run_manifest(path: Path) -> object:
    """Parse a Composite run manifest once per file version (private copy per call)."""
    return copy.deepcopy(
        cached_read(
            path,
            _COMPOSITE_RUN_JSON_KIND,
            lambda: _load_json_document(path),
            size_factor=3,
        )
    )


@dataclass(frozen=True)
class _CompositeFrameObjectIndex:
    """Index over frame_objects.json that keeps the original per-frame iteration order.

    ``entries`` holds ``(frame_idx, raw objects value)`` in file order.  The raw
    value is kept so that iterating a frame reproduces the single-pass loader
    exactly, including its error behaviour for malformed ``objects`` values.
    ``positions_by_frame`` maps each frame index to its positions in ``entries``.
    """

    entries: tuple[tuple[int, object], ...]
    positions_by_frame: Mapping[int, tuple[int, ...]]


def _load_composite_frame_index(path: Path) -> tuple[str, object]:
    """Parse frame_objects.json and index it by frame.

    Read and parse failures raise, and are not cached, so the caller keeps
    returning no masks.  Index-build failures are cached as ``build_error`` and
    re-raised by the caller, matching the original single-pass loop.
    """
    frames_raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(frames_raw, list):
        return ("not_list", None)
    entries: list[tuple[int, object]] = []
    positions: dict[int, list[int]] = {}
    try:
        for frame_item in frames_raw:
            if not isinstance(frame_item, dict):
                continue
            frame_idx = int(frame_item.get("frame_idx") or 0)
            positions.setdefault(frame_idx, []).append(len(entries))
            entries.append((frame_idx, frame_item.get("objects", [])))
    except (ValueError, TypeError) as error:
        return ("build_error", error)
    return (
        "ok",
        _CompositeFrameObjectIndex(
            entries=tuple(entries),
            positions_by_frame={key: tuple(value) for key, value in positions.items()},
        ),
    )


class ReviewRevisionConflict(ValueError):
    """Raised when a draft/batch no longer targets the selected branch head."""


class ReviewRevisionValidationError(ValueError):
    """Raised when a Review source, selection, or reference is inconsistent."""


class ReviewRevisionCancelled(RuntimeError):
    """Raised when a Review batch is cancelled before its child is committed."""


@dataclass(frozen=True)
class ReviewBatchExecution:
    """Result of one recording-scoped P1 batch commit."""

    batch: ReviewBatch
    versions: tuple[MappingVersion, ...]


@dataclass(frozen=True)
class ReviewRebuildResult:
    """Complete child snapshot produced by a Review rebuild executor.

    The executor owns inference and projection of the selected frames.  The
    revision service owns staging, delta persistence, CAS commit, and version
    lifecycle, so a Review rebuild cannot accidentally publish a second or
    divergent mapping graph.
    """

    masks: tuple[AoiMaskRevision, ...]
    track_states: tuple[AoiTrackState, ...]


@dataclass(frozen=True)
class FixationReviewCommit:
    """Result of one confirmed single-fixation revision (never a publish).

    L1 is draft-only: a confirmation is staged as a fixation decision draft
    (``draft``/``pending`` status) and ``version_id`` stays empty until the
    recording-level publish (L2) turns the staged decisions into exactly one
    immutable child version.  ``duplicate`` marks an idempotent retry that
    reused an already staged draft instead of creating a second one;
    ``draft_id`` names that draft and is ``None`` when the confirmation was a
    no-op restore (nothing staged).
    """

    version_id: str
    parent_version_id: str
    fixation: ReviewFixationView
    batch_id: str = ""
    duplicate: bool = False
    draft_id: str | None = None


@dataclass(frozen=True)
class ReviewSessionSummary:
    """Recording-level Review progress for the operation settlement area.

    ``confirmed`` counts fixations whose effective decision carries a manual
    source in the reviewed head (including earlier sessions); ``unreviewed``
    is the remainder, and ``can_publish`` mirrors the publish gate exactly.
    """

    head_version_id: str | None
    published_version_id: str | None = None
    review_session_id: str | None = None
    published_at_utc: str | None = None
    total_fixations: int = 0
    confirmed_fixations: int = 0
    unreviewed_fixations: int = 0
    effective_fixations: int = 0
    pending_draft_count: int = 0
    can_publish: bool = False
    blocking_reason: str | None = None
    staged_fixation_count: int = 0


class ReviewRevisionService:
    """Build source snapshots and commit non-destructive Review revisions.

    P1 supports a recording-scoped UNASSIGN batch.  REBUILD execution is
    delegated to the V01 adapter so the same Cutie propagation backend used by
    the existing recompute path is reused without copying that pipeline here.
    """

    _DELTA_FILENAME = "review_delta.json"
    _UNASSIGNABLE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
    }
    _WITHDRAWABLE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
        # Older workers persisted these terminal attempt states directly.
        # They remain withdrawable because withdrawing an intent is safe and
        # does not touch the immutable mapping graph.
        ReviewDraftStatus.FAILED,
        ReviewDraftStatus.CANCELLED,
    }
    _RETRYABLE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
        ReviewDraftStatus.FAILED,
        ReviewDraftStatus.CANCELLED,
    }
    # An idempotency key deduplicates an intent while that intent is still
    # active.  A terminal record must not permanently prevent an operator
    # from reviewing the same AOI/fixation again, including from v0.
    _ACTIVE_DRAFT_STATUSES = {
        ReviewDraftStatus.DRAFT,
        ReviewDraftStatus.PENDING,
        ReviewDraftStatus.RUNNING,
    }
    # These are the only matching outcomes that Review may expose as an AOI
    # attribution.  ``MATCHED_LOW`` remains a reviewable, low-confidence
    # attribution; ambiguous and unmatched outcomes stay candidate metadata
    # and must never become active AOI overlays.
    _DISPLAYABLE_AOI_MATCH_STATUSES = frozenset({"MATCHED", "MATCHED_LOW"})

    def __init__(
        self,
        store: FilesystemStore,
        mapping_versions: MappingVersionService | None = None,
        analysis_source_service=None,
        aoi_library_service=None,
    ) -> None:
        self._store = store
        self._mapping_versions = mapping_versions or MappingVersionService(store)
        self._version_store = MappingVersionStore(store)
        self._analysis_source_service = analysis_source_service
        # The V01 adapter injects the project's canonical AOI library here.
        # Keeping the dependency optional preserves isolated source-artifact
        # tests and older callers; production fixation assignment drafts are
        # rejected when their target is absent from this library.
        self._aoi_library_service = aoi_library_service
        self._source_cache: dict[tuple[str, ...], ReviewSourceSnapshot] = {}
        self._effective_cache: dict[
            tuple[str, str, str, str], EffectiveMappingSnapshot
        ] = {}
        self._legacy_frame_mask_cache: dict[
            tuple[str, str, int], tuple[AoiMaskRevision, ...]
        ] = {}

    # ------------------------------------------------------------------
    # Source lineage and cache
    # ------------------------------------------------------------------
    def build_source_snapshot(
        self,
        project_id: str,
        recording_id: str,
        *,
        event_run_id: str,
        base_fixation_run_id: str,
        mapping_run_id: str,
        matching_run_ids: Sequence[str],
        original_version_id: str | None = None,
        current_version_id: str | None = None,
        expected_source_bundle_hash: str | None = None,
        analysis_source_id: str = "original_scene",
    ) -> ReviewSourceSnapshot:
        """Validate explicit legacy inputs and build one immutable source key.

        No run is selected by timestamp here.  The caller supplies the exact
        event/fixation/matching IDs discovered by the source adapter, and all
        run manifests are checked against the same project, recording, event,
        and video fingerprint.
        """

        analysis_source_id = str(analysis_source_id or "original_scene").strip() or "original_scene"
        matching_ids = tuple(dict.fromkeys(str(item).strip() for item in matching_run_ids if str(item).strip()))
        if not event_run_id.strip() or not base_fixation_run_id.strip() or not mapping_run_id.strip():
            raise ReviewRevisionValidationError("Review source requires explicit event, fixation, and mapping runs")
        if not matching_ids:
            raise ReviewRevisionValidationError("Review source requires at least one explicit matching run")
        cache_key = (
            project_id,
            recording_id,
            event_run_id,
            base_fixation_run_id,
            mapping_run_id,
            *matching_ids,
            expected_source_bundle_hash or "",
            analysis_source_id,
        )
        cached = self._source_cache.get(cache_key)
        if cached is not None:
            return cached

        recording_dir = self._recording_dir(project_id, recording_id)
        manifest_path = recording_dir / "manifest.json"
        if not manifest_path.is_file():
            raise ReviewRevisionValidationError(
                f"Recording manifest is missing for '{recording_id}'"
            )
        try:
            manifest = self._store.read_json_model(manifest_path, RecordingManifest)
        except Exception as error:
            raise ReviewRevisionValidationError(
                f"Recording manifest is unreadable for '{recording_id}'"
            ) from error
        if manifest.project_id != project_id or manifest.recording_id != recording_id:
            raise ReviewRevisionValidationError("recording manifest identity does not match the selected project")
        if manifest.import_run is None:
            raise ReviewRevisionValidationError("recording has no completed import source")
        if manifest.import_run.frame_index_base != 0:
            raise ReviewRevisionValidationError("Review source frame_index_base must be 0")

        source = None
        source_manifest_sha256 = ""
        transfer_run_id = ""
        alignment_id = ""
        event_projection_id = ""
        if analysis_source_id == "original_scene":
            source_entries = self._read_source_entries(recording_dir)
            source_bundle_hash = self._hash_source_entries(source_entries)
            if expected_source_bundle_hash and source_bundle_hash != expected_source_bundle_hash:
                raise ReviewRevisionValidationError("source bundle hash does not match the selected source")
            video_sha256 = self._source_video_hash(recording_dir, source_entries)
            dimensions = (
                int(manifest.import_run.scene_width_px or 0),
                int(manifest.import_run.scene_height_px or 0),
            )
            total_frames = int(manifest.import_run.scene_frames_total or 0)
        else:
            if self._analysis_source_service is None:
                raise ReviewRevisionValidationError(
                    "external Review source requires the AnalysisSource resolver"
                )
            try:
                source = self._analysis_source_service.resolve_source(
                    ResolveAnalysisSourceRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id=analysis_source_id,
                    )
                )
            except Exception as error:
                raise ReviewRevisionValidationError(
                    f"analysis source '{analysis_source_id}' is unavailable"
                ) from error
            if not bool(getattr(source, "available", False)) or getattr(source, "kind", None) != "synced_external":
                raise ReviewRevisionValidationError(
                    f"analysis source '{analysis_source_id}' is not a READY synced external source"
                )
            source_entries = self._external_source_entries(recording_dir, source)
            source_bundle_hash = self._hash_source_entries(source_entries)
            if expected_source_bundle_hash and source_bundle_hash != expected_source_bundle_hash:
                raise ReviewRevisionValidationError("external source bundle hash does not match the selected source")
            source_video = Path(str(getattr(source, "video_path", "") or ""))
            if not source_video.is_file():
                raise ReviewRevisionValidationError("selected external source video is missing")
            video_sha256 = str(getattr(source, "video_sha256", "") or "") or self._sha256_file(source_video)
            dimensions = (
                int(getattr(source, "width_px", 0) or 0),
                int(getattr(source, "height_px", 0) or 0),
            )
            total_frames = int(getattr(source, "total_frames", 0) or 0)
            source_manifest_sha256 = str(getattr(source, "manifest_sha256", "") or "")
            transfer_run_id = str(getattr(source, "transfer_run_id", "") or "")
            alignment_id = str(getattr(source, "alignment_id", "") or "")
            event_projection_id = str(getattr(source, "event_projection_id", "") or "")
            missing_lineage = [
                label
                for label, value in (
                    ("video fingerprint", video_sha256),
                    ("transfer run ID", transfer_run_id),
                    ("alignment ID", alignment_id),
                    ("event projection ID", event_projection_id),
                    ("source manifest fingerprint", source_manifest_sha256),
                )
                if not str(value or "").strip()
            ]
            if missing_lineage:
                raise ReviewRevisionValidationError(
                    "external Review source is missing immutable lineage: "
                    + ", ".join(missing_lineage)
                )
            source_event_run_id = str(getattr(source, "event_run_id", "") or "")
            if source_event_run_id and source_event_run_id != event_run_id:
                raise ReviewRevisionValidationError(
                    "external source event run does not match the selected Event run"
                )

        fixation_run = self._read_run_json(
            source_aoi_path(
                recording_dir,
                analysis_source_id,
                "fixation_attribution",
                base_fixation_run_id,
                "run.json",
            ),
            "fixation attribution",
        )
        self._validate_run_identity(
            fixation_run,
            project_id=project_id,
            recording_id=recording_id,
            expected_run_id=base_fixation_run_id,
            expected_status="COMPLETED",
        )
        if fixation_run.get("event_run_id") != event_run_id:
            raise ReviewRevisionValidationError("fixation run is not derived from the selected event run")
        if str(fixation_run.get("analysis_source_id") or "original_scene") != analysis_source_id:
            raise ReviewRevisionValidationError("fixation run is pinned to a different analysis source")
        self._validate_run_video_hash(fixation_run, video_sha256)
        if source is not None:
            self._validate_external_run_provenance(
                fixation_run,
                source,
                label="fixation attribution",
            )

        for matching_run_id in matching_ids:
            matching_run = self._read_run_json(
                source_aoi_path(
                    recording_dir,
                    analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "run.json",
                ),
                "AOI matching",
            )
            self._validate_run_identity(
                matching_run,
                project_id=project_id,
                recording_id=recording_id,
                expected_run_id=matching_run_id,
                expected_status="COMPLETED",
            )
            if matching_run.get("base_run_id") != base_fixation_run_id:
                raise ReviewRevisionValidationError("matching run is not derived from the selected fixation run")
            if str(matching_run.get("analysis_source_id") or "original_scene") != analysis_source_id:
                raise ReviewRevisionValidationError("matching run is pinned to a different analysis source")
            matching_event_run_id = matching_run.get("event_run_id")
            if matching_event_run_id not in (None, event_run_id):
                raise ReviewRevisionValidationError("matching run is not derived from the selected event run")
            self._validate_run_video_hash(matching_run, video_sha256)
            if source is not None:
                self._validate_external_run_provenance(
                    matching_run,
                    source,
                    label="AOI matching",
                )

        snapshot_payload = {
            "schema_version": "1.0",
            "project_id": project_id,
            "recording_id": recording_id,
            "video_sha256": video_sha256,
            "analysis_source_id": analysis_source_id,
            "analysis_source_kind": (
                str(getattr(source, "kind", "synced_external"))
                if source is not None
                else "original_scene"
            ),
            "source_status": (
                str(getattr(source, "status", "SYNC_READY"))
                if source is not None
                else "ORIGINAL_READY"
            ),
            "source_manifest_sha256": source_manifest_sha256,
            "transfer_run_id": transfer_run_id,
            "alignment_id": alignment_id,
            "event_projection_id": event_projection_id,
            "source_bundle_hash": source_bundle_hash,
            "source_bundle": [item.model_dump(mode="json") for item in source_entries],
            "video_width": dimensions[0],
            "video_height": dimensions[1],
            "total_frames": total_frames,
            "frame_index_base": 0,
            "event_run_id": event_run_id,
            "base_fixation_run_id": base_fixation_run_id,
            "mapping_run_id": mapping_run_id,
            "matching_run_ids": matching_ids,
            "original_version_id": original_version_id,
            "current_version_id": current_version_id or original_version_id,
        }
        # ``current_version_id`` describes which immutable mapping version the
        # caller is viewing; it is not part of the source identity.  Keeping it
        # in the source fingerprint makes a child version unable to replay a
        # delta created from its parent after a process restart (the same
        # source is rebuilt with a different current version).  Canonicalize
        # that view-only field to the original version so the fingerprint is
        # stable across the entire mapping lineage while retaining the full
        # version IDs in the DTO for provenance.
        fingerprint_payload = {
            **snapshot_payload,
            "current_version_id": original_version_id,
        }
        snapshot_hash = self._canonical_hash(fingerprint_payload)
        snapshot = ReviewSourceSnapshot(
            **snapshot_payload,
            snapshot_hash=snapshot_hash,
        )
        self._source_cache[cache_key] = snapshot
        return snapshot

    def build_source_snapshot_for_version(
        self,
        project_id: str,
        recording_id: str,
        version: MappingVersion,
    ) -> ReviewSourceSnapshot | None:
        """Resolve the explicit Review source lineage for one mapping version.

        The statistics and Review adapters must not independently choose the
        latest fixation or matching run.  This resolver reads the selected
        mapping run manifest, follows its declared fixation run, and delegates
        the identity/video/source-bundle checks to :meth:`build_source_snapshot`.
        A missing fixation/matching manifest returns ``None`` so legacy
        tracking-only versions can continue through their existing adapter
        path; a malformed declared source raises a validation error.
        """
        recording_dir = self._recording_dir(project_id, recording_id)
        analysis_source_id = str(
            getattr(version, "analysis_source_id", "original_scene") or "original_scene"
        ).strip() or "original_scene"
        composite_run = self._find_composite_run_manifest(
            recording_dir,
            project_id=project_id,
            recording_id=recording_id,
            mapping_run_id=version.mapping_run_id,
            analysis_source_id=analysis_source_id,
        )
        if composite_run is not None:
            return self._build_composite_source_snapshot(
                project_id,
                recording_id,
                version,
                run_path=composite_run[0],
                run_payload=composite_run[1],
            )
        v3_run = self._find_v3_run_manifest(
            recording_dir,
            project_id=project_id,
            recording_id=recording_id,
            mapping_run_id=version.mapping_run_id,
            analysis_source_id=analysis_source_id,
        )
        if v3_run is not None:
            return self._build_v3_source_snapshot(
                project_id,
                recording_id,
                version,
                run_path=v3_run[0],
                run_payload=v3_run[1],
            )
        run_path = source_aoi_path(
            recording_dir,
            analysis_source_id,
            "aoi_matching",
            version.mapping_run_id,
            "run.json",
        )
        if not run_path.is_file():
            return None
        payload = self._read_run_json(run_path, "AOI matching")
        payload_source_id = str(payload.get("analysis_source_id") or analysis_source_id).strip() or "original_scene"
        if payload_source_id != analysis_source_id:
            raise ReviewRevisionValidationError(
                "mapping version and mapping artifact are pinned to different analysis sources"
            )
        version_source_id = str(
            getattr(version, "analysis_source_id", "original_scene") or "original_scene"
        )
        if version_source_id != "original_scene" and version_source_id != analysis_source_id:
            raise ReviewRevisionValidationError(
                "mapping version and mapping run are pinned to different analysis sources"
            )
        base_run_id = str(payload.get("base_run_id") or "").strip()
        event_run_id = str(payload.get("event_run_id") or "").strip()
        if not base_run_id:
            return None
        if not event_run_id:
            base_path = source_aoi_path(
                recording_dir,
                analysis_source_id,
                "fixation_attribution",
                base_run_id,
                "run.json",
            )
            if not base_path.is_file():
                return None
            base_payload = self._read_run_json(base_path, "fixation attribution")
            event_run_id = str(base_payload.get("event_run_id") or "").strip()
        if not event_run_id:
            return None
        lineage = self._mapping_versions.get_lineage(
            project_id,
            recording_id,
            version.version_id,
        )
        original_version_id = lineage[0].version_id
        matching_run_ids = self._discover_matching_run_bundle(
            source_aoi_dirs(recording_dir, analysis_source_id),
            base_fixation_run_id=base_run_id,
            analysis_source_id=analysis_source_id,
            event_run_id=event_run_id,
            selected_run_id=version.mapping_run_id,
        )
        snapshot = self.build_source_snapshot(
            project_id,
            recording_id,
            event_run_id=event_run_id,
            base_fixation_run_id=base_run_id,
            mapping_run_id=version.mapping_run_id,
            matching_run_ids=matching_run_ids,
            original_version_id=original_version_id,
            current_version_id=version.version_id,
            analysis_source_id=analysis_source_id,
        )
        committed_hash = self._resolve_committed_snapshot_hash(
            project_id, recording_id, version, expected_bundle_hash=snapshot.source_bundle_hash
        )
        if committed_hash and committed_hash != snapshot.snapshot_hash:
            snapshot = snapshot.model_copy(update={"snapshot_hash": committed_hash})
        return snapshot

    def _resolve_committed_snapshot_hash(
        self,
        project_id: str,
        recording_id: str,
        version: MappingVersion,
        *,
        expected_bundle_hash: str = "",
    ) -> str | None:
        """Resolve the snapshot hash recorded in an existing committed version manifest.

        When older versions are deleted from the version graph, the lineage root
        moves, which recalculates a different synthetic ``snapshot_hash`` for the
        same underlying data. If this version was already committed with an
        immutable manifest, its recorded snapshot hash preserves compatibility
        with existing deltas and drafts.
        """
        if not getattr(version, "artifact_ref", None):
            return None
        try:
            manifest_path = self._mapping_versions.artifact_file(
                project_id, recording_id, version.version_id, "manifest.json"
            )
            if manifest_path.is_file():
                manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
                cand_hash = str(manifest_data.get("source_snapshot_hash") or "").strip()
                cand_bundle = str(manifest_data.get("source_bundle_hash") or "").strip()
                if cand_hash and (not expected_bundle_hash or not cand_bundle or cand_bundle == expected_bundle_hash):
                    return cand_hash
        except Exception:
            pass
        return None

    @staticmethod
    def _find_composite_run_manifest(
        recording_dir: Path,
        *,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        analysis_source_id: str,
    ) -> tuple[Path, dict[str, object]] | None:
        """Locate one exact source-pinned Composite run without selecting by recency."""
        matches: list[tuple[Path, dict[str, object]]] = []
        for aoi_dir in source_aoi_dirs(recording_dir, analysis_source_id):
            if not aoi_dir.is_dir():
                continue
            for run_path in aoi_dir.glob("cmp_*/run.json"):
                if ".incomplete" in run_path.parts:
                    continue
                try:
                    payload = _read_composite_run_manifest(run_path)
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("run_id") or "").strip() != str(mapping_run_id).strip():
                    continue
                pipeline = str(payload.get("pipeline") or "")
                if pipeline not in {"composite_aoi_mapping", "aoi_composite_v1"}:
                    continue
                if str(payload.get("run_role") or "").strip().lower() == "child":
                    continue
                matches.append((run_path, payload))
        if not matches:
            return None
        if len(matches) != 1:
            raise ReviewRevisionValidationError(
                "mapping run ID is ambiguous across Composite source namespaces"
            )
        run_path, payload = matches[0]
        if str(payload.get("project_id") or "") != project_id:
            raise ReviewRevisionValidationError("Composite run belongs to a different project")
        if str(payload.get("recording_id") or "") != recording_id:
            raise ReviewRevisionValidationError("Composite run belongs to a different recording")
        if str(payload.get("analysis_source_id") or "original_scene") != analysis_source_id:
            raise ReviewRevisionValidationError(
                "Composite mapping run is pinned to a different analysis source"
            )
        if str(payload.get("status") or "").strip().upper() != "COMPLETED":
            raise ReviewRevisionValidationError("selected Composite mapping run is not completed")
        return run_path, payload

    def _build_composite_source_snapshot(
        self,
        project_id: str,
        recording_id: str,
        version: MappingVersion,
        *,
        run_path: Path,
        run_payload: Mapping[str, object],
    ) -> ReviewSourceSnapshot:
        """Build an immutable Composite snapshot from its combined parent run bundle."""
        self._validate_run_identity(
            run_payload,
            project_id=project_id,
            recording_id=recording_id,
            expected_run_id=version.mapping_run_id,
            expected_status="COMPLETED",
        )
        analysis_source_id = str(
            getattr(version, "analysis_source_id", "original_scene") or "original_scene"
        ).strip() or "original_scene"
        payload_source_id = str(
            run_payload.get("analysis_source_id") or "original_scene"
        ).strip() or "original_scene"
        if payload_source_id != analysis_source_id:
            raise ReviewRevisionValidationError(
                "mapping version and Composite artifact are pinned to different analysis sources"
            )

        recording_dir = self._recording_dir(project_id, recording_id)
        manifest_path = recording_dir / "manifest.json"
        if not manifest_path.is_file():
            raise ReviewRevisionValidationError(
                f"Recording manifest is missing for '{recording_id}'"
            )
        try:
            recording_manifest = self._store.read_json_model(manifest_path, RecordingManifest)
        except Exception as error:
            raise ReviewRevisionValidationError(
                f"Recording manifest is unreadable for '{recording_id}'"
            ) from error
        if recording_manifest.project_id != project_id or recording_manifest.recording_id != recording_id:
            raise ReviewRevisionValidationError(
                "recording manifest identity does not match the selected project"
            )
        if recording_manifest.import_run is None or recording_manifest.import_run.frame_index_base != 0:
            raise ReviewRevisionValidationError(
                "Review source requires a completed zero-based recording import"
            )

        source = None
        source_manifest_sha256 = ""
        transfer_run_id = ""
        alignment_id = ""
        event_projection_id = ""
        if analysis_source_id == "original_scene":
            source_entries = self._read_source_entries(recording_dir)
            source_bundle_hash = self._hash_source_entries(source_entries)
            video_sha256 = self._source_video_hash(recording_dir, source_entries)
            dimensions = (
                int(recording_manifest.import_run.scene_width_px or 0),
                int(recording_manifest.import_run.scene_height_px or 0),
            )
            total_frames = int(recording_manifest.import_run.scene_frames_total or 0)
            source_kind = "original_scene"
            source_status = "ORIGINAL_READY"
        else:
            if self._analysis_source_service is None:
                raise ReviewRevisionValidationError(
                    "external Composite Review source requires the AnalysisSource resolver"
                )
            try:
                source = self._analysis_source_service.resolve_source(
                    ResolveAnalysisSourceRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id=analysis_source_id,
                    )
                )
            except Exception as error:
                raise ReviewRevisionValidationError(
                    f"analysis source '{analysis_source_id}' is unavailable"
                ) from error
            if not bool(getattr(source, "available", False)) or getattr(source, "kind", None) != "synced_external":
                raise ReviewRevisionValidationError(
                    f"analysis source '{analysis_source_id}' is not a READY synced external source"
                )
            source_entries = self._external_source_entries(recording_dir, source)
            source_bundle_hash = self._hash_source_entries(source_entries)
            source_video = Path(str(getattr(source, "video_path", "") or ""))
            if not source_video.is_file():
                raise ReviewRevisionValidationError(
                    "selected external source video is missing"
                )
            video_sha256 = str(getattr(source, "video_sha256", "") or "") or self._sha256_file(source_video)
            dimensions = (
                int(getattr(source, "width_px", 0) or 0),
                int(getattr(source, "height_px", 0) or 0),
            )
            total_frames = int(getattr(source, "total_frames", 0) or 0)
            source_manifest_sha256 = str(getattr(source, "manifest_sha256", "") or "")
            transfer_run_id = str(getattr(source, "transfer_run_id", "") or "")
            alignment_id = str(getattr(source, "alignment_id", "") or "")
            event_projection_id = str(getattr(source, "event_projection_id", "") or "")
            source_kind = str(getattr(source, "kind", "synced_external") or "synced_external")
            source_status = str(getattr(source, "status", "SYNC_READY") or "SYNC_READY")

        index_path = run_path.parent / "artifact_index.json"
        if not index_path.is_file():
            raise ReviewRevisionValidationError("composite bundle artifact index is missing")
        try:
            index_sha256 = hashlib.sha256(index_path.read_bytes()).hexdigest()
        except OSError as error:
            raise ReviewRevisionValidationError(f"composite artifact index is unreadable: {error}") from error

        cache_key = (
            project_id,
            recording_id,
            version.mapping_run_id,
            analysis_source_id,
            index_sha256,
        )
        cached = self._source_cache.get(cache_key)
        if cached is not None:
            if cached.current_version_id == version.version_id:
                return cached
            return cached.model_copy(update={"current_version_id": version.version_id})

        lineage = self._mapping_versions.get_lineage(
            project_id,
            recording_id,
            version.version_id,
        )
        original_version_id = lineage[0].version_id
        snapshot_payload = {
            "schema_version": "1.0",
            "project_id": project_id,
            "recording_id": recording_id,
            "video_sha256": video_sha256,
            "analysis_source_id": analysis_source_id,
            "analysis_source_kind": source_kind,
            "source_status": source_status,
            "source_manifest_sha256": source_manifest_sha256,
            "transfer_run_id": transfer_run_id,
            "alignment_id": alignment_id,
            "event_projection_id": event_projection_id,
            "source_bundle_hash": source_bundle_hash,
            "source_bundle": [item.model_dump(mode="json") for item in source_entries],
            "video_width": dimensions[0],
            "video_height": dimensions[1],
            "total_frames": total_frames,
            "frame_index_base": 0,
            "event_run_id": str(run_payload.get("event_run_id") or "").strip(),
            "base_fixation_run_id": "",
            "mapping_run_id": version.mapping_run_id,
            "matching_run_ids": (version.mapping_run_id,),
            "mapping_pipeline": "composite_aoi_mapping",
            "mapping_artifact_index_sha256": index_sha256,
            "original_version_id": original_version_id,
            "current_version_id": version.version_id,
        }
        fingerprint_payload = {
            **snapshot_payload,
            "current_version_id": original_version_id,
        }
        committed_hash = self._resolve_committed_snapshot_hash(
            project_id, recording_id, version, expected_bundle_hash=source_bundle_hash
        )
        snapshot = ReviewSourceSnapshot(
            **snapshot_payload,
            snapshot_hash=committed_hash or self._canonical_hash(fingerprint_payload),
        )
        cache_key = (
            project_id,
            recording_id,
            version.mapping_run_id,
            analysis_source_id,
            index_sha256,
        )
        self._source_cache[cache_key] = snapshot
        return snapshot

    @staticmethod
    def _find_v3_run_manifest(
        recording_dir: Path,
        *,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        analysis_source_id: str,
    ) -> tuple[Path, dict[str, object]] | None:
        """Locate one exact source-pinned V3 run without selecting by recency."""
        matches: list[tuple[Path, dict[str, object]]] = []
        for aoi_dir in source_aoi_dirs(recording_dir, analysis_source_id):
            if not aoi_dir.is_dir():
                continue
            for run_path in aoi_dir.glob("v3_*/run.json"):
                try:
                    payload = json.loads(run_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("run_id") or "").strip() != str(mapping_run_id).strip():
                    continue
                if str(payload.get("pipeline") or "") != "weighted_evidence_fusion_v3":
                    continue
                matches.append((run_path, payload))
        if not matches:
            return None
        if len(matches) != 1:
            raise ReviewRevisionValidationError(
                "mapping run ID is ambiguous across V3 source namespaces"
            )
        run_path, payload = matches[0]
        if str(payload.get("project_id") or "") != project_id:
            raise ReviewRevisionValidationError("V3 run belongs to a different project")
        if str(payload.get("recording_id") or "") != recording_id:
            raise ReviewRevisionValidationError("V3 run belongs to a different recording")
        if str(payload.get("analysis_source_id") or "original_scene") != analysis_source_id:
            raise ReviewRevisionValidationError(
                "V3 mapping run is pinned to a different analysis source"
            )
        if str(payload.get("status") or "").strip().upper() != "COMPLETED":
            raise ReviewRevisionValidationError("selected V3 mapping run is not completed")
        return run_path, payload

    def _build_v3_source_snapshot(
        self,
        project_id: str,
        recording_id: str,
        version: MappingVersion,
        *,
        run_path: Path,
        run_payload: Mapping[str, object],
    ) -> ReviewSourceSnapshot:
        """Build an immutable V3 snapshot from its one combined run bundle."""
        self._validate_run_identity(
            run_payload,
            project_id=project_id,
            recording_id=recording_id,
            expected_run_id=version.mapping_run_id,
            expected_status="COMPLETED",
        )
        analysis_source_id = str(
            getattr(version, "analysis_source_id", "original_scene") or "original_scene"
        ).strip() or "original_scene"
        payload_source_id = str(
            run_payload.get("analysis_source_id") or "original_scene"
        ).strip() or "original_scene"
        if payload_source_id != analysis_source_id:
            raise ReviewRevisionValidationError(
                "mapping version and V3 artifact are pinned to different analysis sources"
            )

        recording_dir = self._recording_dir(project_id, recording_id)
        manifest_path = recording_dir / "manifest.json"
        if not manifest_path.is_file():
            raise ReviewRevisionValidationError(
                f"Recording manifest is missing for '{recording_id}'"
            )
        try:
            recording_manifest = self._store.read_json_model(manifest_path, RecordingManifest)
        except Exception as error:
            raise ReviewRevisionValidationError(
                f"Recording manifest is unreadable for '{recording_id}'"
            ) from error
        if recording_manifest.project_id != project_id or recording_manifest.recording_id != recording_id:
            raise ReviewRevisionValidationError(
                "recording manifest identity does not match the selected project"
            )
        if recording_manifest.import_run is None or recording_manifest.import_run.frame_index_base != 0:
            raise ReviewRevisionValidationError(
                "Review source requires a completed zero-based recording import"
            )

        source = None
        source_manifest_sha256 = ""
        transfer_run_id = ""
        alignment_id = ""
        event_projection_id = ""
        if analysis_source_id == "original_scene":
            source_entries = self._read_source_entries(recording_dir)
            source_bundle_hash = self._hash_source_entries(source_entries)
            video_sha256 = self._source_video_hash(recording_dir, source_entries)
            dimensions = (
                int(recording_manifest.import_run.scene_width_px or 0),
                int(recording_manifest.import_run.scene_height_px or 0),
            )
            total_frames = int(recording_manifest.import_run.scene_frames_total or 0)
            source_kind = "original_scene"
            source_status = "ORIGINAL_READY"
        else:
            if self._analysis_source_service is None:
                raise ReviewRevisionValidationError(
                    "external V3 Review source requires the AnalysisSource resolver"
                )
            try:
                source = self._analysis_source_service.resolve_source(
                    ResolveAnalysisSourceRequest(
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id=analysis_source_id,
                    )
                )
            except Exception as error:
                raise ReviewRevisionValidationError(
                    f"analysis source '{analysis_source_id}' is unavailable"
                ) from error
            if not bool(getattr(source, "available", False)) or getattr(source, "kind", None) != "synced_external":
                raise ReviewRevisionValidationError(
                    f"analysis source '{analysis_source_id}' is not a READY synced external source"
                )
            source_entries = self._external_source_entries(recording_dir, source)
            source_bundle_hash = self._hash_source_entries(source_entries)
            source_video = Path(str(getattr(source, "video_path", "") or ""))
            if not source_video.is_file():
                raise ReviewRevisionValidationError(
                    "selected external source video is missing"
                )
            video_sha256 = str(getattr(source, "video_sha256", "") or "") or self._sha256_file(source_video)
            dimensions = (
                int(getattr(source, "width_px", 0) or 0),
                int(getattr(source, "height_px", 0) or 0),
            )
            total_frames = int(getattr(source, "total_frames", 0) or 0)
            source_manifest_sha256 = str(getattr(source, "manifest_sha256", "") or "")
            transfer_run_id = str(getattr(source, "transfer_run_id", "") or "")
            alignment_id = str(getattr(source, "alignment_id", "") or "")
            event_projection_id = str(getattr(source, "event_projection_id", "") or "")
            expected_provenance = {
                "analysis_source_id": analysis_source_id,
                "analysis_source_kind": str(getattr(source, "kind", "") or ""),
                "source_video_sha256": video_sha256,
                "transfer_run_id": transfer_run_id,
                "alignment_id": alignment_id,
                "event_projection_id": event_projection_id,
            }
            for field, expected in expected_provenance.items():
                if not expected or str(run_payload.get(field) or "").strip() != expected:
                    raise ReviewRevisionValidationError(
                        f"V3 mapping run provenance field '{field}' does not match the selected source"
                    )
            declared_manifest_hash = str(run_payload.get("source_manifest_sha256") or "").strip()
            if declared_manifest_hash and declared_manifest_hash != source_manifest_sha256:
                raise ReviewRevisionValidationError(
                    "V3 mapping run source manifest does not match the selected source"
                )
            pinned_video_sha = str(getattr(version, "source_video_sha256", "") or "").strip()
            if pinned_video_sha and pinned_video_sha != video_sha256:
                raise ReviewRevisionValidationError(
                    "mapping version and V3 video fingerprints do not match"
                )
            source_kind = str(getattr(source, "kind", "synced_external") or "synced_external")
            source_status = str(getattr(source, "status", "SYNC_READY") or "SYNC_READY")

        self._validate_run_video_hash(run_payload, video_sha256)
        try:
            index_payload, index_sha256 = read_v3_artifact_index(
                run_path.parent,
                expected_run_id=version.mapping_run_id,
            )
            cache_key = (
                project_id,
                recording_id,
                version.mapping_run_id,
                analysis_source_id,
                index_sha256,
            )
            cached = self._source_cache.get(cache_key)
            if cached is not None:
                if cached.current_version_id == version.version_id:
                    return cached
                return cached.model_copy(update={"current_version_id": version.version_id})

            # Validate both source tables before the source can enter Review.
            attributions = read_v3_indexed_csv(
                run_path.parent,
                "fixation_attributions.csv",
                index_payload=index_payload,
                expected_run_id=version.mapping_run_id,
            )
            matches = read_v3_indexed_csv(
                run_path.parent,
                "fixation_aoi_matches.csv",
                index_payload=index_payload,
                expected_run_id=version.mapping_run_id,
            )
        except V3ReviewArtifactError as error:
            raise ReviewRevisionValidationError(str(error)) from error
        if not attributions or len(attributions) != len(matches):
            raise ReviewRevisionValidationError(
                "V3 fixation attribution and matching tables are empty or inconsistent"
            )

        lineage = self._mapping_versions.get_lineage(
            project_id,
            recording_id,
            version.version_id,
        )
        original_version_id = lineage[0].version_id
        snapshot_payload = {
            "schema_version": "1.0",
            "project_id": project_id,
            "recording_id": recording_id,
            "video_sha256": video_sha256,
            "analysis_source_id": analysis_source_id,
            "analysis_source_kind": source_kind,
            "source_status": source_status,
            "source_manifest_sha256": source_manifest_sha256,
            "transfer_run_id": transfer_run_id,
            "alignment_id": alignment_id,
            "event_projection_id": event_projection_id,
            "source_bundle_hash": source_bundle_hash,
            "source_bundle": [item.model_dump(mode="json") for item in source_entries],
            "video_width": dimensions[0],
            "video_height": dimensions[1],
            "total_frames": total_frames,
            "frame_index_base": 0,
            # The V3 writer does not persist a separate event-run identity.
            "event_run_id": str(run_payload.get("event_run_id") or "").strip(),
            "base_fixation_run_id": "",
            "mapping_run_id": version.mapping_run_id,
            "matching_run_ids": (version.mapping_run_id,),
            "mapping_pipeline": "weighted_evidence_fusion_v3",
            "mapping_artifact_index_sha256": index_sha256,
            "original_version_id": original_version_id,
            "current_version_id": version.version_id,
        }
        fingerprint_payload = {
            **snapshot_payload,
            "current_version_id": original_version_id,
        }
        committed_hash = self._resolve_committed_snapshot_hash(
            project_id, recording_id, version, expected_bundle_hash=source_bundle_hash
        )
        snapshot = ReviewSourceSnapshot(
            **snapshot_payload,
            snapshot_hash=committed_hash or self._canonical_hash(fingerprint_payload),
        )
        cache_key = (
            project_id,
            recording_id,
            version.mapping_run_id,
            analysis_source_id,
            index_sha256,
        )
        self._source_cache[cache_key] = snapshot
        return snapshot

    @staticmethod
    def _discover_matching_run_bundle(
        aoi_dirs: Path | Sequence[Path],
        *,
        base_fixation_run_id: str,
        analysis_source_id: str,
        event_run_id: str,
        selected_run_id: str,
    ) -> tuple[str, ...]:
        """Return every completed AOI continuation for one source lineage.

        A mapping version points at one continuation run for historical API
        compatibility, but an AOI review view is recording/source scoped: the
        base fixation run and all of its same-source AOI continuations form
        one immutable mapping bundle.  Keep selection deterministic and never
        cross a source, fixation, or event lineage boundary.
        """
        roots = (aoi_dirs,) if isinstance(aoi_dirs, Path) else tuple(aoi_dirs)
        candidates: list[tuple[str, str, str]] = []
        for aoi_dir in roots:
            matching_root = aoi_dir / "aoi_matching"
            if not matching_root.is_dir():
                continue
            for run_path in sorted(matching_root.glob("*/run.json")):
                try:
                    payload = json.loads(run_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                run_id = str(payload.get("run_id") or run_path.parent.name).strip()
                if not run_id or str(payload.get("status") or "").upper() != "COMPLETED":
                    continue
                if str(payload.get("base_run_id") or "").strip() != base_fixation_run_id:
                    continue
                payload_source_id = (
                    str(payload.get("analysis_source_id") or "original_scene").strip()
                    or "original_scene"
                )
                if payload_source_id != analysis_source_id:
                    continue
                declared_event_run_id = str(payload.get("event_run_id") or "").strip()
                if declared_event_run_id and declared_event_run_id != event_run_id:
                    continue
                aoi_id = str(payload.get("aoi_id") or "").strip()
                created_at = str(
                    payload.get("created_at_utc")
                    or payload.get("completed_at_utc")
                    or ""
                )
                candidates.append((aoi_id, created_at, run_id))

        run_ids = {item[2] for item in candidates}
        # The selected run was already validated by the caller.  Retain it
        # even when a legacy manifest omits optional lineage fields and is
        # therefore not discoverable by the sibling scan.
        run_ids.add(str(selected_run_id).strip())
        return tuple(
            sorted(
                run_ids,
                key=lambda run_id: next(
                    (
                        (aoi_id, created_at, candidate_run_id)
                        for aoi_id, created_at, candidate_run_id in candidates
                        if candidate_run_id == run_id
                    ),
                    ("", "", run_id),
                ),
            )
        )

    def invalidate_effective_cache(
        self,
        project_id: str,
        recording_id: str,
        *,
        version_id: str | None = None,
        source_hash: str | None = None,
    ) -> None:
        """Precisely invalidate resolved versions affected by a publication."""

        keys_to_remove = [
            key
            for key in self._effective_cache
            if key[0] == project_id
            and key[1] == recording_id
            and (version_id is None or key[2] == version_id)
            and (source_hash is None or key[3] == source_hash)
        ]
        for key in keys_to_remove:
            self._effective_cache.pop(key, None)

    def get_effective_snapshot(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> EffectiveMappingSnapshot:
        """Resolve one version lineage once and cache it for frame rendering."""

        selected_version_id = version_id or source.current_version_id or source.original_version_id
        if not selected_version_id:
            raise ReviewRevisionValidationError("Review source has no selected mapping version")
        cache_key = (
            source.project_id,
            source.recording_id,
            selected_version_id,
            source.snapshot_hash or source.source_bundle_hash,
        )
        cached = self._effective_cache.get(cache_key)
        if cached is not None:
            return cached

        selected = self._mapping_versions.get_version(
            source.project_id,
            source.recording_id,
            selected_version_id,
        )
        if selected.mapping_run_id != source.mapping_run_id:
            raise ReviewRevisionValidationError("mapping version belongs to a different mapping run")
        lineage = self._mapping_versions.get_lineage(
            source.project_id,
            source.recording_id,
            selected.version_id,
        )
        if source.mapping_pipeline == "composite_aoi_mapping":
            masks, track_states = [], []
            assignments, fixations = self._load_composite_assignments(source)
        elif source.mapping_pipeline == "weighted_evidence_fusion_v3":
            # V3 publishes a combined, fixation-scoped result table and has
            # no tracking parquet parent.  Never borrow flat/legacy masks.
            masks, track_states = [], []
            assignments, fixations = self._load_v3_assignments(source)
        else:
            masks, track_states = self._load_parent_artifacts(source, lineage[0])
            assignments, fixations = self._load_legacy_assignments(source)
        # Fixation-attribution mapping predates the tracking Parquet format.
        # Its persisted PNG masks stay at their immutable source location and
        # are decoded lazily by ``get_frame_masks``.  Loading every PNG at
        # first playback can take seconds and would reintroduce video stutter.
        for version in lineage[1:]:
            masks, track_states, assignments = self._apply_version_delta(
                source,
                version,
                masks,
                track_states,
                assignments,
                fixations=fixations,
            )
        snapshot_payload = {
            "source": source.model_dump(mode="json"),
            "version_id": selected.version_id,
            "mapping_run_id": selected.mapping_run_id,
            "masks": [item.model_dump(mode="json") for item in masks],
            "track_states": [item.model_dump(mode="json") for item in track_states],
            "assignments": [item.model_dump(mode="json") for item in assignments],
            "fixations": [item.model_dump(mode="json") for item in fixations],
            "published_for_statistics": selected.approved_for_statistics,
        }
        resolved = EffectiveMappingSnapshot(
            **{key: value for key, value in snapshot_payload.items() if key != "source"},
            source=source,
            snapshot_hash=self._canonical_hash(snapshot_payload),
        )
        self._effective_cache[cache_key] = resolved
        return resolved

    def get_fixations(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> tuple[ReviewFixationView, ...]:
        """Return the complete fixation index for one immutable source.

        Page7 uses this instead of inferring fixation membership from a
        paginated gaze batch.  The result is version-aware because each
        fixation carries the effective assignment rows for that version.

        On top of the resolved lineage, this view overlays the recording's
        staged fixation decision drafts (draft/pending) whose
        ``parent_version_id`` equals the resolved version, in draft creation
        order with the newest decision per fixation winning.  This is what
        makes a staged (not yet published) L1 confirmation immediately
        visible in the swim lane while the version graph itself stays
        untouched.  Viewing any other version keeps that version's pure
        lineage.
        """
        resolved = self._resolve_fixations(source, version_id=version_id)
        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        staged = [
            draft
            for draft in self._staged_fixation_decision_drafts(source)
            if draft.parent_version_id == snapshot.version_id
        ]
        if not staged:
            return resolved
        # Draft creation order decides which decision wins per fixation.
        staged.sort(key=lambda draft: (draft.created_at_utc, draft.draft_id))
        decisions: dict[str, ReviewEditDraft] = {}
        for draft in staged:
            decisions[str(draft.fixation_id or "").strip()] = draft
        result: list[ReviewFixationView] = []
        for fixation in resolved:
            draft = decisions.get(fixation.fixation_id)
            if draft is None:
                result.append(fixation)
                continue
            operation = str(getattr(draft.operation, "value", draft.operation) or "")
            automatic_aoi = fixation.automatic_aoi_id
            if operation == ReviewEditType.ASSIGN_FIXATION_AOI.value:
                effective_decision = "MANUAL_AOI"
                effective_aoi = str(draft.target_aoi_id or "").strip() or None
                decision_source = "MANUAL"
            elif operation == ReviewEditType.UNASSIGN_FIXATION_AOI.value:
                effective_decision = "MANUAL_UNASSIGNED"
                effective_aoi = None
                decision_source = "MANUAL"
            elif operation == ReviewEditType.MARK_NON_FIXATION.value:
                effective_decision = "NON_FIXATION"
                effective_aoi = None
                decision_source = "MANUAL"
            else:
                effective_decision = "AUTO"
                effective_aoi = automatic_aoi
                decision_source = (
                    "AUTO_COMPOSITE" if source.mapping_pipeline == "composite_aoi_mapping" else "AUTO_V3"
                )
            result.append(
                fixation.model_copy(
                    update={
                        "effective_decision": effective_decision,
                        "effective_aoi_id": effective_aoi,
                        "decision_source": decision_source,
                    }
                )
            )
        return tuple(result)

    def _resolve_fixations(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> tuple[ReviewFixationView, ...]:
        """Build the pure version-lineage fixation view (no staged overlay)."""
        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        assignments_by_fixation: dict[str, list[MappingAssignment]] = {}
        for assignment in snapshot.assignments:
            if assignment.fixation_id:
                assignments_by_fixation.setdefault(assignment.fixation_id, []).append(assignment)
        result: list[ReviewFixationView] = []
        for fixation in snapshot.fixations:
            assignments = tuple(
                assignments_by_fixation.get(fixation.fixation_id, fixation.assignments)
            )
            # V3 rows can intentionally have no selected candidate object.
            # Keep only real object IDs in the legacy object list while using
            # fixation_id as the stable edit key.
            object_ids = tuple(
                dict.fromkeys(
                    item.object_id
                    for item in assignments
                    if str(item.object_id or "").strip()
                )
            )
            manual_non_fixation = any(
                item.assignment_status is MappingAssignmentStatus.MANUAL_NON_FIXATION
                for item in assignments
            )
            # A fixation-level clear keeps the fixation but removes its AOI
            # attribution.  Without this branch such a row matched neither the
            # manual arms nor AUTO and silently fell back to the automatic AOI.
            manual_unassigned = any(
                item.assignment_status is MappingAssignmentStatus.MANUAL_UNASSIGNED
                for item in assignments
            )
            manual_aoi = next(
                (
                    str(item.aoi_id).strip()
                    for item in assignments
                    if item.assignment_status is MappingAssignmentStatus.MANUAL
                    and str(item.aoi_id or "").strip()
                ),
                None,
            )
            automatic_aoi = fixation.automatic_aoi_id
            if automatic_aoi is None:
                automatic_aoi = next(
                    (
                        str(item.aoi_id).strip()
                        for item in fixation.assignments
                        if item.assignment_status is MappingAssignmentStatus.AUTO
                        and str(item.aoi_id or "").strip()
                    ),
                    None,
                )
            automatic_status = fixation.automatic_status or next(
                (
                    item.assignment_status.value
                    for item in fixation.assignments
                    if item.assignment_status is MappingAssignmentStatus.AUTO
                ),
                "AUTO",
            )
            if manual_non_fixation:
                effective_decision = "NON_FIXATION"
                effective_aoi = None
                decision_source = "MANUAL"
            elif manual_unassigned:
                effective_decision = "MANUAL_UNASSIGNED"
                effective_aoi = None
                decision_source = "MANUAL"
            elif manual_aoi is not None:
                effective_decision = "MANUAL_AOI"
                effective_aoi = manual_aoi
                decision_source = "MANUAL"
            else:
                effective_decision = "AUTO"
                effective_aoi = automatic_aoi
                decision_source = (
                    "AUTO_COMPOSITE" if source.mapping_pipeline == "composite_aoi_mapping" else "AUTO_V3"
                )
            result.append(
                fixation.model_copy(
                    update={
                        "object_ids": object_ids or fixation.object_ids,
                        "assignments": assignments,
                        "automatic_aoi_id": automatic_aoi,
                        "automatic_status": automatic_status,
                        "effective_decision": effective_decision,
                        "effective_aoi_id": effective_aoi,
                        "decision_source": decision_source,
                        "decision_version_id": snapshot.version_id,
                    }
                )
            )
        return tuple(result)

    def get_frame_masks(
        self,
        source: ReviewSourceSnapshot,
        frame_index: int,
        *,
        version_id: str | None = None,
    ) -> tuple[AoiMaskRevision, ...]:
        """Return only the current frame's already-resolved mask rows."""

        frame = int(frame_index)
        if frame < 0 or (source.total_frames and frame >= source.total_frames):
            raise ReviewRevisionValidationError("frame is outside the selected source")
        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        assignments = {
            (item.object_id, item.frame_index): item
            for item in snapshot.assignments
        }
        masks = snapshot.masks
        if not masks:
            cache_key = (source.snapshot_hash or source.source_bundle_hash, snapshot.version_id, frame)
            cached = self._legacy_frame_mask_cache.get(cache_key)
            if cached is None:
                if source.mapping_pipeline == "composite_aoi_mapping":
                    cached = tuple(
                        self._load_composite_frame_masks(
                            source,
                            snapshot.fixations,
                            snapshot.assignments,
                            frames={frame},
                        )
                    )
                else:
                    cached = tuple(
                        self._load_legacy_masks(
                            source,
                            snapshot.fixations,
                            snapshot.assignments,
                            frames={frame},
                        )
                    )
                self._legacy_frame_mask_cache[cache_key] = cached
            masks = cached
        return tuple(
            item
            for item in masks
            if item.frame_idx == frame
            and item.is_active
            # Base fixation masks deliberately remain after an UNASSIGN.
            and (
                item.aoi_id == "__fixation__"
                or (
                    (assignment := assignments.get((item.object_id or "", frame))) is not None
                    and assignment.aoi_id == item.aoi_id
                    and assignment.assignment_status is not MappingAssignmentStatus.MANUAL_UNASSIGNED
                )
            )
        )

    def materialize_effective_masks(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> tuple[AoiMaskRevision, ...]:
        """Materialize the full effective mask table for a batch executor.

        Frame playback intentionally remains lazy.  A rebuild commit needs a
        complete child artifact, however, so legacy PNG masks are expanded
        only at that explicit batch boundary.
        """

        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        if snapshot.masks:
            return snapshot.masks
        if source.mapping_pipeline == "composite_aoi_mapping":
            return tuple(
                self._load_composite_frame_masks(
                    source,
                    snapshot.fixations,
                    snapshot.assignments,
                )
            )
        return tuple(
            self._load_legacy_masks(
                source,
                snapshot.fixations,
                snapshot.assignments,
            )
        )

    # ------------------------------------------------------------------
    # Draft/reference contracts
    # ------------------------------------------------------------------
    def create_unassign_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        object_id: str,
        selection: FrameRangeSelection,
        source_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewEditDraft:
        self._validate_parent(source, branch_id, parent_version_id)
        selection = self._normalize_selection(source, selection)
        effective = self.get_effective_snapshot(source, version_id=parent_version_id)
        object_assignments = [
            item for item in effective.assignments if item.object_id == object_id
        ]
        if not object_assignments:
            raise ReviewRevisionValidationError("selected object is not present in the mapping snapshot")
        if not any(selection.contains(item.frame_index) for item in object_assignments):
            raise ReviewRevisionValidationError("selected frame ranges do not contain the selected object")
        known_aoi_ids = {item.aoi_id for item in object_assignments if item.aoi_id}
        if source_aoi_id is not None and source_aoi_id not in known_aoi_ids:
            raise ReviewRevisionValidationError("source AOI does not match the selected object")
        return self._save_draft(
            ReviewEditDraft(
                draft_id=f"REVIEW_DRAFT_{new_ulid()}",
                operation=ReviewEditType.UNASSIGN,
                project_id=source.project_id,
                recording_id=source.recording_id,
                mapping_run_id=source.mapping_run_id,
                branch_id=branch_id,
                parent_version_id=parent_version_id,
                object_id=object_id,
                source_aoi_id=source_aoi_id or next(iter(known_aoi_ids), None),
                fixation_ids=selection.fixation_ids,
                selection=selection,
                reason=reason,
                operator=operator,
                idempotency_key=str(idempotency_key or "").strip(),
            )
        )

    def create_rebuild_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        object_id: str,
        target_aoi_id: str,
        selection: FrameRangeSelection,
        reference: ReviewReference,
        source_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewEditDraft:
        self._validate_parent(source, branch_id, parent_version_id)
        selection = self._normalize_selection(source, selection)
        self._validate_reference(source, target_aoi_id, selection, reference)
        return self._save_draft(
            ReviewEditDraft(
                draft_id=f"REVIEW_DRAFT_{new_ulid()}",
                operation=ReviewEditType.REBUILD,
                project_id=source.project_id,
                recording_id=source.recording_id,
                mapping_run_id=source.mapping_run_id,
                branch_id=branch_id,
                parent_version_id=parent_version_id,
                object_id=object_id,
                source_aoi_id=source_aoi_id,
                target_aoi_id=target_aoi_id,
                fixation_ids=selection.fixation_ids,
                selection=selection,
                reference=reference,
                reason=reason,
                operator=operator,
                idempotency_key=str(idempotency_key or "").strip(),
            )
        )

    def create_fixation_decision_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        fixation_id: str,
        operation: ReviewEditType,
        target_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewEditDraft:
        """Persist one fixation-keyed decision without running inference.

        A draft owns exactly one stable fixation identity and its complete
        inclusive range.  The automatic V3 result is copied into the draft
        manifest so RESTORE_AUTO_DECISION remains deterministic even after a
        previous child version applied a manual decision.
        """
        if operation not in {
            ReviewEditType.ASSIGN_FIXATION_AOI,
            ReviewEditType.UNASSIGN_FIXATION_AOI,
            ReviewEditType.MARK_NON_FIXATION,
            ReviewEditType.RESTORE_AUTO_DECISION,
        }:
            raise ReviewRevisionValidationError(
                "unsupported fixation decision operation"
            )
        fixation_id = str(fixation_id or "").strip()
        if not fixation_id:
            raise ReviewRevisionValidationError("fixation_id is required")
        if operation is ReviewEditType.ASSIGN_FIXATION_AOI and not str(
            target_aoi_id or ""
        ).strip():
            raise ReviewRevisionValidationError("fixation AOI assignment requires target AOI")
        if (
            operation is ReviewEditType.UNASSIGN_FIXATION_AOI
            and str(target_aoi_id or "").strip()
        ):
            # Clearing attribution is not an assignment: accepting a target
            # here would silently turn the two operations into one.
            raise ReviewRevisionValidationError(
                "fixation AOI clear cannot carry a target AOI"
            )
        if operation is ReviewEditType.ASSIGN_FIXATION_AOI:
            self._validate_fixation_target_aoi(
                source.project_id,
                str(target_aoi_id).strip(),
            )
        self._validate_parent(source, branch_id, parent_version_id)
        fixations = self.get_fixations(source, version_id=parent_version_id)
        fixation = next(
            (item for item in fixations if item.fixation_id == fixation_id),
            None,
        )
        if fixation is None:
            raise ReviewRevisionValidationError(
                "fixation_id does not belong to the selected source/version"
            )
        selection = self._normalize_selection(
            source,
            FrameRangeSelection(
                ranges=((fixation.start_frame, fixation.end_frame),),
                fixation_ids=(fixation.fixation_id,),
                event_run_id=source.event_run_id,
                source_fingerprint=source.snapshot_hash,
                total_frames=source.total_frames,
            ),
        )
        automatic_aoi = fixation.automatic_aoi_id
        if automatic_aoi is None:
            automatic_aoi = next(
                (
                    str(item.aoi_id).strip()
                    for item in fixation.assignments
                    if item.assignment_status is MappingAssignmentStatus.AUTO
                    and str(item.aoi_id or "").strip()
                ),
                None,
            )
        automatic_status = fixation.automatic_status or next(
            (
                item.assignment_status.value
                for item in fixation.assignments
                if item.assignment_status is MappingAssignmentStatus.AUTO
            ),
            "AUTO",
        )
        return self._save_draft(
            ReviewEditDraft(
                draft_id=f"REVIEW_DRAFT_{new_ulid()}",
                operation=operation,
                project_id=source.project_id,
                recording_id=source.recording_id,
                mapping_run_id=source.mapping_run_id,
                branch_id=branch_id,
                parent_version_id=parent_version_id,
                fixation_id=fixation.fixation_id,
                object_id="",
                source_aoi_id=fixation.effective_aoi_id,
                target_aoi_id=(
                    str(target_aoi_id).strip()
                    if target_aoi_id is not None and str(target_aoi_id).strip()
                    else None
                ),
                automatic_aoi_id=automatic_aoi,
                automatic_status=automatic_status,
                fixation_ids=(fixation.fixation_id,),
                selection=selection,
                reason=reason,
                operator=operator,
                idempotency_key=str(idempotency_key or "").strip(),
            )
        )

    def _validate_fixation_target_aoi(self, project_id: str, target_aoi_id: str) -> None:
        """Require a fixation assignment target from the current AOI library."""
        library = self._aoi_library_service
        if library is None:
            # Older isolated callers do not have the library port.  The V01
            # adapter always injects it, so only that production boundary
            # makes the current-library check enforceable.
            return
        try:
            known_ids = {
                str(getattr(item, "aoi_id", "") or "").strip()
                for item in library.list_aois(project_id)
            }
        except Exception as error:
            raise ReviewRevisionValidationError(
                "the current AOI library is unavailable"
            ) from error
        if target_aoi_id not in known_ids:
            raise ReviewRevisionValidationError(
                f"target AOI '{target_aoi_id}' is not present in the current AOI library"
            )

    def list_drafts(
        self,
        project_id: str,
        recording_id: str,
        *,
        statuses: set[ReviewDraftStatus] | None = None,
    ) -> list[ReviewEditDraft]:
        status_values = {item.value for item in statuses} if statuses else None
        return self._version_store.list_review_drafts(
            project_id,
            recording_id,
            statuses=status_values,
        )

    def get_draft(self, project_id: str, recording_id: str, draft_id: str) -> ReviewEditDraft:
        draft = self._version_store.get_review_draft(project_id, recording_id, draft_id)
        if draft is None:
            raise ReviewRevisionValidationError(f"review draft '{draft_id}' was not found")
        return draft

    def get_batch(self, project_id: str, recording_id: str, batch_id: str) -> ReviewBatch:
        """Read one persisted Review batch without creating any directories."""
        return self._find_batch(project_id, recording_id, batch_id)

    def save_reference(
        self,
        source: ReviewSourceSnapshot,
        *,
        target_aoi_id: str,
        source_frame_index: int,
        mask_rle: str,
        frame_width: int,
        frame_height: int,
        source_method: str = "SAM2",
        model_name: str = "SAM2",
        model_version: str = "",
        checkpoint: str = "",
        prompt_points: Sequence[tuple[float, float]] = (),
        point_labels: Sequence[int] = (),
        scope_recording_ids: Sequence[str] = (),
    ) -> ReviewReference:
        """Persist an accepted Review-only SAM reference with source lineage.

        The reference is deliberately stored below ``derived/aoi/review`` and
        never passed through AOI Library's canonical-reference writer.  It is
        therefore safe to use for a later REBUILD draft without changing the
        project definition or the immutable automatic mapping.
        """
        target = str(target_aoi_id or "").strip()
        if not target:
            raise ReviewRevisionValidationError("accepted Review reference requires a target AOI")
        frame = int(source_frame_index)
        width = int(frame_width)
        height = int(frame_height)
        if frame < 0 or (source.total_frames and frame >= source.total_frames):
            raise ReviewRevisionValidationError("reference frame is outside the selected source")
        if width <= 0 or height <= 0:
            raise ReviewRevisionValidationError("reference frame dimensions must be positive")
        mask_text = str(mask_rle or "").strip()
        if not mask_text:
            raise ReviewRevisionValidationError("accepted Review reference requires a non-empty mask")
        try:
            decoded = decode_mask(mask_text)
        except (TypeError, ValueError, OverflowError) as error:
            raise ReviewRevisionValidationError("accepted Review reference has an invalid mask") from error
        if decoded.shape != (height, width) or not np.any(decoded > 0):
            raise ReviewRevisionValidationError("accepted Review reference mask dimensions or content are invalid")
        points = tuple((float(x), float(y)) for x, y in prompt_points)
        labels = tuple(int(label) for label in point_labels)
        if len(points) != len(labels):
            raise ReviewRevisionValidationError("reference prompt points and labels must have the same length")
        scope = tuple(dict.fromkeys(str(item).strip() for item in scope_recording_ids if str(item).strip()))
        if scope and source.recording_id not in scope:
            raise ReviewRevisionValidationError("reference scope excludes the selected recording")
        reference = ReviewReference(
            reference_id=f"REVIEW_REF_{new_ulid()}",
            target_aoi_id=target,
            source_project_id=source.project_id,
            source_recording_id=source.recording_id,
            source_frame_index=frame,
            source_video_sha256=source.video_sha256,
            frame_width=width,
            frame_height=height,
            mask_rle=mask_text,
            mask_sha256=hashlib.sha256(mask_text.encode("utf-8")).hexdigest(),
            source_method=str(source_method or "SAM2"),
            model_name=str(model_name or "SAM2"),
            model_version=str(model_version or ""),
            checkpoint=str(checkpoint or ""),
            prompt_points=points,
            point_labels=labels,
            scope_recording_ids=scope,
        )
        reference_path = (
            self._recording_dir(source.project_id, source.recording_id)
            / "derived"
            / "aoi"
            / "review"
            / "references"
            / f"{reference.reference_id}.json"
        )
        self._store.write_json_atomic(reference_path, reference)
        return reference

    def load_reference(
        self,
        project_id: str,
        recording_id: str,
        reference_id: str,
    ) -> ReviewReference:
        """Load one persisted accepted reference without guessing a source."""
        normalized = str(reference_id or "").strip()
        if not normalized or "/" in normalized or "\\" in normalized or ".." in normalized:
            raise ReviewRevisionValidationError("reference ID is invalid")
        path = (
            self._recording_dir(project_id, recording_id)
            / "derived"
            / "aoi"
            / "review"
            / "references"
            / f"{normalized}.json"
        )
        try:
            return self._store.read_json_model(path, ReviewReference)
        except Exception as error:
            raise ReviewRevisionValidationError(
                f"accepted Review reference '{normalized}' was not found"
            ) from error

    def withdraw_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewEditDraft:
        draft = self.get_draft(project_id, recording_id, draft_id)
        if draft.status not in self._WITHDRAWABLE_DRAFT_STATUSES:
            raise ReviewRevisionConflict(
                "only draft, pending, failed, or cancelled edits can be withdrawn"
            )
        updated = draft.model_copy(
            update={"status": ReviewDraftStatus.WITHDRAWN, "updated_at_utc": self._now()}
        )
        return self._version_store.save_review_draft(project_id, recording_id, updated)

    def retry_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewEditDraft:
        """Make a failed/cancelled Review intent executable again.

        Retry only changes the draft lifecycle metadata.  It never creates a
        version, moves an artifact, or changes the batch's frozen parent; the
        next batch execution still performs the normal CAS check.
        """
        draft = self.get_draft(project_id, recording_id, draft_id)
        if draft.status not in self._RETRYABLE_DRAFT_STATUSES:
            raise ReviewRevisionConflict(
                "only draft, pending, failed, or cancelled edits can be retried"
            )
        updated = draft.model_copy(
            update={
                "status": ReviewDraftStatus.PENDING,
                "error_message": None,
                "updated_at_utc": self._now(),
            }
        )
        return self._version_store.save_review_draft(project_id, recording_id, updated)

    def recover_interrupted_batches(
        self,
        project_id: str,
        *,
        recording_id: str | None = None,
    ) -> tuple[ReviewBatch, ...]:
        """Recover Review batches left running by a process restart.

        A batch is marked ``running`` before model work begins.  If the
        process exits after the child version is committed but before the
        batch index is updated, blindly returning the drafts to ``pending``
        would run inference a second time.  Recovery first looks for the
        deterministic per-recording commit idempotency key in the mapping
        graph, marks those items complete, and only returns the remaining
        items to the pending queue.

        The recording manifest is the eligibility boundary.  This keeps
        recovery read-only with respect to ghost/reserved directories and
        avoids recreating review indexes for paths that are not real project
        recordings.
        """
        valid_recordings = set(self._recording_ids_for_project(project_id))
        if not valid_recordings:
            return ()

        recovered: list[ReviewBatch] = []
        for batch in self._version_store.list_review_batches(project_id):
            if batch.status is not ReviewBatchStatus.RUNNING:
                continue
            batch_recordings = tuple(
                recording
                for recording in sorted(batch.recording_parent_versions)
                if recording in valid_recordings
            )
            # A malformed/legacy project-level index must not be partially
            # recovered: doing so could mark the valid subset complete while
            # silently ignoring a recording that is not a real project
            # recording.  Leave the batch untouched for an explicit repair.
            if len(batch_recordings) != len(batch.recording_parent_versions):
                continue
            if recording_id is not None and str(recording_id) not in batch_recordings:
                continue
            if not batch_recordings:
                continue

            committed_version_ids = dict(batch.committed_version_ids)
            item_statuses = dict(batch.item_statuses)
            errors = dict(batch.errors)
            changed = False
            committed_recordings: set[str] = set()

            for current_recording_id in batch_recordings:
                parent_version_id = batch.recording_parent_versions[current_recording_id]
                commit_key = self._review_commit_idempotency_key(batch, current_recording_id)
                version = next(
                    (
                        candidate
                        for candidate in self._version_store.list_versions(
                            project_id,
                            current_recording_id,
                        )
                        if candidate.idempotency_key == commit_key
                        and candidate.parent_version_id == parent_version_id
                    ),
                    None,
                )
                existing_version_id = committed_version_ids.get(current_recording_id)
                if version is None and existing_version_id:
                    existing = self._mapping_versions.get_version(
                        project_id,
                        current_recording_id,
                        existing_version_id,
                    )
                    if (
                        existing is not None
                        and existing.idempotency_key == commit_key
                        and existing.parent_version_id == parent_version_id
                    ):
                        version = existing
                if version is not None:
                    committed_recordings.add(current_recording_id)
                    if committed_version_ids.get(current_recording_id) != version.version_id:
                        committed_version_ids[current_recording_id] = version.version_id
                        changed = True
                    for draft in self.list_drafts(project_id, current_recording_id):
                        if draft.draft_id not in batch.draft_ids:
                            continue
                        if (
                            draft.status is not ReviewDraftStatus.COMPLETED
                            or draft.committed_version_id != version.version_id
                        ):
                            self._version_store.save_review_draft(
                                project_id,
                                current_recording_id,
                                draft.model_copy(
                                    update={
                                        "status": ReviewDraftStatus.COMPLETED,
                                        "committed_version_id": version.version_id,
                                        "error_message": None,
                                        "updated_at_utc": self._now(),
                                    }
                                ),
                            )
                            changed = True
                        item_statuses[draft.draft_id] = ReviewDraftStatus.COMPLETED.value
                else:
                    interruption_message = (
                        "Review batch was interrupted by a process restart; retry is available."
                    )
                    errors[current_recording_id] = interruption_message
                    for draft in self.list_drafts(project_id, current_recording_id):
                        if draft.draft_id not in batch.draft_ids:
                            continue
                        if draft.status is ReviewDraftStatus.RUNNING:
                            self._version_store.save_review_draft(
                                project_id,
                                current_recording_id,
                                draft.model_copy(
                                    update={
                                        "status": ReviewDraftStatus.PENDING,
                                        "error_message": interruption_message,
                                        "updated_at_utc": self._now(),
                                    }
                                ),
                            )
                            changed = True
                            item_statuses[draft.draft_id] = ReviewDraftStatus.PENDING.value
                        elif draft.status in self._UNASSIGNABLE_DRAFT_STATUSES:
                            item_statuses[draft.draft_id] = draft.status.value

            if committed_recordings == set(batch_recordings):
                recovered_status = ReviewBatchStatus.COMPLETED
            else:
                recovered_status = ReviewBatchStatus.INTERRUPTED
            if batch.status is not recovered_status:
                changed = True
            updated = batch.model_copy(
                update={
                    "status": recovered_status,
                    "updated_at_utc": self._now(),
                    "item_statuses": item_statuses,
                    "committed_version_ids": committed_version_ids,
                    "errors": errors,
                }
            )
            if changed:
                # Use a manifest-backed recording as the compatibility index
                # target; never persist a recovery update beneath a ghost path.
                primary_recording_id = batch_recordings[0]
                recovered.append(
                    self._version_store.save_review_batch(
                        project_id,
                        primary_recording_id,
                        updated,
                    )
                )
        return tuple(recovered)

    # ------------------------------------------------------------------
    # Batch persistence and P1 execution
    # ------------------------------------------------------------------
    def create_batch(
        self,
        project_id: str,
        draft_ids: Sequence[str],
        *,
        publish_for_statistics: bool = True,
        idempotency_key: str | None = None,
    ) -> ReviewBatch:
        unique_ids = tuple(dict.fromkeys(str(item).strip() for item in draft_ids if str(item).strip()))
        if not unique_ids:
            raise ReviewRevisionValidationError("review batch requires at least one draft")
        drafts: list[ReviewEditDraft] = []
        for draft_id in unique_ids:
            matches = [
                draft
                for recording_id in self._recording_ids_for_project(project_id)
                for draft in self.list_drafts(project_id, recording_id)
                if draft.draft_id == draft_id
            ]
            if len(matches) != 1:
                raise ReviewRevisionValidationError(f"review draft '{draft_id}' was not found in the project")
            drafts.append(matches[0])
        recording_ids = {draft.recording_id for draft in drafts}
        # Keep the batch boundary defensive even if a legacy/corrupted draft
        # bypassed the normal Pydantic construction path.  A REBUILD without
        # its immutable accepted reference is not executable and must never be
        # frozen into a batch that could later run as if it were a valid edit.
        invalid_rebuilds = [
            draft.draft_id
            for draft in drafts
            if str(
                getattr(draft.operation, "value", draft.operation) or ""
            ).strip().upper() == ReviewEditType.REBUILD.value
            and (draft.reference is None or not str(draft.target_aoi_id or "").strip())
        ]
        if invalid_rebuilds:
            raise ReviewRevisionValidationError(
                "REBUILD draft(s) require an accepted reference and target AOI: "
                + ", ".join(invalid_rebuilds)
            )
        if any(draft.status not in self._UNASSIGNABLE_DRAFT_STATUSES for draft in drafts):
            raise ReviewRevisionConflict("batch contains a draft that is not pending")
        parent_version_ids_by_recording: dict[str, set[str]] = {}
        for draft in drafts:
            parent_version_ids_by_recording.setdefault(draft.recording_id, set()).add(
                draft.parent_version_id
            )
        conflicting_recordings = sorted(
            recording_id
            for recording_id, parent_ids in parent_version_ids_by_recording.items()
            if len(parent_ids) > 1
        )
        if conflicting_recordings:
            raise ReviewRevisionConflict(
                "review batch cannot combine drafts from different parent versions for "
                + ", ".join(conflicting_recordings)
            )
        parent_versions = {
            recording_id: next(iter(parent_ids))
            for recording_id, parent_ids in parent_version_ids_by_recording.items()
        }
        primary_recording_id = sorted(recording_ids)[0]
        key = str(idempotency_key or "").strip()
        if key:
            existing = self._version_store.find_review_batch_by_idempotency_key(
                project_id,
                primary_recording_id,
                key,
            )
            if existing is not None:
                return existing
        batch = ReviewBatch(
            batch_id=f"REVIEW_BATCH_{new_ulid()}",
            project_id=project_id,
            draft_ids=unique_ids,
            recording_parent_versions=parent_versions,
            publish_for_statistics=publish_for_statistics,
            idempotency_key=key,
            item_statuses={draft.draft_id: draft.status.value for draft in drafts},
        )
        # The project index is authoritative for a cross-recording batch;
        # save_review_batch also keeps the primary recording compatibility
        # index populated for older callers.
        return self._version_store.save_review_batch(project_id, primary_recording_id, batch)

    def execute_batch(
        self,
        project_id: str,
        batch_id: str,
        *,
        source: ReviewSourceSnapshot,
        created_by: str | None = None,
        rebuild_executor: Callable[
            [ReviewSourceSnapshot, EffectiveMappingSnapshot, Sequence[ReviewEditDraft]],
            ReviewRebuildResult,
        ] | None = None,
        progress: Callable[[float, int, int, int, ReviewEditDraft], None] | None = None,
        cancellation: object | None = None,
    ) -> ReviewBatchExecution:
        """Execute one recording-scoped batch into an immutable child version.

        ``rebuild_executor`` is deliberately an application boundary: it can
        run model inference, but it cannot commit or mutate the version graph.
        """

        recording_id = source.recording_id
        batch = self._find_batch(project_id, recording_id, batch_id)
        if batch.status is ReviewBatchStatus.COMPLETED:
            version_id = batch.committed_version_ids.get(recording_id)
            return ReviewBatchExecution(
                batch=batch,
                versions=tuple(
                    (
                        self._mapping_versions.get_version(
                            project_id,
                            recording_id,
                            version_id,
                        ),
                    )
                    if version_id
                    else ()
                ),
            )
        if batch.project_id != project_id:
            raise ReviewRevisionValidationError("batch belongs to a different project")
        if recording_id not in batch.recording_parent_versions:
            raise ReviewRevisionValidationError("batch/source recording mismatch")
        # A cross-recording batch is executed once per recording.  A retry for
        # an already committed item is idempotent and must not rerun Cutie or
        # create a second child version.
        committed_version_id = batch.committed_version_ids.get(recording_id)
        if committed_version_id:
            return ReviewBatchExecution(
                batch=batch,
                versions=(
                    self._mapping_versions.get_version(
                        project_id,
                        recording_id,
                        committed_version_id,
                    ),
                ),
            )
        parent_version_id = batch.recording_parent_versions[recording_id]
        current_drafts = {
            draft.draft_id: draft
            for draft in self.list_drafts(project_id, recording_id)
        }
        drafts = [
            current_drafts[draft_id]
            for draft_id in batch.draft_ids
            if draft_id in current_drafts
        ]
        if not drafts:
            raise ReviewRevisionValidationError("batch drafts do not match the source recording")
        branch_ids = {draft.branch_id for draft in drafts}
        if len(branch_ids) != 1:
            raise ReviewRevisionValidationError("P1 batch drafts must target one branch")
        if any(draft.parent_version_id != parent_version_id for draft in drafts):
            raise ReviewRevisionConflict("batch drafts do not share the frozen parent version")
        self._validate_parent(source, next(iter(branch_ids)), parent_version_id)
        if any(
            draft.operation is ReviewEditType.REBUILD
            for draft in drafts
        ) and rebuild_executor is None:
            raise ReviewRevisionValidationError(
                "REBUILD batch requires an available Review propagation executor"
            )
        if any(draft.status not in self._UNASSIGNABLE_DRAFT_STATUSES for draft in drafts):
            raise ReviewRevisionConflict("batch contains a draft that is not executable")

        self._check_cancelled(cancellation)

        running = batch.model_copy(
            update={
                "status": ReviewBatchStatus.RUNNING,
                "updated_at_utc": self._now(),
                "item_statuses": {
                    **batch.item_statuses,
                    **{draft.draft_id: ReviewDraftStatus.RUNNING.value for draft in drafts},
                },
            }
        )
        self._version_store.save_review_batch(project_id, recording_id, running)
        for draft in drafts:
            self._version_store.save_review_draft(
                project_id,
                recording_id,
                draft.model_copy(update={"status": ReviewDraftStatus.RUNNING, "updated_at_utc": self._now()}),
            )

        staging_path = self._store.staging_job_path(
            project_id,
            f"aoi_review_{batch.batch_id}_{recording_id}",
        )
        try:
            if any(draft.operation is ReviewEditType.REBUILD for draft in drafts):
                parent = self.get_effective_snapshot(source, version_id=parent_version_id)
                rebuild_result = rebuild_executor(source, parent, drafts)
                if not isinstance(rebuild_result, ReviewRebuildResult):
                    raise TypeError(
                        "Review rebuild executor must return ReviewRebuildResult"
                    )
                self._write_review_stage(
                    source,
                    parent_version_id,
                    drafts,
                    staging_path,
                    batch,
                    masks=rebuild_result.masks,
                    track_states=rebuild_result.track_states,
                )
            else:
                if progress is not None:
                    for draft in drafts:
                        progress(
                            1.0,
                            draft.selection.ranges[-1][1],
                            draft.selection.ranges[0][0],
                            draft.selection.ranges[-1][1],
                            draft,
                        )
                self._write_unassign_stage(
                    source,
                    parent_version_id,
                    drafts,
                    staging_path,
                    batch,
                )
            # Cancellation is honoured up to the commit boundary.  Once the
            # version service returns, the child and branch head are durable
            # and must never be relabelled as cancelled.
            self._check_cancelled(cancellation)
            version = self._mapping_versions.commit_recomputed_version(
                project_id,
                recording_id,
                drafts[0].branch_id,
                parent_version_id,
                staging_path,
                created_by=created_by,
                idempotency_key=self._review_commit_idempotency_key(batch, recording_id),
                source_bundle_hash=source.source_bundle_hash,
                operation_manifest_ref=self._DELTA_FILENAME,
                analysis_source_id=source.analysis_source_id,
                analysis_source_kind=source.analysis_source_kind,
                source_video_sha256=source.video_sha256,
                transfer_run_id=source.transfer_run_id or None,
                alignment_id=source.alignment_id or None,
                event_projection_id=source.event_projection_id or None,
            )
            # Once commit_recomputed_version returns, the child artifact and
            # branch head are durable. A cancellation arriving at that point
            # must not relabel a successfully committed version as cancelled.
        except Exception as error:
            if isinstance(error, ReviewRevisionCancelled) or self._cancel_requested(cancellation):
                cancelled_batch = running.model_copy(
                    update={
                        "status": ReviewBatchStatus.CANCELLED,
                        "updated_at_utc": self._now(),
                        "errors": {**running.errors, recording_id: str(error)},
                        "item_statuses": {
                            **running.item_statuses,
                            **{
                                draft.draft_id: ReviewDraftStatus.CANCELLED.value
                                for draft in drafts
                            },
                        },
                    }
                )
                self._version_store.save_review_batch(project_id, recording_id, cancelled_batch)
                for draft in drafts:
                    self._version_store.save_review_draft(
                        project_id,
                        recording_id,
                        draft.model_copy(
                            update={
                                # Keep the draft executable for a later retry;
                                # the batch/item status still records that this
                                # attempt was cancelled and error_message keeps
                                # the diagnostic visible to the UI.
                                "status": ReviewDraftStatus.PENDING,
                                "updated_at_utc": self._now(),
                                "error_message": str(error),
                            }
                        ),
                    )
                raise
            item_statuses = {
                **running.item_statuses,
                **{draft.draft_id: ReviewDraftStatus.FAILED.value for draft in drafts},
            }
            completed_recordings = set(running.committed_version_ids)
            batch_status = (
                ReviewBatchStatus.PARTIAL
                if completed_recordings
                else ReviewBatchStatus.FAILED
            )
            failed_batch = running.model_copy(
                update={
                    "status": batch_status,
                    "updated_at_utc": self._now(),
                    "errors": {**running.errors, recording_id: str(error)},
                    "item_statuses": item_statuses,
                }
            )
            self._version_store.save_review_batch(project_id, recording_id, failed_batch)
            for draft in drafts:
                self._version_store.save_review_draft(
                    project_id,
                    recording_id,
                    draft.model_copy(
                        update={
                            # Failed model/IO work does not mutate the mapping
                            # graph. Leave the intent pending so a later retry
                            # can create a fresh batch.
                            "status": ReviewDraftStatus.PENDING,
                            "updated_at_utc": self._now(),
                            "error_message": str(error),
                        }
                    ),
                )
            raise

        if batch.publish_for_statistics:
            version = self._mapping_versions.approve_version(project_id, recording_id, version.version_id)
        completed_drafts = []
        for draft in drafts:
            completed_drafts.append(
                self._version_store.save_review_draft(
                    project_id,
                    recording_id,
                    draft.model_copy(
                        update={
                            "status": ReviewDraftStatus.COMPLETED,
                            "updated_at_utc": self._now(),
                            "committed_version_id": version.version_id,
                        }
                    ),
                )
            )
        item_statuses = {
            **running.item_statuses,
            **{draft.draft_id: ReviewDraftStatus.COMPLETED.value for draft in completed_drafts},
        }
        committed_version_ids = {
            **running.committed_version_ids,
            recording_id: version.version_id,
        }
        all_items_completed = all(
            item_statuses.get(draft_id) == ReviewDraftStatus.COMPLETED.value
            for draft_id in batch.draft_ids
        )
        completed = running.model_copy(
            update={
                "status": (
                    ReviewBatchStatus.COMPLETED
                    if all_items_completed
                    else ReviewBatchStatus.PARTIAL
                ),
                "updated_at_utc": self._now(),
                "committed_version_ids": committed_version_ids,
                "item_statuses": item_statuses,
            }
        )
        completed = self._version_store.save_review_batch(project_id, recording_id, completed)
        self.invalidate_effective_cache(project_id, recording_id, version_id=version.version_id)
        return ReviewBatchExecution(batch=completed, versions=(version,))

    # ------------------------------------------------------------------
    # Two-tier confirmation: L1 single fixation, L2 recording publish
    # ------------------------------------------------------------------

    def commit_fixation_review(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        fixation_id: str,
        operation: ReviewEditType | str,
        target_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
        progress=None,
        cancellation=None,
    ) -> FixationReviewCommit:
        """Stage exactly one fixation decision without creating any version.

        This is the L1 half of the two-tier flow: the operator's single
        confirmation is durable immediately as a staged fixation decision
        draft, and ``get_fixations`` overlays it onto the head so the swim
        lane reflects the manual mark at once.  No batch runs, no head moves,
        and no version is written here; ``publish_review_session`` (L2) is the
        only step that executes the staged decisions into one immutable child
        version.  Confirming the same (fixation, operation, target) again
        returns the existing staged draft instead of creating a second one,
        and a new decision for the same fixation withdraws its previous
        staged decision draft.
        """

        edit_type = (
            operation
            if isinstance(operation, ReviewEditType)
            else ReviewEditType(str(operation).strip().upper())
        )
        fixation_key = str(fixation_id or "").strip()
        target_key = str(target_aoi_id or "").strip() or None

        staged = self._find_staged_fixation_draft(
            source,
            fixation_id=fixation_key,
            operation=edit_type,
            target_aoi_id=target_key,
        )
        if staged is not None:
            fixations = self.get_fixations(source, version_id=parent_version_id)
            fixation = next(
                (item for item in fixations if item.fixation_id == fixation_key),
                None,
            )
            if fixation is None:
                raise ReviewRevisionValidationError(
                    "fixation_id does not belong to the selected source/version"
                )
            return FixationReviewCommit(
                version_id="",
                parent_version_id=parent_version_id,
                fixation=fixation,
                duplicate=True,
                draft_id=staged.draft_id,
            )

        # A new decision supersedes every other pending decision draft of the
        # same fixation.  Object-level UNASSIGN/REBUILD drafts and other
        # fixations are never touched.
        self._withdraw_staged_fixation_drafts(source, fixation_id=fixation_key)

        if edit_type is ReviewEditType.RESTORE_AUTO_DECISION:
            base = self._resolve_fixations(source, version_id=parent_version_id)
            base_fixation = next(
                (item for item in base if item.fixation_id == fixation_key),
                None,
            )
            if base_fixation is None:
                raise ReviewRevisionValidationError(
                    "fixation_id does not belong to the selected source/version"
                )
            if base_fixation.decision_source != "MANUAL":
                # The resolved parent version already carries the automatic
                # result, and no pending draft kept a manual mark alive: the
                # restore is a no-op, so no RESTORE draft may be staged.
                return FixationReviewCommit(
                    version_id="",
                    parent_version_id=parent_version_id,
                    fixation=base_fixation,
                    duplicate=False,
                    draft_id=None,
                )

        draft = self.create_fixation_decision_draft(
            source,
            branch_id=branch_id,
            parent_version_id=parent_version_id,
            fixation_id=fixation_key,
            operation=edit_type,
            target_aoi_id=target_key,
            reason=reason,
            operator=operator,
            idempotency_key=str(idempotency_key or "").strip() or None,
        )
        fixations = self.get_fixations(source, version_id=parent_version_id)
        fixation = next(
            (item for item in fixations if item.fixation_id == fixation_key),
            None,
        )
        if fixation is None:
            raise ReviewRevisionValidationError(
                "staged decision does not expose the confirmed fixation"
            )
        return FixationReviewCommit(
            version_id="",
            parent_version_id=parent_version_id,
            fixation=fixation,
            draft_id=draft.draft_id,
        )

    def _staged_fixation_decision_drafts(
        self,
        source: ReviewSourceSnapshot,
    ) -> list[ReviewEditDraft]:
        """Return this recording's staged fixation decision drafts, in order.

        A freshly staged draft persists with the store's ``draft`` status and
        becomes ``pending`` through the older explicit draft API; both mean
        "recorded, not yet executed by a publish", so both count as staged.
        """
        return [
            draft
            for draft in self.list_drafts(source.project_id, source.recording_id)
            if draft.status
            in {ReviewDraftStatus.DRAFT, ReviewDraftStatus.PENDING}
            and str(getattr(draft.operation, "value", draft.operation) or "").strip()
            .upper()
            in self._FIXATION_DECISION_OPERATIONS
        ]

    def _find_staged_fixation_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        fixation_id: str,
        operation: ReviewEditType,
        target_aoi_id: str | None,
    ) -> ReviewEditDraft | None:
        """Match an identical pending decision draft for idempotent staging."""
        fixation_key = str(fixation_id or "").strip()
        target_key = str(target_aoi_id or "").strip() or None
        return next(
            (
                draft
                for draft in self._staged_fixation_decision_drafts(source)
                if str(draft.fixation_id or "").strip() == fixation_key
                and draft.operation is operation
                and (str(draft.target_aoi_id or "").strip() or None) == target_key
            ),
            None,
        )

    def _withdraw_staged_fixation_drafts(
        self,
        source: ReviewSourceSnapshot,
        *,
        fixation_id: str,
    ) -> list[ReviewEditDraft]:
        """Withdraw every pending decision draft of one fixation."""
        fixation_key = str(fixation_id or "").strip()
        withdrawn: list[ReviewEditDraft] = []
        for draft in self._staged_fixation_decision_drafts(source):
            if str(draft.fixation_id or "").strip() != fixation_key:
                continue
            updated = draft.model_copy(
                update={
                    "status": ReviewDraftStatus.WITHDRAWN,
                    "updated_at_utc": self._now(),
                }
            )
            withdrawn.append(
                self._version_store.save_review_draft(
                    source.project_id,
                    source.recording_id,
                    updated,
                )
            )
        return withdrawn

    def get_review_session_summary(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str,
    ) -> ReviewSessionSummary:
        """Summarize Review progress for one reviewed head version."""

        fixations = self.get_fixations(source, version_id=version_id)
        confirmed = sum(1 for item in fixations if item.decision_source == "MANUAL")
        effective = sum(1 for item in fixations if str(item.effective_aoi_id or "").strip())
        total = len(fixations)
        staged_fixation_count = sum(
            1
            for draft in self._staged_fixation_decision_drafts(source)
            if draft.mapping_run_id == source.mapping_run_id
            and draft.parent_version_id == version_id
        )
        # Staged fixation decisions are the normal in-flight state of the L1
        # review, not blockers: only legacy object-level UNASSIGN/REBUILD
        # drafts still gate the publish behind an explicit execution.
        pending = sum(
            1
            for draft in self.list_drafts(source.project_id, source.recording_id)
            if draft.status
            not in {ReviewDraftStatus.COMPLETED, ReviewDraftStatus.WITHDRAWN}
            and str(getattr(draft.operation, "value", draft.operation) or "").strip()
            .upper()
            not in self._FIXATION_DECISION_OPERATIONS
        )
        pointer = None
        try:
            pointer = self._mapping_versions.get_published_mapping(
                source.project_id, source.recording_id
            )
        except (OSError, ValueError, TypeError):
            pointer = None
        published_version_id = pointer.version_id if pointer is not None else None
        if published_version_id is None:
            approved = self._mapping_versions.get_approved_version_for_recording(
                source.project_id, source.recording_id, source.analysis_source_id
            )
            published_version_id = approved.version_id if approved is not None else None
        unpublished_head = published_version_id != version_id
        has_unpublished_work = unpublished_head or staged_fixation_count > 0
        unreviewed = max(0, total - confirmed)
        blocking_reason: str | None = None
        if pending:
            blocking_reason = f"还有 {pending} 条 Review 草稿未完成，需先处理或撤回"
        elif not has_unpublished_work:
            blocking_reason = "当前 head 已经是已发布版本，且没有待发布的 fixation 决定"
        elif unreviewed:
            blocking_reason = (
                f"还有 {unreviewed} 条 fixation 未人工确认；"
                "逐条确认或勾选“其余采用自动结果”后可发布"
            )
        return ReviewSessionSummary(
            head_version_id=version_id,
            published_version_id=published_version_id,
            review_session_id=pointer.review_session_id if pointer is not None else None,
            published_at_utc=pointer.published_at_utc if pointer is not None else None,
            total_fixations=total,
            confirmed_fixations=confirmed,
            unreviewed_fixations=unreviewed,
            effective_fixations=effective,
            pending_draft_count=pending,
            staged_fixation_count=staged_fixation_count,
            can_publish=bool(
                has_unpublished_work and pending == 0 and unreviewed == 0
            ),
            blocking_reason=blocking_reason,
        )

    def publish_review_session(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        head_version_id: str,
        review_session_id: str | None = None,
        accept_auto_for_unreviewed: bool = False,
        operator: str | None = None,
    ) -> tuple[MappingVersion, PublishedMappingPointer, ReviewSessionSummary, bool]:
        """Publish the reviewed head as the recording's mapping record.

        This is the L2 half of the two-tier flow and the only step that turns
        staged single-fixation confirmations into versions: every staged
        fixation decision draft (draft/pending) of the recording is executed
        first, grouped by its frozen ``(parent_version_id, branch_id)`` so the
        whole review becomes exactly one immutable child version.  The
        resulting branch head is then validated and published exactly as
        before.  When no decision draft is staged the behaviour is identical
        to a direct publish of the current head.

        Returns ``(version, pointer, summary, duplicate)``.  ``duplicate`` is
        true when the head was already the published record, which makes a
        retried confirmation idempotent instead of an error.
        """

        if self._staged_fixation_decision_drafts(source):
            # Gates run before any staged decision is executed, so a blocked
            # publish mutates nothing: object-level UNASSIGN/REBUILD drafts
            # keep their hard block, and the unreviewed gate is evaluated on
            # the head view where staged decisions already count as confirmed.
            blocked_drafts = [
                draft
                for draft in self.list_drafts(source.project_id, source.recording_id)
                if draft.status
                not in {ReviewDraftStatus.COMPLETED, ReviewDraftStatus.WITHDRAWN}
                and str(
                    getattr(draft.operation, "value", draft.operation) or ""
                ).strip().upper() not in self._FIXATION_DECISION_OPERATIONS
            ]
            if blocked_drafts:
                raise ReviewRevisionValidationError(
                    f"还有 {len(blocked_drafts)} 条 Review 草稿未完成，需先处理或撤回"
                )
            pre_summary = self.get_review_session_summary(
                source, version_id=head_version_id
            )
            if pre_summary.unreviewed_fixations and not accept_auto_for_unreviewed:
                raise ReviewRevisionValidationError(
                    pre_summary.blocking_reason
                    or "Not every fixation has a confirmed Review decision"
                )
            head_version_id = self._execute_staged_fixation_decisions(
                source,
                branch_id=branch_id,
                head_version_id=head_version_id,
                operator=operator,
            )
        self._validate_parent(source, branch_id, head_version_id)
        summary = self.get_review_session_summary(source, version_id=head_version_id)
        if summary.published_version_id == head_version_id:
            pointer = self._mapping_versions.get_published_mapping(
                source.project_id, source.recording_id
            )
            if pointer is None:
                # Approved but never recorded: heal the explicit record so the
                # pointer and the approved version agree again.
                _, pointer = self._mapping_versions.publish_review_version(
                    source.project_id,
                    source.recording_id,
                    head_version_id,
                    review_session_id=review_session_id,
                    published_by=operator,
                    total_fixation_count=summary.total_fixations,
                    confirmed_fixation_count=summary.confirmed_fixations,
                    effective_fixation_count=summary.effective_fixations,
                )
            version = self._mapping_versions.get_version(
                source.project_id, source.recording_id, head_version_id
            )
            return version, pointer, summary, True

        if summary.pending_draft_count:
            raise ReviewRevisionValidationError(
                summary.blocking_reason or "Review drafts are still pending"
            )
        if summary.unreviewed_fixations and not accept_auto_for_unreviewed:
            raise ReviewRevisionValidationError(
                summary.blocking_reason
                or "Not every fixation has a confirmed Review decision"
            )
        session_id = str(review_session_id or "").strip() or f"RS_{new_ulid()}"
        version, pointer = self._mapping_versions.publish_review_version(
            source.project_id,
            source.recording_id,
            head_version_id,
            review_session_id=session_id,
            published_by=operator,
            total_fixation_count=summary.total_fixations,
            confirmed_fixation_count=summary.confirmed_fixations,
            effective_fixation_count=summary.effective_fixations,
        )
        published_summary = self.get_review_session_summary(
            source, version_id=version.version_id
        )
        return version, pointer, published_summary, False

    def _execute_staged_fixation_decisions(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        head_version_id: str,
        operator: str | None,
    ) -> str:
        """Execute every staged fixation decision and return the final head.

        The whole staged review becomes exactly one immutable child version
        per ``(parent_version_id, branch_id)`` group (normally one group).
        Each group reuses the ordinary batch pipeline — frozen parent, CAS
        head check, immutable delta, effective artifacts — so the published
        child stays auditable like any other Review version.  Object-level
        drafts are not touched here; they still block the publish.
        """
        staged = self._staged_fixation_decision_drafts(source)
        if not staged:
            return head_version_id
        groups: dict[tuple[str, str], list[ReviewEditDraft]] = {}
        for draft in staged:
            groups.setdefault(
                (draft.parent_version_id, draft.branch_id), []
            ).append(draft)
        for (parent_version_id, draft_branch_id), drafts in sorted(
            groups.items()
        ):
            draft_ids = tuple(draft.draft_id for draft in drafts)
            batch = self.create_batch(
                source.project_id,
                draft_ids,
                publish_for_statistics=False,
                idempotency_key=(
                    f"review-fixation-publish:{source.recording_id}:"
                    f"{parent_version_id}:{draft_branch_id}:"
                    f"{','.join(sorted(draft_ids))}"
                ),
            )
            self.execute_batch(
                source.project_id,
                batch.batch_id,
                source=source,
                created_by=operator,
            )
        branch = self._mapping_versions.get_branch(
            source.project_id, source.recording_id, branch_id
        )
        return branch.head_version_id

    @staticmethod
    def _check_cancelled(cancellation: object | None) -> None:
        if ReviewRevisionService._cancel_requested(cancellation):
            raise ReviewRevisionCancelled("Review batch cancelled")

    @staticmethod
    def _cancel_requested(cancellation: object | None) -> bool:
        if cancellation is None:
            return False
        checker = getattr(cancellation, "is_cancel_requested", None)
        if callable(checker):
            return bool(checker())
        legacy_checker = getattr(cancellation, "is_cancelled", None)
        return bool(legacy_checker()) if callable(legacy_checker) else False

    # ------------------------------------------------------------------
    # Internal normalization and persistence
    # ------------------------------------------------------------------
    def _save_draft(self, draft: ReviewEditDraft) -> ReviewEditDraft:
        if draft.idempotency_key:
            existing = next(
                (
                    item
                    for item in reversed(
                        self._version_store.list_review_drafts(
                            draft.project_id,
                            draft.recording_id,
                        )
                    )
                    if item.idempotency_key == draft.idempotency_key
                    and item.status in self._ACTIVE_DRAFT_STATUSES
                ),
                None,
            )
            if existing is not None:
                return existing
        return self._version_store.save_review_draft(draft.project_id, draft.recording_id, draft)

    def _validate_parent(
        self,
        source: ReviewSourceSnapshot,
        branch_id: str,
        parent_version_id: str,
    ) -> MappingVersion:
        version = self._mapping_versions.get_version(
            source.project_id,
            source.recording_id,
            parent_version_id,
        )
        if version.mapping_run_id != source.mapping_run_id:
            raise ReviewRevisionConflict("parent version belongs to a different mapping run")
        branch = self._mapping_versions.get_branch(source.project_id, source.recording_id, branch_id)
        if branch.mapping_run_id != source.mapping_run_id or branch.head_version_id != parent_version_id:
            raise ReviewRevisionConflict("selected parent is no longer the active branch head")
        if branch.archived:
            raise ReviewRevisionConflict("selected branch is archived")
        return version

    @staticmethod
    def _normalize_selection(
        source: ReviewSourceSnapshot,
        selection: FrameRangeSelection,
    ) -> FrameRangeSelection:
        if selection.event_run_id and selection.event_run_id != source.event_run_id:
            raise ReviewRevisionValidationError("selection belongs to a different event run")
        if selection.source_fingerprint and selection.source_fingerprint not in {
            source.snapshot_hash,
            source.source_bundle_hash,
        }:
            raise ReviewRevisionValidationError("selection belongs to a different source snapshot")
        if selection.total_frames is not None and selection.total_frames != source.total_frames:
            raise ReviewRevisionValidationError("selection total_frames does not match the source")
        return selection.model_copy(
            update={
                "event_run_id": source.event_run_id,
                "source_fingerprint": source.snapshot_hash or source.source_bundle_hash,
                "total_frames": source.total_frames,
                "frame_index_base": 0,
            }
        )

    @staticmethod
    def _validate_reference(
        source: ReviewSourceSnapshot,
        target_aoi_id: str,
        selection: FrameRangeSelection,
        reference: ReviewReference,
    ) -> None:
        if not target_aoi_id.strip() or reference.target_aoi_id != target_aoi_id:
            raise ReviewRevisionValidationError("reference target AOI does not match the draft target")
        if reference.source_project_id != source.project_id or reference.source_recording_id != source.recording_id:
            raise ReviewRevisionValidationError("reference source does not match the selected recording")
        if reference.source_video_sha256 != source.video_sha256:
            raise ReviewRevisionValidationError("reference video hash does not match the selected source")
        if source.video_width and reference.frame_width != source.video_width:
            raise ReviewRevisionValidationError("reference frame width does not match the source")
        if source.video_height and reference.frame_height != source.video_height:
            raise ReviewRevisionValidationError("reference frame height does not match the source")
        if source.total_frames and reference.source_frame_index >= source.total_frames:
            raise ReviewRevisionValidationError("reference frame is outside the source range")
        if not selection.contains(reference.source_frame_index):
            raise ReviewRevisionValidationError("reference frame is outside the selected rebuild ranges")
        expected_mask_hash = hashlib.sha256(reference.mask_rle.encode("utf-8")).hexdigest()
        if reference.mask_sha256 != expected_mask_hash:
            raise ReviewRevisionValidationError("reference mask hash does not match the accepted mask")
        if reference.scope_recording_ids and source.recording_id not in reference.scope_recording_ids:
            raise ReviewRevisionValidationError("reference scope excludes the selected recording")

    def _write_unassign_stage(
        self,
        source: ReviewSourceSnapshot,
        parent_version_id: str,
        drafts: Sequence[ReviewEditDraft],
        staging_path: Path,
        batch: ReviewBatch,
    ) -> None:
        parent = self.get_effective_snapshot(source, version_id=parent_version_id)
        self._write_review_stage(
            source,
            parent_version_id,
            drafts,
            staging_path,
            batch,
            masks=parent.masks,
            track_states=parent.track_states,
        )

    def _write_review_stage(
        self,
        source: ReviewSourceSnapshot,
        parent_version_id: str,
        drafts: Sequence[ReviewEditDraft],
        staging_path: Path,
        batch: ReviewBatch,
        *,
        masks: Sequence[AoiMaskRevision],
        track_states: Sequence[AoiTrackState],
    ) -> None:
        # A Review rebuild executor may be backed by a legacy Cutie adapter
        # which returns model rows without the newer source-lineage fields.
        # That is not safe for an external source: a row with no source pin is
        # indistinguishable from an original-scene mask, so it must not be
        # promoted into an external child version.  Require every staged row
        # to carry the exact frozen source snapshot lineage.  This keeps a
        # source-specific child version consumable by Statistics without
        # silently reusing original-scene masks or relying on a mutable
        # active-source selector.
        if source.analysis_source_id != "original_scene":
            def pin_row(row):
                row_source = str(getattr(row, "analysis_source_id", "") or "").strip()
                if row_source != source.analysis_source_id:
                    raise ReviewRevisionValidationError(
                        "Review rebuild row lacks the exact selected analysis source"
                    )
                for field in (
                    "source_video_sha256",
                    "transfer_run_id",
                    "alignment_id",
                    "event_projection_id",
                ):
                    value = getattr(row, field, None)
                    expected = getattr(source, field, None)
                    if not str(expected or "").strip() or str(value or "").strip() != str(expected).strip():
                        raise ReviewRevisionValidationError(
                            f"Review rebuild row {field} is missing or does not match the selected source"
                        )
                row_kind = str(getattr(row, "analysis_source_kind", "") or "").strip()
                if row_kind != source.analysis_source_kind:
                    raise ReviewRevisionValidationError(
                        "Review rebuild row source kind does not match the selected source"
                    )
                return row

            masks = tuple(pin_row(row) for row in masks)
            track_states = tuple(pin_row(row) for row in track_states)
        if staging_path.exists():
            if not staging_path.is_dir():
                raise ReviewRevisionValidationError("review staging path is not a directory")
            # A previous failed pre-commit job may be safely rebuilt.  Once an
            # artifact has moved, commit intent recovery owns that directory.
            if not (staging_path / "manifest.json").is_file():
                shutil.rmtree(staging_path)
        staging_path.mkdir(parents=True, exist_ok=True)
        self._write_parquet_rows(staging_path / "masks.parquet", masks)
        self._write_parquet_rows(staging_path / "track_state.parquet", track_states)
        delta = {
            "schema_version": "review-delta/1",
            "batch_id": batch.batch_id,
            "project_id": source.project_id,
            "recording_id": source.recording_id,
            "mapping_run_id": source.mapping_run_id,
            "parent_version_id": parent_version_id,
            "source_snapshot_hash": source.snapshot_hash,
            "source_bundle_hash": source.source_bundle_hash,
            "analysis_source_id": source.analysis_source_id,
            "analysis_source_kind": source.analysis_source_kind,
            "source_video_sha256": source.video_sha256,
            "transfer_run_id": source.transfer_run_id,
            "alignment_id": source.alignment_id,
            "event_projection_id": source.event_projection_id,
            "operations": [
                {
                    "draft_id": draft.draft_id,
                    "operation": draft.operation.value,
                    "object_id": draft.object_id,
                    "fixation_id": draft.fixation_id,
                    "source_aoi_id": draft.source_aoi_id,
                    "automatic_aoi_id": draft.automatic_aoi_id,
                    "automatic_status": draft.automatic_status,
                    "fixation_ids": list(draft.fixation_ids),
                    "ranges": [list(item) for item in draft.selection.ranges],
                    "reason": draft.reason,
                    "operator": draft.operator,
                    "target_aoi_id": draft.target_aoi_id,
                    "reference": (
                        draft.reference.model_dump(mode="json")
                        if draft.reference is not None
                        else None
                    ),
                }
                for draft in drafts
            ],
        }
        delta_path = staging_path / self._DELTA_FILENAME
        delta_tmp = create_sibling_temp_path(delta_path, operation="write Review delta")
        try:
            delta_tmp.write_text(json.dumps(delta, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(delta_tmp, delta_path)
        finally:
            delta_tmp.unlink(missing_ok=True)
        # A fixation-decision-only batch can also publish the child's complete
        # effective fixation table plus its derived CSV.  The manifest schema
        # declares them, which is what makes the version service require and
        # hash them; older delta-only versions keep the three-file contract.
        manifest_schema = "review-recompute/1"
        effective_artifact_paths: list[str] = []
        if self._is_fixation_decision_only(drafts):
            self._write_effective_fixation_artifacts(
                source, parent_version_id, drafts, staging_path
            )
            manifest_schema = "review-recompute/2"
            effective_artifact_paths = list(self._EFFECTIVE_ARTIFACT_NAMES)
        manifest = {
            "schema_version": manifest_schema,
            "job_id": batch.batch_id,
            "batch_id": batch.batch_id,
            "project_id": source.project_id,
            "recording_id": source.recording_id,
            "mapping_run_id": source.mapping_run_id,
            "branch_id": drafts[0].branch_id,
            "base_version_id": parent_version_id,
            "source_bundle_hash": source.source_bundle_hash,
            "source_snapshot_hash": source.snapshot_hash,
            "analysis_source_id": source.analysis_source_id,
            "analysis_source_kind": source.analysis_source_kind,
            "source_video_sha256": source.video_sha256,
            "source_status": source.source_status,
            "source_manifest_sha256": source.source_manifest_sha256,
            "transfer_run_id": source.transfer_run_id,
            "alignment_id": source.alignment_id,
            "event_projection_id": source.event_projection_id,
            "operation_manifest_ref": self._DELTA_FILENAME,
            "operation_count": len(drafts),
            "operation_types": [draft.operation.value for draft in drafts],
            "effective_artifact_paths": effective_artifact_paths,
            "mask_count": len(masks),
            "track_state_count": len(track_states),
        }
        manifest_path = staging_path / "manifest.json"
        manifest_tmp = create_sibling_temp_path(manifest_path, operation="write Review manifest")
        try:
            manifest_tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(manifest_tmp, manifest_path)
        finally:
            manifest_tmp.unlink(missing_ok=True)

    @staticmethod
    def _write_parquet_rows(
        path: Path,
        rows: Sequence[AoiMaskRevision | AoiTrackState | MappingAssignment],
    ) -> None:
        payload = [row.model_dump(mode="json") for row in rows]
        if payload:
            table = pa.Table.from_pylist(payload)
        elif path.name == "effective_fixation_assignments.parquet":
            table = pa.table({
                "object_id": pa.array([], type=pa.string()),
                "frame_index": pa.array([], type=pa.int64()),
                "aoi_id": pa.array([], type=pa.string()),
                "assignment_status": pa.array([], type=pa.string()),
                "fixation_id": pa.array([], type=pa.string()),
                "event_run_id": pa.array([], type=pa.string()),
                "candidate_aoi_ids": pa.array([], type=pa.list_(pa.string())),
                "semantic_label": pa.array([], type=pa.string()),
                "source": pa.array([], type=pa.string()),
                "supersedes_object_id": pa.array([], type=pa.string()),
            })
        elif path.name == "masks.parquet":
            table = pa.table({
                "recording_id": pa.array([], type=pa.string()),
                "frame_idx": pa.array([], type=pa.int64()),
                "aoi_id": pa.array([], type=pa.string()),
                "object_id": pa.array([], type=pa.string()),
                "frame_time_us": pa.array([], type=pa.int64()),
                "frame_pts": pa.array([], type=pa.int64()),
                "revision": pa.array([], type=pa.int64()),
                "is_active": pa.array([], type=pa.bool_()),
                "source": pa.array([], type=pa.string()),
                "mask_height": pa.array([], type=pa.int64()),
                "mask_width": pa.array([], type=pa.int64()),
                "rle_counts": pa.array([], type=pa.string()),
                "bbox_x": pa.array([], type=pa.int64()),
                "bbox_y": pa.array([], type=pa.int64()),
                "bbox_w": pa.array([], type=pa.int64()),
                "bbox_h": pa.array([], type=pa.int64()),
                "centroid_x": pa.array([], type=pa.float64()),
                "centroid_y": pa.array([], type=pa.float64()),
                "area": pa.array([], type=pa.int64()),
                "model_score_raw": pa.array([], type=pa.float64()),
                "parent_revision": pa.array([], type=pa.int64()),
                "run_id": pa.array([], type=pa.string()),
                "analysis_source_id": pa.array([], type=pa.string()),
                "analysis_source_kind": pa.array([], type=pa.string()),
                "source_video_sha256": pa.array([], type=pa.string()),
                "transfer_run_id": pa.array([], type=pa.string()),
                "alignment_id": pa.array([], type=pa.string()),
                "event_projection_id": pa.array([], type=pa.string()),
                "created_at_utc": pa.array([], type=pa.string()),
            })
        else:
            table = pa.table({
                "recording_id": pa.array([], type=pa.string()),
                "frame_idx": pa.array([], type=pa.int64()),
                "aoi_id": pa.array([], type=pa.string()),
                "run_id": pa.array([], type=pa.string()),
                "frame_time_us": pa.array([], type=pa.int64()),
                "frame_pts": pa.array([], type=pa.int64()),
                "state": pa.array([], type=pa.string()),
                "active_revision": pa.array([], type=pa.int64()),
                "model_score_raw": pa.array([], type=pa.float64()),
                "quality_score": pa.array([], type=pa.float64()),
                "review_priority": pa.array([], type=pa.float64()),
                "review_status": pa.array([], type=pa.string()),
                "analysis_source_id": pa.array([], type=pa.string()),
                "analysis_source_kind": pa.array([], type=pa.string()),
                "source_video_sha256": pa.array([], type=pa.string()),
                "transfer_run_id": pa.array([], type=pa.string()),
                "alignment_id": pa.array([], type=pa.string()),
                "event_projection_id": pa.array([], type=pa.string()),
                "updated_at_utc": pa.array([], type=pa.string()),
            })
        temporary = create_sibling_temp_path(path, operation="write Review Parquet artifact")
        try:
            pq.write_table(table, temporary)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Effective fixation artifacts (two-tier Review confirm flow)
    # ------------------------------------------------------------------

    # Only these batches can derive their child effective table from the shared
    # fixation applier.  REBUILD/legacy batches also rewrite masks, so their
    # versions stay delta-only and remain reproducible through delta replay.
    _FIXATION_DECISION_OPERATIONS = frozenset(
        {
            ReviewEditType.ASSIGN_FIXATION_AOI.value,
            ReviewEditType.UNASSIGN_FIXATION_AOI.value,
            ReviewEditType.MARK_NON_FIXATION.value,
            ReviewEditType.RESTORE_AUTO_DECISION.value,
        }
    )
    _EFFECTIVE_ARTIFACT_NAMES = (
        "effective_fixation_assignments.parquet",
        "fixation_aoi_effective.csv",
    )
    _EFFECTIVE_CSV_COLUMNS = (
        "fixation_id",
        "event_run_id",
        "frame_start",
        "frame_end",
        "effective_aoi_id",
        "effective_decision",
        "effective_reason",
        "decision_source",
        "automatic_aoi_id",
        "automatic_status",
        "automatic_confidence",
        "automatic_confidence_class",
        "automatic_reason",
        "evidence_frame_count",
        "decision_version_id",
    )

    @classmethod
    def _is_fixation_decision_only(cls, drafts: Sequence[ReviewEditDraft]) -> bool:
        return bool(drafts) and all(
            draft.operation.value in cls._FIXATION_DECISION_OPERATIONS
            for draft in drafts
        )

    def _write_effective_fixation_artifacts(
        self,
        source: ReviewSourceSnapshot,
        parent_version_id: str,
        drafts: Sequence[ReviewEditDraft],
        staging_path: Path,
    ) -> None:
        """Write the child's complete effective fixation table and its CSV.

        Both files describe the *effective* Review result: manual decisions win
        and the untouched automatic rows are carried over, while the original
        V3 evidence stays in the ``automatic_*`` columns so a consumer can
        always tell a model result from an operator decision.
        """

        parent = self.get_effective_snapshot(source, version_id=parent_version_id)
        assignments = list(parent.assignments)
        for draft in drafts:
            assignments = self._apply_fixation_decision_operation(
                assignments,
                parent.fixations,
                operation_type=draft.operation.value,
                operation={
                    "fixation_id": draft.fixation_id,
                    "fixation_ids": list(draft.fixation_ids),
                    "target_aoi_id": draft.target_aoi_id,
                    "automatic_aoi_id": draft.automatic_aoi_id,
                },
                event_run_id=source.event_run_id,
            )
        self._write_parquet_rows(
            staging_path / "effective_fixation_assignments.parquet", assignments
        )
        self._write_effective_fixation_csv(
            staging_path / "fixation_aoi_effective.csv",
            parent.fixations,
            assignments,
        )

    def _write_effective_fixation_csv(
        self,
        path: Path,
        fixations: Sequence[ReviewFixationView],
        assignments: Sequence[MappingAssignment],
    ) -> None:
        by_fixation: dict[str, list[MappingAssignment]] = {}
        for item in assignments:
            by_fixation.setdefault(str(item.fixation_id or ""), []).append(item)
        temporary = create_sibling_temp_path(path, operation="write Review effective CSV")
        try:
            with temporary.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(self._EFFECTIVE_CSV_COLUMNS))
                writer.writeheader()
                for fixation in fixations:
                    rows = by_fixation.get(fixation.fixation_id, [])
                    decision, effective_aoi, decision_source = self._effective_decision_for(
                        fixation, rows
                    )
                    writer.writerow(
                        {
                            "fixation_id": fixation.fixation_id,
                            "event_run_id": fixation.event_run_id or "",
                            "frame_start": fixation.start_frame,
                            "frame_end": fixation.end_frame,
                            "effective_aoi_id": effective_aoi or "",
                            "effective_decision": decision,
                            "effective_reason": fixation.effective_reason or "",
                            "decision_source": decision_source,
                            "automatic_aoi_id": fixation.automatic_aoi_id or "",
                            "automatic_status": fixation.automatic_status or "",
                            "automatic_confidence": (
                                ""
                                if fixation.automatic_confidence is None
                                else fixation.automatic_confidence
                            ),
                            "automatic_confidence_class": (
                                fixation.automatic_confidence_class or ""
                            ),
                            "automatic_reason": fixation.automatic_reason or "",
                            "evidence_frame_count": sum(
                                1
                                for item in rows
                                if str(item.aoi_id or "").strip()
                            ),
                            "decision_version_id": fixation.decision_version_id or "",
                        }
                    )
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _effective_decision_for(
        fixation: ReviewFixationView,
        assignments: Sequence[MappingAssignment],
    ) -> tuple[str, str | None, str]:
        """Return ``(effective_decision, effective_aoi_id, decision_source)``.

        Mirrors the fixation effective-decision rules used by
        ``get_fixations`` so a published CSV and the GUI can never disagree
        about what an operator decided.
        """

        if any(
            item.assignment_status is MappingAssignmentStatus.MANUAL_NON_FIXATION
            for item in assignments
        ):
            return "NON_FIXATION", None, "MANUAL"
        if any(
            item.assignment_status is MappingAssignmentStatus.MANUAL_UNASSIGNED
            for item in assignments
        ):
            return "MANUAL_UNASSIGNED", None, "MANUAL"
        manual_aoi = next(
            (
                str(item.aoi_id).strip()
                for item in assignments
                if item.assignment_status is MappingAssignmentStatus.MANUAL
                and str(item.aoi_id or "").strip()
            ),
            None,
        )
        if manual_aoi is not None:
            return "MANUAL_AOI", manual_aoi, "MANUAL"
        automatic_aoi = fixation.automatic_aoi_id
        if automatic_aoi is None:
            automatic_aoi = next(
                (
                    str(item.aoi_id).strip()
                    for item in fixation.assignments
                    if item.assignment_status is MappingAssignmentStatus.AUTO
                    and str(item.aoi_id or "").strip()
                ),
                None,
            )
        auto_source = str(getattr(fixation, "decision_source", "") or "").strip()
        if auto_source not in {"AUTO_V3", "AUTO_COMPOSITE"}:
            auto_source = "AUTO_V3"
        return "AUTO", automatic_aoi, auto_source

    # ------------------------------------------------------------------
    # Legacy source normalization and delta application
    # ------------------------------------------------------------------
    def _load_parent_artifacts(
        self,
        source: ReviewSourceSnapshot,
        root_version: MappingVersion,
    ) -> tuple[list[AoiMaskRevision], list[AoiTrackState]]:
        masks_path = self._artifact_file(source, root_version, "masks.parquet")
        states_path = self._artifact_file(source, root_version, "track_state.parquet")
        masks = self._read_models(masks_path, AoiMaskRevision)
        states = self._read_models(states_path, AoiTrackState)
        return masks, states

    def _load_legacy_assignments(
        self,
        source: ReviewSourceSnapshot,
    ) -> tuple[list[MappingAssignment], list[ReviewFixationView]]:
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        attribution_path = (
            source_aoi_path(
                recording_dir,
                source.analysis_source_id,
                "fixation_attribution",
                source.base_fixation_run_id,
                "fixation_attributions.csv",
            )
        )
        attribution_by_fixation: dict[str, dict[str, str]] = {}
        if attribution_path.is_file():
            with attribution_path.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    if source.analysis_source_id != "original_scene":
                        self._validate_external_run_provenance(
                            row,
                            source,
                            label="fixation attribution row",
                        )
                    attribution_by_fixation[str(row.get("fixation_index", ""))] = row
        fixation_rows: dict[str, ReviewFixationView] = {}
        assignments: list[MappingAssignment] = []
        for matching_run_id in source.matching_run_ids:
            matching_mask_frames = self._mask_frames(
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "aoi_masks",
                )
            )
            matching_mask_frames = tuple(
                sorted(
                    set(matching_mask_frames)
                    | set(
                        self._canonical_matching_mask_frames(
                            source_aoi_path(
                                recording_dir,
                                source.analysis_source_id,
                                "aoi_matching",
                                matching_run_id,
                                "masks.parquet",
                            )
                        )
                    )
                )
            )
            matches_path = (
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "fixation_aoi_matches.csv",
                )
            )
            if not matches_path.is_file():
                raise ReviewRevisionValidationError(f"matching artifact is missing: {matching_run_id}")
            with matches_path.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    if source.analysis_source_id != "original_scene":
                        self._validate_external_run_provenance(
                            row,
                            source,
                            label="AOI matching row",
                        )
                    fixation_index = str(row.get("fixation_index", "")).strip()
                    event_id = str(row.get("event_id", "")).strip()
                    if not fixation_index or not event_id:
                        raise ReviewRevisionValidationError("matching artifact contains an incomplete fixation identity")
                    attribution = attribution_by_fixation.get(fixation_index, {})
                    candidate_id = (
                        attribution.get("selected_candidate_id")
                        or attribution.get("semantic_selected_candidate_id")
                        or row.get("aoi_id")
                        or "unmatched"
                    ).strip()
                    object_id = f"{source.event_run_id}:{fixation_index}:{candidate_id}"
                    fixation_id = f"{source.event_run_id}:{event_id}"
                    start_frame = self._int_field(row, "frame_start", default=0)
                    end_frame = self._int_field(row, "frame_end", default=start_frame)
                    if source.total_frames and (start_frame < 0 or end_frame >= source.total_frames):
                        raise ReviewRevisionValidationError("matching artifact frame range is outside the source")
                    candidate_aoi_id = str(row.get("aoi_id", "")).strip() or None
                    is_matched = self._is_displayable_aoi_match_status(
                        row.get("aoi_match_status", "")
                    )
                    aoi_id = candidate_aoi_id if is_matched else None
                    # A matching PNG is frame-specific.  Keep a separate
                    # assignment for every matching frame so a whole fixation
                    # UNASSIGN actually hides all its mapping overlays rather
                    # than only the representative/best frame.
                    assigned_frames = [
                        frame
                        for frame in matching_mask_frames
                        if start_frame <= frame <= end_frame
                    ]
                    if not assigned_frames:
                        assigned_frames = [self._int_field(row, "image_best_frame_idx", default=start_frame)]
                    row_assignments = tuple(
                        MappingAssignment(
                            object_id=object_id,
                            frame_index=frame,
                            aoi_id=aoi_id,
                            assignment_status=MappingAssignmentStatus.AUTO,
                            fixation_id=fixation_id,
                            event_run_id=source.event_run_id,
                            candidate_aoi_ids=(candidate_aoi_id,) if candidate_aoi_id else (),
                            semantic_label=(
                                str(row.get("semantic_observed_label", "")).strip()
                                or str(row.get("semantic_target_label", "")).strip()
                                or None
                            ),
                            source=f"legacy:{matching_run_id}",
                        )
                        for frame in assigned_frames
                    )
                    assignments.extend(row_assignments)
                    current = fixation_rows.get(fixation_id)
                    if current is None:
                        current = ReviewFixationView(
                            fixation_id=fixation_id,
                            event_run_id=source.event_run_id,
                            start_frame=start_frame,
                            end_frame=end_frame,
                            onset_us=self._optional_int(row.get("onset_us")),
                            offset_us=self._optional_int(row.get("offset_us")),
                            x_px=self._optional_float(
                                attribution.get("mean_x") or row.get("mean_x")
                            ),
                            y_px=self._optional_float(
                                attribution.get("mean_y") or row.get("mean_y")
                            ),
                            object_ids=(object_id,),
                            assignments=row_assignments,
                        )
                    else:
                        current = current.model_copy(
                            update={
                                "start_frame": min(current.start_frame, start_frame),
                                "end_frame": max(current.end_frame, end_frame),
                                "object_ids": tuple(dict.fromkeys((*current.object_ids, object_id))),
                                "assignments": (*current.assignments, *row_assignments),
                            }
                        )
                    fixation_rows[fixation_id] = current
        return assignments, list(fixation_rows.values())

    def _synced_fixation_positions(
        self, source: ReviewSourceSnapshot
    ) -> dict[str, tuple[float, float]]:
        """Fixation positions (action-video pixels) from a synced analysis-source package."""
        source_id = str(source.analysis_source_id or "")
        if not source_id.startswith("sync:"):
            return {}
        revision = source_id.split(":", 1)[1].strip()
        if not revision or "/" in revision or "\\" in revision or revision.startswith("."):
            return {}
        path = (
            self._recording_dir(source.project_id, source.recording_id)
            / "derived"
            / "analysis_sources"
            / revision
            / "fixations.csv"
        )
        if not path.is_file():
            return {}

        def load() -> dict[str, tuple[float, float]]:
            positions: dict[str, tuple[float, float]] = {}
            with path.open(encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    event_id = str(row.get("event_id") or "").strip()
                    x = self._optional_float(row.get("position_x"))
                    y = self._optional_float(row.get("position_y"))
                    if event_id and x is not None and y is not None:
                        positions[event_id] = (x, y)
            return positions

        try:
            return dict(cached_read(path, "synced_fixation_positions", load))
        except (OSError, ValueError):
            return {}

    def _load_composite_assignments(
        self,
        source: ReviewSourceSnapshot,
    ) -> tuple[list[MappingAssignment], list[ReviewFixationView]]:
        """Normalize verified Composite attribution/decision rows into fixation records."""
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        comp_run = self._find_composite_run_manifest(
            recording_dir,
            project_id=source.project_id,
            recording_id=source.recording_id,
            mapping_run_id=source.mapping_run_id,
            analysis_source_id=source.analysis_source_id,
        )
        if comp_run is None:
            raise ReviewRevisionValidationError("selected Composite run manifest is missing")
        run_path, run_payload = comp_run
        bundle_dir = run_path.parent
        index_path = bundle_dir / "artifact_index.json"
        if not index_path.is_file():
            raise ReviewRevisionValidationError("Composite bundle artifact index is missing")
        index_sha256 = hashlib.sha256(index_path.read_bytes()).hexdigest()
        if index_sha256 != source.mapping_artifact_index_sha256:
            raise ReviewRevisionValidationError(
                "Composite artifact index changed after the Review source snapshot was created"
            )

        results_path = bundle_dir / "fixation_results.json"
        decisions_raw: list[dict[str, Any]] = []
        if results_path.is_file():
            try:
                payload = json.loads(results_path.read_text(encoding="utf-8"))
                if isinstance(payload, list):
                    decisions_raw = [item for item in payload if isinstance(item, dict)]
            except (OSError, ValueError, TypeError) as error:
                raise ReviewRevisionValidationError(f"failed to read Composite fixation_results.json: {error}") from error
        else:
            labels_csv = bundle_dir / "fixation_aoi_labels.csv"
            if labels_csv.is_file():
                decisions_raw = self._read_mapping_csv(labels_csv)
            else:
                raise ReviewRevisionValidationError("Composite fixation_results.json and fixation_aoi_labels.csv are missing")

        # Load optional fixation inventory for timing & mapped frames
        inventory_path = bundle_dir / "fixation_inventory.json"
        inventory_by_id: dict[str, dict[str, Any]] = {}
        if inventory_path.is_file():
            try:
                inv_raw = json.loads(inventory_path.read_text(encoding="utf-8"))
                if isinstance(inv_raw, list):
                    for item in inv_raw:
                        if isinstance(item, dict) and "fixation_id" in item:
                            inventory_by_id[str(item["fixation_id"])] = item
            except Exception:
                pass

        # Older bundles have no per-fixation position in the inventory; synced
        # sources still carry it in the analysis-source fixations.csv.
        fallback_positions: dict[str, tuple[float, float]] = {}
        if inventory_by_id and not any(
            item.get("mean_x_px") is not None for item in inventory_by_id.values()
        ):
            fallback_positions = self._synced_fixation_positions(source)

        assignments: list[MappingAssignment] = []
        fixations: list[ReviewFixationView] = []
        seen_fixation_ids: set[str] = set()

        for d in decisions_raw:
            fixation_id = str(d.get("fixation_id") or "").strip()
            if not fixation_id or fixation_id in seen_fixation_ids:
                raise ReviewRevisionValidationError(
                    "Composite decision table has a missing or duplicate stable fixation ID"
                )
            seen_fixation_ids.add(fixation_id)

            inv = inventory_by_id.get(fixation_id, {})
            mapped_frames = inv.get("mapped_frames") or ()
            start_frame = int(mapped_frames[0]) if mapped_frames else 0
            end_frame = int(mapped_frames[-1]) if mapped_frames else start_frame
            onset_us = inv.get("onset_us")
            offset_us = inv.get("offset_us")

            status = str(d.get("assignment_status") or "UNMAPPED").strip().upper()
            candidate_aoi = str(d.get("primary_aoi_id") or "").strip()
            is_matched = status in {"MATCHED", "MATCHED_LOW", "ASSIGNED"}
            aoi_id = candidate_aoi if is_matched and candidate_aoi else None

            winning_strategy = str(d.get("winning_strategy") or "").strip() or None
            confidence = self._optional_float(d.get("primary_score"))
            confidence_class = (
                "HIGH" if (confidence or 0.0) >= 0.70
                else "MEDIUM" if (confidence or 0.0) >= 0.40
                else "LOW"
            )
            reason = str(d.get("unmapped_reason") or winning_strategy or "").strip() or None

            candidate_aoi_ids = tuple(
                filter(None, (
                    str(d.get("primary_aoi_id") or "").strip() or None,
                    str(d.get("secondary_aoi_id") or "").strip() or None,
                ))
            )

            assignment = MappingAssignment(
                object_id="",
                frame_index=start_frame,
                aoi_id=aoi_id,
                assignment_status=MappingAssignmentStatus.AUTO,
                fixation_id=fixation_id,
                event_run_id=source.event_run_id,
                candidate_aoi_ids=candidate_aoi_ids,
                semantic_label=winning_strategy,
                source="AUTO_COMPOSITE",
            )
            assignments.append(assignment)
            fixations.append(
                ReviewFixationView(
                    fixation_id=fixation_id,
                    event_run_id=source.event_run_id,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    onset_us=onset_us,
                    offset_us=offset_us,
                    x_px=(
                        self._optional_float(inv.get("mean_x_px"))
                        if inv.get("mean_x_px") is not None
                        else fallback_positions.get(fixation_id, (None, None))[0]
                    ),
                    y_px=(
                        self._optional_float(inv.get("mean_y_px"))
                        if inv.get("mean_y_px") is not None
                        else fallback_positions.get(fixation_id, (None, None))[1]
                    ),
                    object_ids=(),
                    assignments=(assignment,),
                    automatic_aoi_id=aoi_id,
                    automatic_status=status,
                    automatic_confidence=confidence,
                    automatic_confidence_class=confidence_class,
                    automatic_reason=reason,
                    effective_decision="AUTO",
                    effective_aoi_id=aoi_id,
                    effective_reason=reason,
                    decision_source="AUTO_COMPOSITE",
                )
            )

        fixations.sort(key=lambda item: (item.start_frame, item.end_frame, item.fixation_id))
        return assignments, fixations

    def _load_composite_frame_masks(
        self,
        source: ReviewSourceSnapshot,
        fixations: Sequence[ReviewFixationView],
        assignments: Sequence[MappingAssignment],
        *,
        frames: set[int] | None = None,
    ) -> list[AoiMaskRevision]:
        """Load frame masks for Composite runs if available in frame_objects.json."""
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        comp_run = self._find_composite_run_manifest(
            recording_dir,
            project_id=source.project_id,
            recording_id=source.recording_id,
            mapping_run_id=source.mapping_run_id,
            analysis_source_id=source.analysis_source_id,
        )
        if comp_run is None:
            return []
        run_path, _ = comp_run
        bundle_dir = run_path.parent
        frame_objs_path = bundle_dir / "frame_objects.json"
        if not frame_objs_path.is_file():
            return []
        try:
            status, loaded = cached_read(
                frame_objs_path,
                _COMPOSITE_FRAME_INDEX_KIND,
                lambda: _load_composite_frame_index(frame_objs_path),
                size_factor=3,
            )
        except (OSError, ValueError, TypeError):
            return []
        if status == "not_list":
            return []
        if status == "build_error":
            raise loaded
        frame_index: _CompositeFrameObjectIndex = loaded  # type: ignore[assignment]

        if frames is None:
            selected_positions: Sequence[int] = range(len(frame_index.entries))
        else:
            # Ascending positions keep file order, as the single-pass loop did.
            selected_positions = sorted(
                {
                    position
                    for requested in frames
                    for position in frame_index.positions_by_frame.get(requested, ())
                }
            )

        assignment_by_frame = {
            (assignment.object_id, assignment.frame_index): assignment
            for assignment in assignments
        }
        results: list[AoiMaskRevision] = []
        for position in selected_positions:
            frame_idx, frame_objects = frame_index.entries[position]
            for obj in frame_objects:
                if not isinstance(obj, dict):
                    continue
                mask_rle = obj.get("mask_rle")
                if not mask_rle:
                    continue
                obj_id = str(obj.get("object_id") or "")
                aoi_id = str(obj.get("class_name") or "")
                assignment = assignment_by_frame.get((obj_id, frame_idx))
                if assignment and assignment.aoi_id:
                    aoi_id = assignment.aoi_id
                results.append(
                    AoiMaskRevision(
                        recording_id=source.recording_id,
                        frame_idx=frame_idx,
                        object_id=obj_id,
                        aoi_id=aoi_id,
                        revision=1,
                        is_active=True,
                        source=MaskSource.AUTO_DETECTION,
                        mask_height=int(obj.get("mask_height") or source.video_height or 1080),
                        mask_width=int(obj.get("mask_width") or source.video_width or 1920),
                        rle_counts=str(mask_rle),
                        run_id=source.mapping_run_id,
                        analysis_source_id=source.analysis_source_id,
                        analysis_source_kind=source.analysis_source_kind,
                    )
                )
        return results

    def _load_v3_assignments(
        self,
        source: ReviewSourceSnapshot,
    ) -> tuple[list[MappingAssignment], list[ReviewFixationView]]:
        """Normalize verified V3 attribution/match rows into fixation records."""
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        v3_run = self._find_v3_run_manifest(
            recording_dir,
            project_id=source.project_id,
            recording_id=source.recording_id,
            mapping_run_id=source.mapping_run_id,
            analysis_source_id=source.analysis_source_id,
        )
        if v3_run is None:
            raise ReviewRevisionValidationError("selected V3 run manifest is missing")
        run_path, run_payload = v3_run
        try:
            index_payload, index_sha256 = read_v3_artifact_index(
                run_path.parent,
                expected_run_id=source.mapping_run_id,
            )
            if index_sha256 != source.mapping_artifact_index_sha256:
                raise ReviewRevisionValidationError(
                    "V3 artifact index changed after the Review source snapshot was created"
                )
            attribution_rows = read_v3_indexed_csv(
                run_path.parent,
                "fixation_attributions.csv",
                index_payload=index_payload,
                expected_run_id=source.mapping_run_id,
            )
            match_rows = read_v3_indexed_csv(
                run_path.parent,
                "fixation_aoi_matches.csv",
                index_payload=index_payload,
                expected_run_id=source.mapping_run_id,
            )
        except V3ReviewArtifactError as error:
            raise ReviewRevisionValidationError(str(error)) from error

        matches_by_index: dict[str, dict[str, str]] = {}
        for row in match_rows:
            index = str(row.get("fixation_index") or "").strip()
            if not index or index in matches_by_index:
                raise ReviewRevisionValidationError(
                    "V3 matching table contains a missing or duplicate fixation index"
                )
            matches_by_index[index] = row
        if not attribution_rows or set(matches_by_index) != {
            str(row.get("fixation_index") or "").strip()
            for row in attribution_rows
        }:
            raise ReviewRevisionValidationError(
                "V3 fixation attribution and matching identities do not agree"
            )

        assignments: list[MappingAssignment] = []
        fixations: list[ReviewFixationView] = []
        seen_fixation_ids: set[str] = set()
        for attribution in attribution_rows:
            index = str(attribution.get("fixation_index") or "").strip()
            if not index:
                raise ReviewRevisionValidationError(
                    "V3 attribution row has no fixation index"
                )
            match = matches_by_index[index]
            fixation_id = str(
                attribution.get("fixation_id")
                or attribution.get("event_id")
                or match.get("fixation_id")
                or match.get("event_id")
                or ""
            ).strip()
            if not fixation_id or fixation_id in seen_fixation_ids:
                raise ReviewRevisionValidationError(
                    "V3 attribution table has a missing or duplicate stable fixation ID"
                )
            match_fixation_id = str(
                match.get("fixation_id") or match.get("event_id") or ""
            ).strip()
            if match_fixation_id and match_fixation_id != fixation_id:
                raise ReviewRevisionValidationError(
                    "V3 attribution and matching rows identify different fixations"
                )
            seen_fixation_ids.add(fixation_id)

            start_frame = self._int_field(attribution, "frame_start", default=-1)
            end_frame = self._int_field(attribution, "frame_end", default=start_frame)
            match_start = self._optional_int(match.get("frame_start"))
            match_end = self._optional_int(match.get("frame_end"))
            if match_start is not None and match_start != start_frame:
                raise ReviewRevisionValidationError(
                    "V3 attribution and match frame starts do not agree"
                )
            if match_end is not None and match_end != end_frame:
                raise ReviewRevisionValidationError(
                    "V3 attribution and match frame ends do not agree"
                )
            if start_frame < 0 or end_frame < start_frame:
                raise ReviewRevisionValidationError("V3 fixation frame range is invalid")
            if source.total_frames and end_frame >= source.total_frames:
                raise ReviewRevisionValidationError(
                    "V3 fixation frame range is outside the selected source"
                )

            status = str(
                match.get("aoi_match_status")
                or attribution.get("aoi_match_status")
                or "NOT_MATCHED"
            ).strip().upper()
            candidate_aoi = str(match.get("aoi_id") or attribution.get("aoi_id") or "").strip()
            aoi_id = (
                candidate_aoi
                if status in self._DISPLAYABLE_AOI_MATCH_STATUSES and candidate_aoi
                else None
            )
            semantic_label = str(
                match.get("aoi_name")
                or attribution.get("semantic_target_label")
                or attribution.get("attribution_label")
                or ""
            ).strip() or None
            confidence = self._optional_float(match.get("match_score"))
            if confidence is None:
                confidence = self._optional_float(attribution.get("match_score"))
            confidence_class = self._confidence_class(
                match.get("confidence") or attribution.get("confidence")
            )
            reason = str(
                match.get("reason")
                or attribution.get("reason")
                or attribution.get("match_reason")
                or ""
            ).strip() or None
            assignment = MappingAssignment(
                object_id="",
                frame_index=start_frame,
                aoi_id=aoi_id,
                assignment_status=MappingAssignmentStatus.AUTO,
                fixation_id=fixation_id,
                event_run_id=None,
                candidate_aoi_ids=(),
                semantic_label=semantic_label,
                source="AUTO_V3",
            )
            assignments.append(assignment)
            fixations.append(
                ReviewFixationView(
                    fixation_id=fixation_id,
                    event_run_id=source.event_run_id,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    onset_us=self._optional_int(attribution.get("onset_us")),
                    offset_us=self._optional_int(attribution.get("offset_us")),
                    x_px=self._optional_float(attribution.get("mean_x")),
                    y_px=self._optional_float(attribution.get("mean_y")),
                    object_ids=(),
                    assignments=(assignment,),
                    automatic_aoi_id=aoi_id,
                    automatic_status=status,
                    automatic_confidence=confidence,
                    automatic_confidence_class=confidence_class,
                    automatic_reason=reason,
                    effective_decision="AUTO",
                    effective_aoi_id=aoi_id,
                    effective_reason=reason,
                    decision_source="AUTO_V3",
                )
            )
        fixations.sort(key=lambda item: (item.start_frame, item.end_frame, item.fixation_id))
        return assignments, fixations

    @classmethod
    def _is_displayable_aoi_match_status(cls, status: object) -> bool:
        """Return whether a matching row may drive an AOI overlay."""
        return str(status or "").strip().upper() in cls._DISPLAYABLE_AOI_MATCH_STATUSES

    def _load_legacy_masks(
        self,
        source: ReviewSourceSnapshot,
        fixations: Sequence[ReviewFixationView],
        assignments: Sequence[MappingAssignment],
        *,
        frames: set[int] | None = None,
    ) -> list[AoiMaskRevision]:
        """Normalize legacy fixation/matching PNGs without altering them.

        The base overlay is retained as ``__fixation__``.  The matching overlay
        is added only for an explicitly matched assignment and shares its
        stable object ID.  This is what makes UNASSIGN remove the AOI label
        while retaining the underlying segmentation for a later manual edit.
        """
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        by_frame: dict[int, ReviewFixationView] = {}
        for fixation in fixations:
            for frame in range(fixation.start_frame, fixation.end_frame + 1):
                by_frame.setdefault(frame, fixation)
        assignment_by_frame = {
            (assignment.object_id, assignment.frame_index): assignment
            for assignment in assignments
        }
        source_provenance = {
            "analysis_source_id": source.analysis_source_id,
            "analysis_source_kind": source.analysis_source_kind,
            "source_video_sha256": source.video_sha256 or None,
            "transfer_run_id": source.transfer_run_id or None,
            "alignment_id": source.alignment_id or None,
            "event_projection_id": source.event_projection_id or None,
        }
        results: list[AoiMaskRevision] = []
        seen: set[tuple[str, str, int]] = set()

        def append_masks(mask_dir: Path, *, mapped: bool, run_id: str | None = None) -> None:
            for frame, path in self._mask_paths(mask_dir).items():
                if frames is not None and frame not in frames:
                    continue
                fixation = by_frame.get(frame)
                if fixation is None:
                    continue
                candidate_assignments = assignments
                if mapped and run_id:
                    run_assignments = tuple(
                        assignment
                        for assignment in assignments
                        if assignment.source == f"legacy:{run_id}"
                    )
                    if run_assignments:
                        candidate_assignments = run_assignments
                object_id = self._fixation_object_for_frame(
                    fixation,
                    candidate_assignments,
                    frame,
                )
                if object_id is None:
                    continue
                assignment = assignment_by_frame.get((object_id, frame))
                if mapped:
                    if assignment is None or assignment.aoi_id is None:
                        continue
                    aoi_id = assignment.aoi_id
                else:
                    aoi_id = "__fixation__"
                key = (aoi_id, object_id, frame)
                if key in seen:
                    continue
                decoded = self._read_png_mask(path)
                if decoded is None:
                    continue
                seen.add(key)
                bbox = mask_to_bbox(decoded)
                centroid = mask_to_centroid(decoded)
                results.append(
                    AoiMaskRevision(
                        recording_id=source.recording_id,
                        frame_idx=frame,
                        aoi_id=aoi_id,
                        object_id=object_id,
                        revision=0,
                        is_active=True,
                        source=MaskSource.AUTO,
                        mask_height=int(decoded.shape[0]),
                        mask_width=int(decoded.shape[1]),
                        rle_counts=encode_mask(decoded),
                        bbox_x=bbox[0] if bbox is not None else None,
                        bbox_y=bbox[1] if bbox is not None else None,
                        bbox_w=bbox[2] if bbox is not None else None,
                        bbox_h=bbox[3] if bbox is not None else None,
                        centroid_x=centroid[0] if centroid is not None else None,
                        centroid_y=centroid[1] if centroid is not None else None,
                        area=mask_area(decoded),
                        run_id=run_id,
                        **source_provenance,
                    )
                )

        def append_canonical_masks(mask_path: Path, *, run_id: str) -> None:
            """Read canonical AOI matching masks when PNG overlays are absent."""
            if not mask_path.is_file():
                return
            # Canonical mask rows were published by an older schema that did
            # not include ``analysis_source_kind``.  The matching run
            # manifest is the trusted source of the complete external
            # lineage; validate it before allowing any row-level omission.
            # This remains fail-closed when the manifest is absent or
            # incomplete, while retaining compatibility with valid legacy
            # canonical tables.
            if source.analysis_source_id != "original_scene":
                run_manifest = self._read_run_json(
                    source_aoi_path(
                        recording_dir,
                        source.analysis_source_id,
                        "aoi_matching",
                        run_id,
                        "run.json",
                    ),
                    "AOI matching",
                )
                self._validate_external_run_provenance(
                    run_manifest,
                    source,
                    label="canonical AOI matching run",
                )
            try:
                rows = pq.read_table(mask_path).to_pylist()
            except Exception:
                return
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                try:
                    frame = int(row.get("frame_idx"))
                except (TypeError, ValueError):
                    continue
                if frames is not None and frame not in frames:
                    continue
                if source.analysis_source_id != "original_scene":
                    # A row only needs to carry the fields its schema
                    # declares.  Any declared value is still compared
                    # exactly; omitted/null fields inherit only from the
                    # already-validated run manifest above.
                    self._validate_external_canonical_mask_row(
                        row,
                        source,
                        label="canonical AOI mask",
                    )
                fixation = by_frame.get(frame)
                aoi_id = str(row.get("aoi_id") or "").strip()
                event_id = str(row.get("event_id") or "").strip()
                rle_counts = str(row.get("rle_counts") or "").strip()
                if fixation is None or not aoi_id or not rle_counts:
                    continue
                expected_fixation_id = (
                    f"{source.event_run_id}:{event_id}" if event_id else ""
                )
                candidates = [
                    assignment
                    for assignment in assignments
                    if assignment.frame_index == frame
                    and assignment.aoi_id == aoi_id
                    and (
                        not expected_fixation_id
                        or assignment.fixation_id in {
                            expected_fixation_id,
                            event_id,
                        }
                        or str(assignment.fixation_id or "").endswith(f":{event_id}")
                    )
                ]
                if not candidates:
                    continue
                assignment = candidates[0]
                object_id = assignment.object_id
                key = (aoi_id, object_id, frame)
                if key in seen:
                    continue
                try:
                    mask_height = int(row.get("mask_height") or 0)
                    mask_width = int(row.get("mask_width") or 0)
                except (TypeError, ValueError):
                    continue
                if mask_height <= 0 or mask_width <= 0:
                    continue
                try:
                    mask_source = MaskSource(str(row.get("mask_source") or "AUTO").upper())
                except ValueError:
                    mask_source = MaskSource.AUTO
                try:
                    frame_time_us = (
                        int(row["frame_time_us"])
                        if row.get("frame_time_us") is not None
                        else None
                    )
                    frame_pts = (
                        int(row["frame_pts"])
                        if row.get("frame_pts") is not None
                        else None
                    )
                except (TypeError, ValueError):
                    frame_time_us = None
                    frame_pts = None
                seen.add(key)
                results.append(
                    AoiMaskRevision(
                        recording_id=source.recording_id,
                        frame_idx=frame,
                        aoi_id=aoi_id,
                        object_id=object_id,
                        frame_time_us=frame_time_us,
                        frame_pts=frame_pts,
                        revision=0,
                        is_active=True,
                        source=mask_source,
                        mask_height=mask_height,
                        mask_width=mask_width,
                        rle_counts=rle_counts,
                        bbox_x=self._optional_int(row.get("bbox_x")),
                        bbox_y=self._optional_int(row.get("bbox_y")),
                        bbox_w=self._optional_int(row.get("bbox_w")),
                        bbox_h=self._optional_int(row.get("bbox_h")),
                        centroid_x=self._optional_float(row.get("centroid_x")),
                        centroid_y=self._optional_float(row.get("centroid_y")),
                        area=int(row.get("area") or 0),
                        run_id=run_id,
                        **source_provenance,
                    )
                )

        append_masks(
            source_aoi_path(
                recording_dir,
                source.analysis_source_id,
                "fixation_attribution",
                source.base_fixation_run_id,
                "overlay_masks",
            ),
            mapped=False,
            run_id=source.base_fixation_run_id,
        )
        for matching_run_id in source.matching_run_ids:
            append_canonical_masks(
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "masks.parquet",
                ),
                run_id=matching_run_id,
            )
            append_masks(
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "aoi_masks",
                ),
                mapped=True,
                run_id=matching_run_id,
            )
        return results

    @staticmethod
    def _fixation_object_for_frame(
        fixation: ReviewFixationView,
        assignments: Sequence[MappingAssignment],
        frame: int,
    ) -> str | None:
        candidates = [
            assignment.object_id
            for assignment in assignments
            if assignment.fixation_id == fixation.fixation_id and assignment.frame_index == frame
        ]
        if candidates:
            return candidates[0]
        return fixation.object_ids[0] if fixation.object_ids else None

    @staticmethod
    def _mask_frames(mask_dir: Path) -> tuple[int, ...]:
        return tuple(ReviewRevisionService._mask_paths(mask_dir))

    @staticmethod
    def _canonical_matching_mask_frames(path: Path) -> tuple[int, ...]:
        """Read frame indexes from a canonical AOI matching table.

        Matching PNGs are optional in newer runs; the parquet table is the
        durable mask source in that layout.  A malformed optional table is
        treated as unavailable so the legacy best-frame fallback remains
        readable and diagnostics stay at the source validation boundary.
        """
        if not path.is_file():
            return ()
        try:
            rows = pq.read_table(path, columns=["frame_idx"]).to_pylist()
        except Exception:
            return ()
        frames: set[int] = set()
        for row in rows:
            try:
                frames.add(int(row.get("frame_idx")))
            except (AttributeError, TypeError, ValueError):
                continue
        return tuple(sorted(frames))

    @staticmethod
    def _mask_paths(mask_dir: Path) -> dict[int, Path]:
        if not mask_dir.is_dir():
            return {}
        paths: dict[int, Path] = {}
        for path in sorted(mask_dir.glob("frame_*.png")):
            try:
                paths[int(path.stem.rsplit("_", 1)[1])] = path
            except (IndexError, ValueError):
                continue
        return paths

    @staticmethod
    def _read_png_mask(path: Path) -> np.ndarray | None:
        try:
            with Image.open(path) as image:
                mask = np.asarray(image.convert("L"), dtype=np.uint8)
        except (OSError, ValueError):
            return None
        if mask.ndim != 2 or not np.any(mask):
            return None
        return (mask > 0).astype(np.uint8)

    def _apply_version_delta(
        self,
        source: ReviewSourceSnapshot,
        version: MappingVersion,
        masks: list[AoiMaskRevision],
        track_states: list[AoiTrackState],
        assignments: list[MappingAssignment],
        *,
        fixations: Sequence[ReviewFixationView] = (),
    ) -> tuple[list[AoiMaskRevision], list[AoiTrackState], list[MappingAssignment]]:
        delta_path = self._artifact_file(source, version, self._DELTA_FILENAME)
        if not delta_path.is_file():
            # A recompute child may be a complete snapshot with no sparse
            # assignment file.  Preserve its table if present and otherwise
            # inherit the parent; do not infer from artifact timestamps.
            child_masks = self._read_models(
                self._artifact_file(source, version, "masks.parquet"), AoiMaskRevision
            )
            child_states = self._read_models(
                self._artifact_file(source, version, "track_state.parquet"), AoiTrackState
            )
            return child_masks or masks, child_states or track_states, assignments
        try:
            payload = json.loads(delta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as error:
            raise ReviewRevisionValidationError(f"review delta is unreadable: {delta_path}") from error
        delta_snapshot_hash = str(payload.get("source_snapshot_hash") or "").strip()
        if delta_snapshot_hash and delta_snapshot_hash != source.snapshot_hash:
            delta_bundle_hash = str(payload.get("source_bundle_hash") or "").strip()
            bundle_matches = bool(
                delta_bundle_hash
                and source.source_bundle_hash
                and delta_bundle_hash == source.source_bundle_hash
            )
            provenance_matches = (
                payload.get("recording_id", source.recording_id) == source.recording_id
                and payload.get("mapping_run_id", source.mapping_run_id) == source.mapping_run_id
            )
            manifest_matches = False
            try:
                manifest_path = self._artifact_file(source, version, "manifest.json")
                if manifest_path.is_file():
                    manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                    manifest_hash = str(manifest_payload.get("source_snapshot_hash") or "").strip()
                    manifest_matches = bool(manifest_hash and manifest_hash == delta_snapshot_hash)
            except Exception:
                pass
            if not ((bundle_matches or manifest_matches) and provenance_matches):
                raise ReviewRevisionValidationError("review delta source snapshot does not match")
        # Review stages contain a complete child projection when a rebuild has
        # materialized legacy masks or produced new propagated masks.  Read it
        # before applying assignment tombstones so the effective snapshot uses
        # the child artifact while still inheriting legacy rows for an empty
        # UNASSIGN projection.
        child_masks = self._read_models(
            self._artifact_file(source, version, "masks.parquet"), AoiMaskRevision
        )
        child_states = self._read_models(
            self._artifact_file(source, version, "track_state.parquet"), AoiTrackState
        )
        resolved_masks = child_masks or masks
        resolved_track_states = child_states or track_states
        updated_assignments = list(assignments)
        operations = payload.get("operations", [])
        if not isinstance(operations, list):
            raise ReviewRevisionValidationError("review delta operations must be a list")
        for operation in operations:
            if not isinstance(operation, Mapping):
                raise ReviewRevisionValidationError("review delta operation must be an object")
            operation_type = operation.get("operation")
            if operation_type in {
                ReviewEditType.UNASSIGN.value,
                ReviewEditType.REBUILD.value,
            }:
                object_id = str(operation.get("object_id", "")).strip()
                ranges = FrameRangeSelection(
                    ranges=tuple(tuple(item) for item in operation.get("ranges", [])),
                    event_run_id=source.event_run_id,
                    source_fingerprint=source.snapshot_hash,
                    total_frames=source.total_frames,
                )
                target_aoi_id = (
                    str(operation.get("target_aoi_id") or "").strip()
                    if operation_type == ReviewEditType.REBUILD.value
                    else None
                )
                if operation_type == ReviewEditType.REBUILD.value and not target_aoi_id:
                    raise ReviewRevisionValidationError(
                        "REBUILD delta requires a target AOI"
                    )
                for index, assignment in enumerate(updated_assignments):
                    if assignment.object_id == object_id and ranges.contains(assignment.frame_index):
                        updated_assignments[index] = assignment.model_copy(
                            update={
                                "aoi_id": target_aoi_id,
                                "assignment_status": (
                                    MappingAssignmentStatus.MANUAL_UNASSIGNED
                                    if operation_type == ReviewEditType.UNASSIGN.value
                                    else MappingAssignmentStatus.MANUAL
                                ),
                                "source": (
                                    assignment.source
                                    if operation_type == ReviewEditType.UNASSIGN.value
                                    else "review_rebuild"
                                ),
                            }
                        )
                if operation_type == ReviewEditType.REBUILD.value:
                    existing_keys = {
                        (item.object_id, item.frame_index)
                        for item in updated_assignments
                    }
                    requested_fixation_ids = {
                        str(item).strip()
                        for item in operation.get("fixation_ids", [])
                        if str(item).strip()
                    }
                    for start, end in ranges.ranges:
                        for frame_index in range(start, end + 1):
                            key = (object_id, frame_index)
                            if key in existing_keys:
                                continue
                            fixation_id = next(
                                (
                                    fixation.fixation_id
                                    for fixation in fixations
                                    if fixation.fixation_id in requested_fixation_ids
                                    and fixation.start_frame <= frame_index <= fixation.end_frame
                                ),
                                None,
                            )
                            if fixation_id is None:
                                continue
                            updated_assignments.append(
                                MappingAssignment(
                                    object_id=object_id,
                                    frame_index=frame_index,
                                    aoi_id=target_aoi_id,
                                    assignment_status=MappingAssignmentStatus.MANUAL,
                                    fixation_id=fixation_id,
                                    event_run_id=source.event_run_id,
                                    candidate_aoi_ids=(target_aoi_id,),
                                    source="review_rebuild",
                                )
                            )
                            existing_keys.add(key)
            elif operation_type in {
                ReviewEditType.ASSIGN_FIXATION_AOI.value,
                ReviewEditType.UNASSIGN_FIXATION_AOI.value,
                ReviewEditType.MARK_NON_FIXATION.value,
                ReviewEditType.RESTORE_AUTO_DECISION.value,
            }:
                updated_assignments = self._apply_fixation_decision_operation(
                    updated_assignments,
                    fixations,
                    operation_type=operation_type,
                    operation=operation,
                    event_run_id=source.event_run_id,
                )
            else:
                raise ReviewRevisionValidationError(
                    f"unsupported review delta operation: {operation_type}"
                )
        return resolved_masks, resolved_track_states, updated_assignments

    @classmethod
    def _apply_fixation_decision_operation(
        cls,
        assignments: Sequence[MappingAssignment],
        fixations: Sequence[ReviewFixationView],
        *,
        operation_type: str,
        operation: Mapping[str, Any],
        event_run_id: str | None,
    ) -> list[MappingAssignment]:
        """Apply one fixation-keyed decision to an assignment list.

        Shared by the immutable delta replay and the Review stage writer so a
        child version's effective table can never disagree with what replaying
        its own delta produces.
        """

        updated_assignments = list(assignments)
        fixation_id = str(operation.get("fixation_id") or "").strip()
        if not fixation_id:
            raise ReviewRevisionValidationError(
                "fixation decision delta requires fixation_id"
            )
        requested_fixation_ids = {
            str(item).strip()
            for item in operation.get("fixation_ids", [])
            if str(item).strip()
        }
        if requested_fixation_ids and fixation_id not in requested_fixation_ids:
            raise ReviewRevisionValidationError(
                "fixation decision delta identity does not match its selection"
            )
        target_aoi_id = str(operation.get("target_aoi_id") or "").strip() or None
        automatic_aoi_id = str(operation.get("automatic_aoi_id") or "").strip() or None
        for index, assignment in enumerate(updated_assignments):
            if assignment.fixation_id != fixation_id:
                continue
            if operation_type == ReviewEditType.MARK_NON_FIXATION.value:
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": None,
                        "assignment_status": MappingAssignmentStatus.MANUAL_NON_FIXATION,
                        "source": "review_fixation_decision",
                    }
                )
            elif operation_type == ReviewEditType.UNASSIGN_FIXATION_AOI.value:
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": None,
                        "assignment_status": MappingAssignmentStatus.MANUAL_UNASSIGNED,
                        "candidate_aoi_ids": (),
                        "source": "review_fixation_decision",
                    }
                )
            elif operation_type == ReviewEditType.ASSIGN_FIXATION_AOI.value:
                if not target_aoi_id:
                    raise ReviewRevisionValidationError(
                        "ASSIGN_FIXATION_AOI delta requires target AOI"
                    )
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": target_aoi_id,
                        "assignment_status": MappingAssignmentStatus.MANUAL,
                        "candidate_aoi_ids": (target_aoi_id,),
                        "source": "review_fixation_decision",
                    }
                )
            else:
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": automatic_aoi_id,
                        "assignment_status": MappingAssignmentStatus.AUTO,
                        "candidate_aoi_ids": (
                            (automatic_aoi_id,) if automatic_aoi_id else ()
                        ),
                        "source": "AUTO_V3",
                    }
                )
        # A V3 fixation result may not have a matching object row.
        # Materialize one stable fixation row per frame only in the
        # immutable child projection; the raw V3 artifact is untouched.
        existing_keys = {
            (item.fixation_id, item.frame_index)
            for item in updated_assignments
        }
        fixation = next(
            (item for item in fixations if item.fixation_id == fixation_id),
            None,
        )
        if fixation is None:
            raise ReviewRevisionValidationError(
                "fixation decision references an unknown fixation"
            )
        if operation_type == ReviewEditType.MARK_NON_FIXATION.value:
            materialized_aoi = None
            materialized_status = MappingAssignmentStatus.MANUAL_NON_FIXATION
            materialized_source = "review_fixation_decision"
        elif operation_type == ReviewEditType.UNASSIGN_FIXATION_AOI.value:
            materialized_aoi = None
            materialized_status = MappingAssignmentStatus.MANUAL_UNASSIGNED
            materialized_source = "review_fixation_decision"
        elif operation_type == ReviewEditType.ASSIGN_FIXATION_AOI.value:
            materialized_aoi = target_aoi_id
            materialized_status = MappingAssignmentStatus.MANUAL
            materialized_source = "review_fixation_decision"
        else:
            materialized_aoi = automatic_aoi_id
            materialized_status = MappingAssignmentStatus.AUTO
            materialized_source = "AUTO_V3"
        for frame_index in range(fixation.start_frame, fixation.end_frame + 1):
            key = (fixation_id, frame_index)
            if key in existing_keys:
                continue
            updated_assignments.append(
                MappingAssignment(
                    object_id="",
                    frame_index=frame_index,
                    aoi_id=materialized_aoi,
                    assignment_status=materialized_status,
                    fixation_id=fixation_id,
                    event_run_id=event_run_id,
                    candidate_aoi_ids=(
                        (materialized_aoi,) if materialized_aoi else ()
                    ),
                    source=materialized_source,
                )
            )
            existing_keys.add(key)
        return updated_assignments

    # ------------------------------------------------------------------
    # Filesystem helpers
    # ------------------------------------------------------------------
    def _recording_dir(self, project_id: str, recording_id: str) -> Path:
        return self._store.recording_path(project_id, recording_id)

    @staticmethod
    def _read_run_json(path: Path, kind: str) -> dict:
        if not path.is_file():
            raise ReviewRevisionValidationError(f"{kind} run manifest is missing: {path}")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as error:
            raise ReviewRevisionValidationError(f"{kind} run manifest is unreadable: {path}") from error
        if not isinstance(payload, dict):
            raise ReviewRevisionValidationError(f"{kind} run manifest must be an object")
        return payload

    @staticmethod
    def _validate_run_identity(
        payload: Mapping[str, object],
        *,
        project_id: str,
        recording_id: str,
        expected_run_id: str,
        expected_status: str,
    ) -> None:
        if payload.get("run_id") != expected_run_id:
            raise ReviewRevisionValidationError("run manifest ID does not match the selected run")
        if payload.get("project_id") != project_id or payload.get("recording_id") != recording_id:
            raise ReviewRevisionValidationError("run manifest identity does not match the selected recording")
        if str(payload.get("status", "")).upper() != expected_status:
            raise ReviewRevisionValidationError("selected mapping source is not completed")

    @staticmethod
    def _validate_run_video_hash(payload: Mapping[str, object], video_sha256: str) -> None:
        declared = payload.get("source_video_sha256_before") or payload.get("source_video_sha256")
        if declared not in (None, "", video_sha256):
            raise ReviewRevisionValidationError("mapping source video hash does not match the recording")

    @staticmethod
    def _external_source_provenance(source) -> dict[str, str]:
        """Return the immutable seven-field Sync lineage for ``source``."""
        return {
            "analysis_source_id": str(
                getattr(source, "source_id", "")
                or getattr(source, "analysis_source_id", "")
                or ""
            ),
            "analysis_source_kind": str(
                getattr(source, "kind", "")
                or getattr(source, "analysis_source_kind", "")
                or ""
            ),
            "source_video_sha256": str(getattr(source, "video_sha256", "") or ""),
            "transfer_run_id": str(getattr(source, "transfer_run_id", "") or ""),
            "alignment_id": str(getattr(source, "alignment_id", "") or ""),
            "event_projection_id": str(getattr(source, "event_projection_id", "") or ""),
            "source_manifest_sha256": str(
                getattr(source, "manifest_sha256", "")
                or getattr(source, "source_manifest_sha256", "")
                or ""
            ),
        }

    @classmethod
    def _validate_external_run_provenance(
        cls,
        payload: Mapping[str, object],
        source,
        *,
        label: str,
    ) -> None:
        """Require every external upstream run to carry the same Sync lineage.

        ``analysis_source_id`` and a video hash alone are not sufficient: a
        run can be copied between two Sync bundles that happen to use the
        same action video.  Review snapshots therefore validate the complete
        transfer/alignment/projection and source-manifest IDs before they can
        become the parent of a revision.
        """
        expected = cls._external_source_provenance(source)
        for field, expected_value in expected.items():
            actual = str(payload.get(field) or "").strip()
            if not expected_value or actual != expected_value:
                raise ReviewRevisionValidationError(
                    f"{label} run provenance field '{field}' is missing or does not match the selected external source"
                )

    @classmethod
    def _validate_external_canonical_mask_row(
        cls,
        payload: Mapping[str, object],
        source,
        *,
        label: str,
    ) -> None:
        """Validate only provenance fields declared by a canonical mask row.

        The matching run manifest has already been validated as the complete
        seven-field source contract.  Canonical mask schemas may legitimately
        omit a field (notably ``analysis_source_kind``), so omitted/null row
        fields are inherited from that trusted manifest.  A value that is
        present is never treated as equal merely because the manifest is
        valid; it must match the selected source exactly.
        """
        expected = cls._external_source_provenance(source)
        for field, expected_value in expected.items():
            if not expected_value:
                raise ReviewRevisionValidationError(
                    f"{label} provenance field '{field}' is missing or does not match the selected external source"
                )
            actual = str(payload.get(field) or "").strip()
            if actual and actual != expected_value:
                raise ReviewRevisionValidationError(
                    f"{label} provenance field '{field}' is missing or does not match the selected external source"
                )

    @staticmethod
    def _read_source_entries(recording_dir: Path) -> tuple[ReviewSourceArtifact, ...]:
        manifest_path = recording_dir / "source_files.json"
        if manifest_path.is_file():
            try:
                manifest = SourceFilesManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
            except Exception as error:
                raise ReviewRevisionValidationError("source_files.json is unreadable") from error
            return tuple(
                ReviewSourceArtifact(
                    relative_path=f"source/{item.relative_path}",
                    sha256=item.sha256,
                    size_bytes=item.size_bytes,
                    file_kind=item.file_kind,
                )
                for item in sorted(manifest.root, key=lambda item: item.relative_path)
            )
        source_dir = recording_dir / "source"
        if not source_dir.is_dir():
            raise ReviewRevisionValidationError("recording source directory is missing")
        entries: list[ReviewSourceArtifact] = []
        for path in sorted(item for item in source_dir.rglob("*") if item.is_file()):
            entries.append(
                ReviewSourceArtifact(
                    relative_path=path.relative_to(recording_dir).as_posix(),
                    sha256=ReviewRevisionService._sha256_file(path),
                    size_bytes=path.stat().st_size,
                    file_kind="source",
                )
            )
        return tuple(entries)

    def _external_source_entries(
        self,
        recording_dir: Path,
        source,
    ) -> tuple[ReviewSourceArtifact, ...]:
        """Materialize the immutable file set behind one Sync source.

        The catalog has already validated the manifest, READY marker, input
        video checksum, and published transfer checksums.  Review still pins
        the concrete files in its own source snapshot so a later revision
        cannot silently resolve another run or an original-scene file.
        """
        workspace = self._store.workspace_root.resolve()
        candidates: list[tuple[str, Path, str]] = []
        directory_manifests: list[tuple[str, str, int, str]] = []

        def add(relative_hint: str, value, file_kind: str) -> None:
            if not value:
                return
            path = Path(str(value)).expanduser()
            try:
                resolved = path.resolve()
                resolved.relative_to(workspace)
            except (OSError, ValueError) as error:
                raise ReviewRevisionValidationError(
                    "external source artifact is outside the configured workspace"
                ) from error
            if not resolved.exists():
                raise ReviewRevisionValidationError(
                    f"external source artifact is missing: {resolved}"
                )
            try:
                relative = resolved.relative_to(recording_dir.resolve()).as_posix()
            except ValueError:
                relative = resolved.relative_to(workspace).as_posix()
            # The hint is only used to keep the manifest role recognizable;
            # the path remains canonical and content-addressed below.
            relative = relative or relative_hint
            if resolved.is_dir():
                # Directory artifacts (currently event_input/) are part of the
                # published source contract.  Represent both a deterministic
                # tree manifest and its child files, so Review can detect a
                # changed/missing member without treating the directory as a
                # missing regular file.
                tree_rows: list[dict[str, object]] = []
                for child in sorted(
                    item for item in resolved.rglob("*") if item.is_file()
                ):
                    child_resolved = child.resolve()
                    try:
                        child_resolved.relative_to(workspace)
                    except (OSError, ValueError) as error:
                        raise ReviewRevisionValidationError(
                            "external source directory contains an artifact outside the configured workspace"
                        ) from error
                    child_relative = (
                        child_resolved.relative_to(recording_dir.resolve()).as_posix()
                        if child_resolved.is_relative_to(recording_dir.resolve())
                        else child_resolved.relative_to(workspace).as_posix()
                    )
                    child_sha = self._sha256_file(child_resolved)
                    child_size = child_resolved.stat().st_size
                    tree_rows.append(
                        {
                            "relative_path": child_relative,
                            "sha256": child_sha,
                            "size_bytes": child_size,
                        }
                    )
                    candidates.append(
                        (
                            child_relative,
                            child_resolved,
                            f"{file_kind}:file",
                        )
                    )
                directory_manifests.append(
                    (
                        relative,
                        self._canonical_hash(tree_rows),
                        sum(int(row["size_bytes"]) for row in tree_rows),
                        file_kind,
                    )
                )
                return
            candidates.append((relative, resolved, file_kind))

        source_video_path = getattr(source, "video_path", None)
        source_video_sha = str(getattr(source, "video_sha256", "") or "").strip()
        if source_video_path and len(source_video_sha) == 64 and all(c in "0123456789abcdef" for c in source_video_sha.lower()):
            try:
                resolved_video = Path(str(source_video_path)).resolve()
                video_stat = resolved_video.stat()
                with _FILE_SHA256_LOCK:
                    _FILE_SHA256_CACHE[(str(resolved_video), int(video_stat.st_mtime_ns), int(video_stat.st_size))] = source_video_sha.lower()
            except OSError:
                pass

        add("source_manifest.json", getattr(source, "manifest_path", None), "analysis_source_manifest")
        add("external_video", getattr(source, "video_path", None), "external_video")
        for key, value in sorted(
            dict(getattr(source, "artifact_paths", {}) or {}).items()
        ):
            add(str(key), value, f"sync_artifact:{key}")

        unique: dict[str, ReviewSourceArtifact] = {}

        def upsert(
            relative: str,
            sha256: str,
            size_bytes: int,
            file_kind: str,
        ) -> None:
            """Merge roles for one canonical path without overwriting them."""

            existing = unique.get(relative)
            if existing is None:
                unique[relative] = ReviewSourceArtifact(
                    relative_path=relative,
                    sha256=sha256,
                    size_bytes=size_bytes,
                    file_kind=file_kind,
                )
                return
            if existing.sha256 != sha256 or int(existing.size_bytes) != int(size_bytes):
                raise ReviewRevisionValidationError(
                    f"external source artifact path has conflicting content: {relative}"
                )
            roles = sorted(
                set(str(existing.file_kind).split("|"))
                | set(str(file_kind).split("|"))
            )
            unique[relative] = ReviewSourceArtifact(
                relative_path=relative,
                sha256=existing.sha256,
                size_bytes=existing.size_bytes,
                file_kind="|".join(role for role in roles if role),
            )

        for relative, path, file_kind in candidates:
            upsert(
                relative,
                self._sha256_file(path),
                path.stat().st_size,
                file_kind,
            )
        for relative, digest, size_bytes, file_kind in directory_manifests:
            upsert(
                relative,
                digest,
                size_bytes,
                f"{file_kind}:manifest",
            )

        def has_role(role: str) -> bool:
            return any(
                role in str(item.file_kind).split("|")
                for item in unique.values()
            )

        if not has_role("external_video"):
            raise ReviewRevisionValidationError("external source has no readable video artifact")
        if not has_role("analysis_source_manifest"):
            raise ReviewRevisionValidationError("external source has no readable manifest artifact")
        return tuple(sorted(unique.values(), key=lambda item: item.relative_path))

    @staticmethod
    def _hash_source_entries(entries: Iterable[ReviewSourceArtifact]) -> str:
        canonical = [
            {
                "relative_path": item.relative_path,
                "sha256": item.sha256,
                "size_bytes": item.size_bytes,
                "file_kind": item.file_kind,
            }
            for item in sorted(entries, key=lambda item: item.relative_path)
        ]
        return ReviewRevisionService._canonical_hash(canonical)

    @staticmethod
    def _source_video_hash(
        recording_dir: Path,
        entries: Sequence[ReviewSourceArtifact],
    ) -> str:
        video_entry = next((item for item in entries if item.relative_path == "source/sceneview.mp4"), None)
        if video_entry is not None and video_entry.sha256:
            return video_entry.sha256
        video_path = recording_dir / "source" / "sceneview.mp4"
        if not video_path.is_file():
            raise ReviewRevisionValidationError("sceneview.mp4 is missing from the selected source")
        return ReviewRevisionService._sha256_file(video_path)

    def _artifact_file(
        self,
        source: ReviewSourceSnapshot,
        version: MappingVersion,
        filename: str,
    ) -> Path:
        return self._mapping_versions.artifact_file(
            source.project_id,
            source.recording_id,
            version.version_id,
            filename,
        )

    def _read_models(self, path: Path, model_cls):
        if not path.is_file():
            return []
        try:
            return [model_cls.model_validate(row) for row in pq.read_table(path).to_pylist()]
        except Exception as error:
            raise ReviewRevisionValidationError(f"mapping artifact is unreadable: {path}") from error

    def _find_batch(self, project_id: str, recording_id: str, batch_id: str) -> ReviewBatch:
        batch = self._version_store.get_review_batch(project_id, recording_id, batch_id)
        if batch is None:
            raise ReviewRevisionValidationError(f"review batch '{batch_id}' was not found")
        return batch

    @staticmethod
    def _review_commit_idempotency_key(batch: ReviewBatch, recording_id: str) -> str:
        """Return the same per-recording key used by ``execute_batch``."""
        return (
            f"{batch.idempotency_key}:{recording_id}"
            if batch.idempotency_key
            else f"review-batch:{batch.batch_id}:{recording_id}"
        )

    def _recording_ids_for_project(self, project_id: str) -> tuple[str, ...]:
        project_dir = self._store.project_path(project_id)
        recordings_dir = project_dir / "recordings"
        if not recordings_dir.is_dir():
            return ()
        recording_ids: list[str] = []
        for path in sorted(recordings_dir.iterdir()):
            if not path.is_dir() or not (path / "manifest.json").is_file():
                continue
            try:
                manifest = self._store.read_json_model(path / "manifest.json", RecordingManifest)
            except Exception:
                continue
            if manifest.project_id == project_id and manifest.recording_id == path.name:
                recording_ids.append(path.name)
        return tuple(recording_ids)

    @staticmethod
    def _int_field(row: Mapping[str, str], field: str, *, default: int) -> int:
        value = str(row.get(field, "")).strip()
        if not value:
            return default
        try:
            return int(float(value))
        except ValueError as error:
            raise ReviewRevisionValidationError(f"mapping artifact field '{field}' is not an integer") from error

    @staticmethod
    def _optional_int(value: object) -> int | None:
        try:
            return int(float(str(value))) if str(value).strip() else None
        except ValueError:
            return None

    @staticmethod
    def _optional_float(value: object) -> float | None:
        try:
            return float(str(value)) if str(value).strip() else None
        except ValueError:
            return None

    @staticmethod
    def _confidence_class(value: object) -> str | None:
        """Return V3's confidence category, or None when no category exists.

        The category is authoritative evidence and must never be derived from
        a match score; unknown or missing values stay "no confidence data".
        """
        text = str(value or "").strip().upper()
        return text if text in {"HIGH", "MEDIUM", "LOW"} else None

    @staticmethod
    def _canonical_hash(payload: object) -> str:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _sha256_file(path: Path) -> str:
        cache_key: tuple[str, int, int] | None = None
        try:
            resolved = Path(path).resolve()
            stat = resolved.stat()
            cache_key = (str(resolved), int(stat.st_mtime_ns), int(stat.st_size))
        except OSError:
            cache_key = None

        if cache_key is not None:
            with _FILE_SHA256_LOCK:
                cached = _FILE_SHA256_CACHE.get(cache_key)
                if cached is not None:
                    return cached

        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        result = digest.hexdigest()

        if cache_key is not None:
            with _FILE_SHA256_LOCK:
                if len(_FILE_SHA256_CACHE) >= _MAX_FILE_SHA256_ENTRIES:
                    _FILE_SHA256_CACHE.pop(next(iter(_FILE_SHA256_CACHE)))
                _FILE_SHA256_CACHE[cache_key] = result
        return result

    @staticmethod
    def _now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()
