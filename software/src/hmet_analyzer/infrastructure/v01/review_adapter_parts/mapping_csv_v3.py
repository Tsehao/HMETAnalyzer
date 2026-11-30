"""Mapping CSV and v3 indexed artifact reads (cached through Core readers).

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from pathlib import Path
from headgaze_v01 import HeadGazeEngine
from hmet_analyzer.infrastructure.v01.review_adapter_parts._shared import _read_run_manifest


class MappingCsvV3Mixin:
    """Mapping CSV and v3 indexed artifact reads (cached through Core readers)."""

    @staticmethod
    def _mapping_csv_text(row: dict[str, object], name: str) -> str:
        value = row.get(name)
        text = str(value or "").strip()
        return "" if text.casefold() in {"nan", "none", "null"} else text

    @classmethod
    def _v3_confidence_class(
        cls,
        row: dict[str, object],
        related_matching: list[dict[str, object]],
    ) -> str | None:
        """Return the V3 confidence category recorded next to the match score.

        V3 writes ``confidence`` as HIGH/MEDIUM/LOW and ``match_score`` as a
        number.  Legacy rows may carry a numeric ``confidence`` instead; those
        stay "no confidence data" rather than being converted into a category.
        """
        for candidate in (row, *(related_matching or ())):
            text = cls._mapping_csv_text(candidate, "confidence").upper()
            if text in {"HIGH", "MEDIUM", "LOW"}:
                return text
        return None

    @classmethod
    def _mapping_csv_int(
        cls,
        row: dict[str, object],
        name: str,
        default: int | None = None,
    ) -> int | None:
        text = cls._mapping_csv_text(row, name)
        if not text:
            return default
        try:
            return int(float(text))
        except (TypeError, ValueError, OverflowError):
            return default

    @classmethod
    def _mapping_csv_float(
        cls,
        row: dict[str, object],
        name: str,
        default: float | None = None,
    ) -> float | None:
        text = cls._mapping_csv_text(row, name)
        if not text:
            return default
        try:
            return float(text)
        except (TypeError, ValueError, OverflowError):
            return default

    @classmethod
    def _read_mapping_csv(cls, path: Path) -> list[dict[str, object]]:
        """Return fresh row dicts (parsed and cached in Core per file version)."""
        return HeadGazeEngine.read_review_mapping_csv(path)

    @classmethod
    def _read_v3_indexed_attributions(
        cls,
        run_dir: Path,
        *,
        expected_run_id: str | None = None,
    ) -> list[dict[str, object]] | None:
        """Read a V3 Review CSV only when its run artifact index validates it."""
        return HeadGazeEngine.read_review_v3_indexed_attributions(
            run_dir, expected_run_id=expected_run_id
        )

    @staticmethod
    def _read_v3_indexed_csv(
        run_dir: Path,
        artifact_name: str,
        *,
        expected_run_id: str | None = None,
    ) -> list[dict[str, object]]:
        """Read a V3 CSV through the shared index, containment and digest gate."""
        return HeadGazeEngine.read_review_v3_indexed_csv(
            run_dir, artifact_name, expected_run_id=expected_run_id
        )

    @classmethod
    def _mapping_artifact_entries(
        cls,
        aoi_dir: Path,
        mapping_run_ids: tuple[str, ...],
    ) -> list[dict[str, object]]:
        """Resolve completed mapping artifacts without exposing V01 paths to the UI."""
        requested = {
            str(value).strip()
            for value in mapping_run_ids
            if str(value).strip()
        }
        roots = [
            ("aoi_matching", 3, aoi_dir / "aoi_matching"),
            ("fixation_attribution", 2, aoi_dir / "fixation_attribution"),
            ("fixation_attribution", 2, aoi_dir / "fixation_attribution_runs"),
            ("tracking", 1, aoi_dir / "tracking_runs"),
            ("legacy", 0, aoi_dir / "runs"),
        ]
        # TrackingResultWriter isolates non-original outputs below a source
        # fingerprint namespace.  Review must discover those manifests from
        # the namespace itself; looking only at the historical flat roots
        # would make an external mapping appear to have no artifact and
        # invite a caller to reuse the original-scene run.
        sources_root = aoi_dir / "sources"
        weighted_mapping_roots = [aoi_dir]
        if sources_root.is_dir():
            try:
                source_dirs = tuple(path for path in sources_root.iterdir() if path.is_dir())
            except OSError:
                source_dirs = ()
            for source_dir in source_dirs:
                weighted_mapping_roots.append(source_dir)
                roots.extend(
                    (
                        ("aoi_matching", 3, source_dir / "aoi_matching"),
                        ("fixation_attribution", 2, source_dir / "fixation_attribution"),
                        ("fixation_attribution", 2, source_dir / "fixation_attribution_runs"),
                        ("tracking", 1, source_dir / "tracking_runs"),
                        ("legacy", 0, source_dir / "runs"),
                    )
                )
        discovered: list[dict[str, object]] = []
        manifest_candidates: list[tuple[str, int, Path]] = []
        for kind, priority, root in roots:
            if not root.is_dir():
                continue
            paths = root.glob("*.json") if kind == "legacy" else root.glob("*/run.json")
            manifest_candidates.extend((kind, priority, run_json) for run_json in paths)
        for mapping_root in weighted_mapping_roots:
            manifest_candidates.extend(
                ("weighted_evidence_fusion", 4, run_json)
                for run_json in cls._iter_weighted_mapping_run_manifests(mapping_root)
            )
        for kind, priority, run_json in manifest_candidates:
            try:
                payload = _read_run_manifest(run_json)
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(payload, dict):
                continue
            run_id = cls._completed_mapping_run_id(run_json, run_json.parent.name)
            if not run_id:
                continue
            base_run_id = str(payload.get("base_run_id") or "").strip()
            discovered.append(
                {
                    "kind": kind,
                    "priority": priority,
                    "run_id": run_id,
                    "base_run_id": base_run_id,
                    "run_dir": run_json.parent,
                    "payload": payload,
                    "created_at": str(payload.get("created_at_utc") or ""),
                }
            )
        if not requested:
            return discovered

        selected_ids = {
            id(entry)
            for entry in discovered
            if str(entry.get("run_id") or "") in requested
            or str(entry.get("base_run_id") or "") in requested
        }
        # A continuation run may be the only identity supplied by an older
        # caller. Include its completed base artifact so fixation coordinates
        # and semantic rows can still be joined without a second UI lookup.
        requested_base_ids = {
            str(entry.get("base_run_id") or "")
            for entry in discovered
            if str(entry.get("kind") or "") == "aoi_matching"
            and str(entry.get("run_id") or "") in requested
            and str(entry.get("base_run_id") or "")
        }
        selected_ids.update(
            id(entry)
            for entry in discovered
            if str(entry.get("run_id") or "") in requested_base_ids
        )
        return [entry for entry in discovered if id(entry) in selected_ids]
