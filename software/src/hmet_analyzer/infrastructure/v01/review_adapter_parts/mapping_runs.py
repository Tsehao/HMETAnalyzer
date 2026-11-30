"""Mapping run listing and weighted run manifest reads.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
from headgaze_v01.api.errors import HeadGazeError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.infrastructure.v01.review_adapter_parts._shared import _read_run_manifest


class MappingRunsMixin:
    """Mapping run listing and weighted run manifest reads."""

    def list_mapping_runs(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str | None = None,
    ) -> list[str]:
        """Discover mapping identities, with the version-graph source last.

        Review's current-page compatibility path historically selected the
        last returned identity as its default source.  A recording can have
        several completed AOI matching attempts, however, and lexical order
        is not a provenance rule.  Keep every completed identity available to
        legacy callers, but place identities referenced by the persisted
        Review graph after the historical identities so that the default
        remains the graph-backed source.  The graph is the only source that
        can carry Review lineage and published-version state.
        ``analysis_source_id`` is an optional source pin for post-Sync Review.
        When present, an artifact without an exact source declaration is not
        selectable; this prevents an external video from displaying a
        scene-space mapping run merely because both live under one recording.
        """
        try:
            aoi_dir = self._engine.recording_path(project_id, recording_id) / "derived" / "aoi"
            run_ids: set[str] = set()
            run_created_at: dict[str, str] = {}
            run_source_ids: dict[str, set[str]] = {}
            graph_mapping_run_ids: set[str] = set()

            def register_run(run_id: str, run_json: Path) -> None:
                run_ids.add(run_id)
                try:
                    payload = json.loads(run_json.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    return
                if not isinstance(payload, dict):
                    return
                source_set = run_source_ids.setdefault(run_id, set())
                source_id = (
                    str(payload.get("analysis_source_id") or "original_scene").strip()
                    or "original_scene"
                )
                source_set.add(source_id)
                transfer_run_id = str(payload.get("transfer_run_id") or "").strip()
                if transfer_run_id:
                    source_set.add(transfer_run_id)
                    source_set.add(f"sync:{transfer_run_id}")
                    if transfer_run_id.startswith("sync_"):
                        source_set.add(f"sync:{transfer_run_id[5:]}")
                if source_id.startswith("sync:"):
                    source_set.add(source_id[5:])
                if "sources" in run_json.parts:
                    try:
                        sources_idx = run_json.parts.index("sources")
                        if sources_idx + 1 < len(run_json.parts):
                            source_dir_name = run_json.parts[sources_idx + 1]
                            source_set.add(source_dir_name)
                    except (ValueError, IndexError):
                        pass
                created_at = str(payload.get("created_at_utc") or "").strip()
                if created_at and created_at > run_created_at.get(run_id, ""):
                    run_created_at[run_id] = created_at

            for path in (aoi_dir / "runs").glob("*.json") if (aoi_dir / "runs").exists() else ():
                run_id = self._completed_mapping_run_id(path, path.stem)
                if run_id:
                    register_run(run_id, path)
            tracking_runs = aoi_dir / "tracking_runs"
            if tracking_runs.exists():
                for run_dir in tracking_runs.iterdir():
                    run_json = run_dir / "run.json"
                    if not run_json.is_file():
                        continue
                    run_id = self._completed_mapping_run_id(run_json, run_dir.name)
                    if run_id:
                        register_run(run_id, run_json)
            # Sync-derived tracking runs live in an isolated source namespace
            # so they cannot overwrite the original-scene flat artifacts.
            # They are still valid Review mapping identities and must remain
            # discoverable through the V01 port.  Do not infer a run from a
            # parquet file alone: require the completed run manifest just as
            # the legacy paths do.
            sources_root = aoi_dir / "sources"
            if sources_root.exists():
                for source_dir in sources_root.iterdir():
                    if not source_dir.is_dir():
                        continue
                    for path in (source_dir / "runs").glob("*.json") if (source_dir / "runs").exists() else ():
                        run_id = self._completed_mapping_run_id(path, path.stem)
                        if run_id:
                            register_run(run_id, path)
                    source_tracking_runs = source_dir / "tracking_runs"
                    if source_tracking_runs.exists():
                        for run_dir in source_tracking_runs.iterdir():
                            run_json = run_dir / "run.json"
                            if not run_json.is_file():
                                continue
                            run_id = self._completed_mapping_run_id(run_json, run_dir.name)
                            if run_id:
                                register_run(run_id, run_json)
                    # Source-pinned AOI Define runs share the same namespace
                    # as tracking.  Discover them here as well so the Review
                    # selector can pass an exact external mapping identity to
                    # the V01 revision service; never infer one from a flat
                    # original-scene directory.
                    for run_json in self._iter_weighted_mapping_run_manifests(source_dir):
                        run_id = self._completed_mapping_run_id(
                            run_json,
                            run_json.parent.name,
                        )
                        if run_id:
                            register_run(run_id, run_json)
                    for directory_name in (
                        "fixation_attribution",
                        "fixation_attribution_runs",
                        "aoi_matching",
                    ):
                        run_root = source_dir / directory_name
                        if not run_root.exists():
                            continue
                        for run_json in run_root.glob("*/run.json"):
                            run_id = self._completed_mapping_run_id(
                                run_json,
                                run_json.parent.name,
                            )
                            if run_id:
                                register_run(run_id, run_json)
            # Fixation attribution, AOI continuation, and weighted evidence fusion runs
            # are the current AOI Define mapping artifacts. Keep all eligible.
            for run_json in self._iter_weighted_mapping_run_manifests(aoi_dir):
                run_id = self._completed_mapping_run_id(run_json, run_json.parent.name)
                if run_id:
                    register_run(run_id, run_json)
            for directory_name in ("fixation_attribution", "fixation_attribution_runs", "aoi_matching"):
                run_root = aoi_dir / directory_name
                if not run_root.exists():
                    continue
                for run_json in run_root.glob("*/run.json"):
                    run_id = self._completed_mapping_run_id(run_json, run_json.parent.name)
                    if run_id:
                        register_run(run_id, run_json)
            graph_path = aoi_dir / "review" / "mapping_graph.json"
            if graph_path.exists():
                try:
                    payload = json.loads(graph_path.read_text(encoding="utf-8"))
                    graph_mapping_run_ids.update(
                        mapping_run_id
                        for item in payload.get("versions", [])
                        if isinstance(item, dict)
                        and (mapping_run_id := str(item.get("mapping_run_id") or "").strip())
                    )
                    graph_mapping_run_ids.update(
                        mapping_run_id
                        for item in payload.get("branches", [])
                        if isinstance(item, dict)
                        and (mapping_run_id := str(item.get("mapping_run_id") or "").strip())
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            if not run_ids and any((aoi_dir / name).exists() for name in ("track_state.parquet", "masks.parquet")):
                run_ids.add("LEGACY_MAPPING")
                run_source_ids["LEGACY_MAPPING"] = {"original_scene"}
            # A graph reference is provenance metadata, not proof that its
            # source artifacts are still readable.  Only reorder identities
            # already discovered from a completed run manifest; a graph-only
            # ID must not make an incomplete/missing source selectable.
            def sort_key(run_id: str) -> tuple[int, str, int, str]:
                # When several mapping attempts exist, the most recently
                # completed source is the compatibility default used by the
                # Review page.  Fixtures and older workspaces without
                # timestamps retain their deterministic lexical order.
                # Runs with recorded timestamps take priority by created_at.
                # When timestamps are absent or identical, graph-backed runs
                # come after historical runs to preserve the Review graph default.
                created_at = run_created_at.get(run_id, "")
                in_graph = int(run_id in graph_mapping_run_ids)
                if created_at:
                    return (1, created_at, in_graph, run_id)
                return (0, "", in_graph, run_id)

            ordered = sorted(run_ids, key=sort_key)
            if analysis_source_id is not None:
                requested_source = str(analysis_source_id or "original_scene").strip() or "original_scene"
                ordered = [
                    run_id
                    for run_id in ordered
                    if requested_source in run_source_ids.get(run_id, set())
                ]
            return ordered
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    @staticmethod
    def _completed_mapping_run_id(path, fallback: str) -> str | None:
        """Return a run id only when its persisted execution completed.

        The Define page leaves failed attribution metadata beside successful
        runs.  Review must not treat those failed artifacts as selectable
        mapping sources.  Older tracking artifacts have no explicit status,
        so their run id remains valid when the metadata is otherwise readable.
        """
        try:
            payload = _read_run_manifest(path)
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(payload, dict):
            return None

        # Child runs must not be selectable in Review
        run_role = str(payload.get("run_role") or "").strip().lower()
        if run_role == "child":
            return None

        status = str(payload.get("status") or "").strip().upper()
        if status and status not in {"COMPLETED", "SUCCEEDED", "SUCCESS"}:
            return None
        execution_state = str(payload.get("execution_state") or "").strip().upper()
        if execution_state and execution_state != "COMPLETED":
            return None

        run_id = str(payload.get("run_id") or fallback or "").strip()
        return run_id or None

    @staticmethod
    def _iter_weighted_mapping_run_manifests(aoi_root: Path) -> Iterator[Path]:
        """Yield compact V3, Composite parent, and historical weighted-mapping run manifests."""
        legacy_root = aoi_root / "weighted_evidence_fusion"
        if legacy_root.is_dir():
            yield from legacy_root.glob("*/run.json")
        if aoi_root.is_dir():
            yield from aoi_root.glob("v3_*/run.json")
            yield from aoi_root.glob("cmp_*/run.json")
