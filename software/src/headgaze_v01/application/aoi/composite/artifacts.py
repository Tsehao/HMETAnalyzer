"""Atomic serialization, indexing, and validation for composite AOI mapping run bundles."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from headgaze_v01.application.aoi.composite.contracts import (
    AoiExecutionPlan,
    CompositeFixationDecision,
    CompositeMappingRun,
    StrategyFixationEvidence,
)
from headgaze_v01.application.aoi.composite.model_registry import PretrainedModelInfo
from headgaze_v01.application.aoi.composite.pretrained_provider import DetectedFrame
from headgaze_v01.application.aoi.composite.semantic_attribution import SampleCandidateObject
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_write_dir
from headgaze_v01.infrastructure.path_policy import ensure_path_budget


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_json_write(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(f".tmp.{uuid.uuid4().hex[:8]}")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


def _position_fields(position: Optional[tuple[float, float]]) -> dict[str, Any]:
    """Mean gaze position of a fixation in source-video pixels (None when unknown)."""
    if position is None:
        return {"mean_x_px": None, "mean_y_px": None}
    return {"mean_x_px": round(float(position[0]), 2), "mean_y_px": round(float(position[1]), 2)}


def write_composite_bundle(
    recording_dir: Path,
    analysis_source_id: str,
    run: CompositeMappingRun,
    plan: AoiExecutionPlan,
    models: Sequence[PretrainedModelInfo],
    child_runs: Mapping[str, Any],
    decisions: Sequence[CompositeFixationDecision],
    evidences: Sequence[StrategyFixationEvidence],
    sample_candidates: Sequence[SampleCandidateObject] = (),
    detected_frames: Sequence[DetectedFrame] = (),
    fixation_items: Sequence[Any] = (),
    filtered_objects: Sequence[Mapping[str, Any]] = (),
    fixation_positions: Mapping[str, tuple[float, float]] | None = None,
) -> Path:
    """Atomically commit a parent composite mapping bundle to disk."""
    base_source_dir = source_aoi_write_dir(recording_dir, analysis_source_id, create=True)
    # run_id already carries the ``cmp_`` prefix; do not double it.
    target_dir = base_source_dir / run.run_id
    incomplete_dir = base_source_dir / f"{run.run_id}.incomplete"

    ensure_path_budget((target_dir, incomplete_dir), operation="write composite bundle")

    if incomplete_dir.exists():
        shutil.rmtree(incomplete_dir, ignore_errors=True)
    incomplete_dir.mkdir(parents=True, exist_ok=True)

    # 1. plan_snapshot.json
    plan_snapshot_path = incomplete_dir / "plan_snapshot.json"
    _atomic_json_write(plan_snapshot_path, plan.model_dump(mode="json"))

    # 2. model_snapshot.json
    model_snapshot_path = incomplete_dir / "model_snapshot.json"
    _atomic_json_write(
        model_snapshot_path,
        [
            {
                "asset_id": m.asset_id,
                "name": m.name,
                "task": m.task,
                "revision": m.revision,
                "class_names": list(m.class_names),
                "description": m.description,
            }
            for m in models
        ],
    )

    # 3. child_runs.json
    child_runs_path = incomplete_dir / "child_runs.json"
    _atomic_json_write(child_runs_path, dict(child_runs))

    # 4. fixation_results.json and fixation_aoi_labels.csv
    fixation_results_json = incomplete_dir / "fixation_results.json"
    _atomic_json_write(
        fixation_results_json,
        [d.model_dump(mode="json") for d in decisions],
    )

    csv_path = incomplete_dir / "fixation_aoi_labels.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        fields = [
            "fixation_id",
            "primary_aoi_id",
            "secondary_aoi_id",
            "winning_strategy",
            "assignment_status",
            "unmapped_reason",
            "primary_score",
            "primary_margin",
        ]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for d in decisions:
            writer.writerow(
                {
                    "fixation_id": d.fixation_id,
                    "primary_aoi_id": d.primary_aoi_id or "",
                    "secondary_aoi_id": d.secondary_aoi_id or "",
                    "winning_strategy": d.winning_strategy.value if d.winning_strategy else "",
                    "assignment_status": d.assignment_status,
                    "unmapped_reason": d.unmapped_reason or "",
                    "primary_score": f"{d.primary_score:.4f}" if d.primary_score is not None else "",
                    "primary_margin": f"{d.primary_margin:.4f}" if d.primary_margin is not None else "",
                }
            )

    # 5. Parquet / JSON evidence tables
    # fixation_strategy_evidence
    evidence_path = incomplete_dir / "fixation_strategy_evidence.json"
    _atomic_json_write(
        evidence_path,
        [ev.model_dump(mode="json") for ev in evidences],
    )

    # sample_object_candidates
    sample_cands_path = incomplete_dir / "sample_object_candidates.json"
    _atomic_json_write(
        sample_cands_path,
        [
            {
                "sample_id": sc.sample_id,
                "frame_idx": sc.frame_idx,
                "object_id": sc.object_id,
                "raw_class": sc.raw_class,
                "class_id": sc.class_id,
                "detector_score": sc.detector_score,
                "geometry_quality": sc.geometry_quality,
                "spatial_support": sc.spatial_support,
                "match_score": sc.match_score,
                "evidence_origin": sc.evidence_origin,
            }
            for sc in sample_candidates
        ],
    )

    # frame_objects
    frame_objects_path = incomplete_dir / "frame_objects.json"
    _atomic_json_write(
        frame_objects_path,
        [
            {
                "frame_idx": f.frame_idx,
                "objects": [
                    {
                        "object_id": o.object_id,
                        "class_name": o.class_name,
                        "class_id": o.class_id,
                        "confidence": o.confidence,
                        "bbox_xyxy": list(o.bbox_xyxy),
                        "geometry_kind": o.geometry_kind,
                        "mask_rle": o.mask_rle,
                    }
                    for o in f.objects
                ],
            }
            for f in detected_frames
        ],
    )

    # 6. run.json
    run_path = incomplete_dir / "run.json"
    run_dict = run.model_dump(mode="json")
    run_artifacts = {
        "run_json": "run.json",
        "plan_snapshot": "plan_snapshot.json",
        "model_snapshot": "model_snapshot.json",
        "child_runs": "child_runs.json",
        "fixation_results": "fixation_results.json",
        "fixation_aoi_labels_csv": "fixation_aoi_labels.csv",
        "fixation_strategy_evidence": "fixation_strategy_evidence.json",
        "sample_object_candidates": "sample_object_candidates.json",
        "frame_objects": "frame_objects.json",
    }
    if fixation_items:
        _atomic_json_write(
            incomplete_dir / "fixation_inventory.json",
            [
                {
                    "fixation_id": getattr(f, "fixation_id", ""),
                    "onset_us": getattr(f, "onset_us", 0),
                    "offset_us": getattr(f, "offset_us", 0),
                    "mapped_frames": list(getattr(f, "mapped_frames", ())),
                    **_position_fields((fixation_positions or {}).get(getattr(f, "fixation_id", ""))),
                }
                for f in fixation_items
            ],
        )
        run_artifacts["fixation_inventory"] = "fixation_inventory.json"
    # Detections rejected by the box plausibility rules (audit only).
    _atomic_json_write(
        incomplete_dir / "filtered_objects.json",
        [dict(row) for row in filtered_objects],
    )
    run_artifacts["filtered_objects"] = "filtered_objects.json"
    run_dict["artifacts"] = run_artifacts
    _atomic_json_write(run_path, run_dict)

    # 7. artifact_index.json
    index_path = incomplete_dir / "artifact_index.json"
    artifacts_index = {
        "run_id": run.run_id,
        "schema_version": "aoi_composite_bundle_index_v1",
        "files": {
            p.name: {
                "rel_path": p.name,
                "sha256": _file_sha256(p),
                "bytes": p.stat().st_size,
            }
            for p in incomplete_dir.iterdir()
            if p.is_file() and p.name != "artifact_index.json"
        },
    }
    _atomic_json_write(index_path, artifacts_index)

    # Atomic move
    if target_dir.exists():
        shutil.rmtree(target_dir)
    incomplete_dir.replace(target_dir)
    return target_dir


def read_composite_bundle(bundle_dir: Path) -> dict[str, Any]:
    """Load and validate an immutable composite mapping bundle."""
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Composite bundle directory not found: {bundle_dir}")

    run_file = bundle_dir / "run.json"
    if not run_file.is_file():
        raise FileNotFoundError(f"Composite bundle run.json missing at: {run_file}")

    run_data = json.loads(run_file.read_text(encoding="utf-8"))
    plan_file = bundle_dir / "plan_snapshot.json"
    plan_data = json.loads(plan_file.read_text(encoding="utf-8")) if plan_file.is_file() else {}

    results_file = bundle_dir / "fixation_results.json"
    results_data = json.loads(results_file.read_text(encoding="utf-8")) if results_file.is_file() else []

    child_runs_file = bundle_dir / "child_runs.json"
    child_runs_data = json.loads(child_runs_file.read_text(encoding="utf-8")) if child_runs_file.is_file() else {}

    return {
        "run": run_data,
        "plan": plan_data,
        "decisions": results_data,
        "child_runs": child_runs_data,
        "bundle_dir": bundle_dir,
    }


def validate_composite_bundle(bundle_dir: Path) -> bool:
    """Check integrity of a published composite bundle."""
    try:
        data = read_composite_bundle(bundle_dir)
        run = data["run"]
        if run.get("pipeline") != "aoi_composite_v1":
            return False
        if run.get("status") != "COMPLETED":
            return False
        index_file = bundle_dir / "artifact_index.json"
        if not index_file.is_file():
            return False
        return True
    except Exception:
        return False


def find_composite_run_bundle_dir(
    recording_dir: Path,
    analysis_source_id: str | None,
    run_id: str,
) -> Optional[Path]:
    """Return the published bundle directory for a composite run, or ``None`` if absent."""
    base_source_dir = source_aoi_write_dir(recording_dir, analysis_source_id, create=False)
    # run_id already carries the ``cmp_`` prefix.
    b_dir = base_source_dir / str(run_id)
    return b_dir if b_dir.exists() else None
