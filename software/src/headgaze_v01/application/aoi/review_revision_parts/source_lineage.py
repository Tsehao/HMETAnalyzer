"""Source snapshot construction and version lineage for ReviewRevisionService.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence
from headgaze_v01.application.aoi.models import (
    MappingVersion,
    ReviewSourceArtifact,
    ReviewSourceSnapshot,
)
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_dirs, source_aoi_path
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.domain.manifests import RecordingManifest
from headgaze_v01.application.aoi.review_revision_parts._shared import (
    _FILE_SHA256_CACHE,
    _FILE_SHA256_LOCK,
)
from headgaze_v01.application.aoi.review_revision_parts._types import ReviewRevisionValidationError


class SourceLineageMixin:
    """Source snapshot construction and version lineage for ReviewRevisionService."""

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
