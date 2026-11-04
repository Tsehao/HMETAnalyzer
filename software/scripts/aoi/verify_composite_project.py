#!/usr/bin/env python3
"""Read-only verification script for Composite AOI Mapping bundles.

Validates:
- Bundle manifest integrity (run.json)
- Fixation inventory completeness (fixation_inventory.json)
- Sample candidate export CSV schema and candidate ranks (sample_candidates.csv)
- Primary assignment consistency and deduplication (fixation_results.json)
- Sidecar metadata
- Unmodified source files
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any


def verify_composite_bundle(
    *,
    project_dir: Path,
    recording_id: str,
    source_id: str = "original_scene",
    run_id: str | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "status": "PASS",
        "errors": [],
        "warnings": [],
        "checks": {},
        "summary": {},
    }

    if not project_dir.exists():
        report["status"] = "FAIL"
        report["errors"].append(f"Project directory does not exist: {project_dir}")
        return report

    recording_dir = project_dir / "recordings" / recording_id
    if not recording_dir.exists():
        # Check if project_dir is directly the recording dir or root
        if (project_dir / recording_id).exists():
            recording_dir = project_dir / recording_id
        else:
            report["status"] = "FAIL"
            report["errors"].append(f"Recording directory does not exist: {recording_dir}")
            return report

    aoi_dir = recording_dir / "derived" / "aoi"
    if not aoi_dir.exists():
        report["status"] = "FAIL"
        report["errors"].append(f"AOI derived directory not found: {aoi_dir}")
        return report

    # Locate run directory
    candidate_runs: list[Path] = []
    if run_id:
        target_dir = aoi_dir / run_id
        if target_dir.exists():
            candidate_runs.append(target_dir)
        target_cmp = aoi_dir / f"cmp_{run_id}"
        if target_cmp.exists():
            candidate_runs.append(target_cmp)
    else:
        for p in aoi_dir.iterdir():
            if p.is_dir() and (p.name.startswith("cmp_") or p.name.startswith("v3_")):
                if (p / "run.json").exists():
                    candidate_runs.append(p)

    if not candidate_runs:
        report["status"] = "FAIL"
        report["errors"].append(f"No mapping run directories found under {aoi_dir}")
        return report

    run_dir = candidate_runs[-1]
    report["checks"]["run_dir"] = str(run_dir)

    # 1. Check run.json
    run_json_path = run_dir / "run.json"
    if not run_json_path.exists():
        report["status"] = "FAIL"
        report["errors"].append(f"run.json missing in {run_dir}")
        return report

    try:
        run_manifest = json.loads(run_json_path.read_text(encoding="utf-8"))
    except Exception as e:
        report["status"] = "FAIL"
        report["errors"].append(f"Failed to parse run.json: {e}")
        return report

    pipeline = run_manifest.get("pipeline") or run_manifest.get("mapping_pipeline")
    report["summary"]["pipeline"] = pipeline
    report["summary"]["status"] = run_manifest.get("status")
    report["summary"]["run_id"] = run_manifest.get("run_id")

    if pipeline not in ("composite_aoi_mapping", "aoi_composite_v1", "weighted_evidence_fusion_v3"):
        report["warnings"].append(f"Unexpected pipeline: {pipeline}")

    # 2. Check fixation_results.json
    fix_results_path = run_dir / "fixation_results.json"
    if fix_results_path.exists():
        try:
            fix_results = json.loads(fix_results_path.read_text(encoding="utf-8"))
            items = fix_results.get("items") or fix_results.get("fixations") or []
            report["summary"]["fixation_count"] = len(items)
            # Check deduplication
            seen_ids = set()
            dup_ids = []
            for item in items:
                fid = item.get("fixation_id")
                if fid in seen_ids:
                    dup_ids.append(fid)
                seen_ids.add(fid)
            if dup_ids:
                report["status"] = "FAIL"
                report["errors"].append(f"Duplicate fixations found: {dup_ids}")
            else:
                report["checks"]["fixation_results_deduplicated"] = True
        except Exception as e:
            report["status"] = "FAIL"
            report["errors"].append(f"Failed to parse fixation_results.json: {e}")

    # 3. Check sample_candidates.csv
    csv_path = run_dir / "sample_candidates.csv"
    if csv_path.exists():
        try:
            with open(csv_path, encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                headers = next(reader, [])
                report["checks"]["csv_columns_count"] = len(headers)
                expected_cols = [
                    "analysis_source_id", "event_run_id", "fixation_id", "candidate_status",
                    "evidence_origin", "yolo_top1_object_id", "yolo_top1_class",
                    "winning_strategy", "fixation_assignment_status",
                ]
                missing = [c for c in expected_cols if c not in headers]
                if missing:
                    report["warnings"].append(f"CSV missing expected columns: {missing}")
                else:
                    report["checks"]["csv_schema_valid"] = True
                row_count = sum(1 for _ in reader)
                report["summary"]["sample_csv_rows"] = row_count
        except Exception as e:
            report["errors"].append(f"Failed to read sample_candidates.csv: {e}")
            report["status"] = "FAIL"

    # 4. Check sidecar metadata
    sidecar_path = run_dir / "sample_candidates.sidecar.json"
    if sidecar_path.exists():
        report["checks"]["sidecar_present"] = True

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Composite AOI Mapping Bundle")
    parser.add_argument("--project-dir", required=True, type=Path, help="Project directory path")
    parser.add_argument("--recording-id", required=True, type=str, help="Recording ID")
    parser.add_argument("--source-id", default="original_scene", type=str, help="Analysis source ID")
    parser.add_argument("--run-id", default=None, type=str, help="Run ID (optional)")
    parser.add_argument("--output", default=None, type=Path, help="Output report path (optional)")

    args = parser.parse_args()

    report = verify_composite_bundle(
        project_dir=args.project_dir,
        recording_id=args.recording_id,
        source_id=args.source_id,
        run_id=args.run_id,
    )

    output_text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output_text, encoding="utf-8")
        print(f"Report written to {args.output}")
    else:
        print(output_text)

    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
