"""Legacy V3 and Composite run discovery, run-manifest validation and provenance.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping, Sequence
from headgaze_v01.application.aoi.models import MappingVersion, ReviewSourceSnapshot
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_dirs
from headgaze_v01.application.aoi.v3_review_artifacts import (
    V3ReviewArtifactError,
    read_v3_artifact_index,
    read_v3_indexed_csv,
)
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.domain.manifests import RecordingManifest
from headgaze_v01.application.aoi.review_revision_parts._shared import _read_composite_run_manifest
from headgaze_v01.application.aoi.review_revision_parts._types import ReviewRevisionValidationError


class LegacySourceDiscoveryMixin:
    """Legacy V3 and Composite run discovery, run-manifest validation and provenance."""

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
