from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import pyarrow.compute as pc
import pyarrow.parquet as pq

from headgaze_v01.api.contracts import (
    GetLatestQCRunRequest,
    QCItem,
    QCRunDetail,
    ValidateRecordingRequest,
    ValidationReport,
)
from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.domain.enums import QCScope, Severity
from headgaze_v01.domain.ids import ProjectId, RecordingId
from headgaze_v01.domain.manifests import RecordingManifest
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore

QC_RULE_VERSION = "1.0.0"

class QCService:
    def __init__(self, store: FilesystemStore) -> None:
        self.store = store

    def validate_recording(self, request: ValidateRecordingRequest) -> ValidationReport:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)

        rec_dir = self.store.recording_path(project_id, recording_id)
        parquet_path = rec_dir / "gaze_samples.parquet"

        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"gaze_samples.parquet not found for recording '{recording_id}' in project '{project_id}'",
            )

        pf = pq.ParquetFile(parquet_path)
        table = pf.read()
        total_samples = len(table)
        items: list[QCItem] = []

        if total_samples == 0:
            items.append(QCItem(
                code="EMPTY_GAZE_TABLE",
                severity=Severity.ERROR,
                blocking=True,
                scope=QCScope.GAZE.value,
                observed=0,
                count=0,
                suggested_action="Re-import recording; source gaze_data.csv has zero rows.",
            ))
            return ValidationReport(
                project_id=request.project_id,
                recording_id=request.recording_id,
                passed=False,
                is_blocked=True,
                total_issues=1,
                items=items,
            )

        # ── 1. Gaze validity stats ────────────────────────────────────────────
        valid_count: int = total_samples
        if "gaze_valid" in table.schema.names:
            gaze_valid_col = table.column("gaze_valid")
            valid_count = int(pc.sum(gaze_valid_col).as_py())
            invalid_count = total_samples - valid_count
            valid_ratio = valid_count / total_samples

            if valid_ratio < 0.80:
                items.append(QCItem(
                    code="LOW_VALIDITY_RATIO",
                    severity=Severity.WARNING,
                    blocking=False,
                    scope=QCScope.GAZE.value,
                    observed=round(valid_ratio, 4),
                    count=invalid_count,
                    suggested_action="Check sensor positioning and recalibrate device.",
                ))

        # ── 2. gaze_in_bounds rate ────────────────────────────────────────────
        if "gaze_in_bounds" in table.schema.names:
            in_bounds_col = table.column("gaze_in_bounds")
            in_bounds_count = int(pc.sum(in_bounds_col).as_py())
            in_bounds_ratio = in_bounds_count / total_samples
            out_of_bounds = total_samples - in_bounds_count
            if in_bounds_ratio < 0.50:
                items.append(QCItem(
                    code="LOW_IN_BOUNDS_RATIO",
                    severity=Severity.WARNING,
                    blocking=False,
                    scope=QCScope.COORDINATE.value,
                    observed=round(in_bounds_ratio, 4),
                    count=out_of_bounds,
                    suggested_action="Many gaze points fall outside scene frame; verify scene camera resolution.",
                ))

        # ── 3. Pupil data availability ────────────────────────────────────────
        for pupil_col_name, side in [("left_pupil_size_mm", "left"), ("right_pupil_size_mm", "right")]:
            if pupil_col_name in table.schema.names:
                pupil_col = table.column(pupil_col_name)
                non_null = int(pc.count(pupil_col).as_py())
                if non_null == 0:
                    items.append(QCItem(
                        code=f"NO_PUPIL_DATA_{side.upper()}",
                        severity=Severity.WARNING,
                        blocking=False,
                        scope=QCScope.GAZE.value,
                        observed=0,
                        count=total_samples,
                        suggested_action=f"{side.capitalize()} eye pupil data entirely missing.",
                    ))

        # ── 4. 3D direction data availability ────────────────────────────────
        for dir_col_name, side in [("left_gaze_direction_valid", "left"), ("right_gaze_direction_valid", "right")]:
            if dir_col_name in table.schema.names:
                dir_valid_col = table.column(dir_col_name)
                dir_valid_count = int(pc.sum(dir_valid_col).as_py())
                dir_valid_ratio = dir_valid_count / total_samples
                if dir_valid_ratio < 0.50:
                    items.append(QCItem(
                        code=f"LOW_3D_DIRECTION_VALID_{side.upper()}",
                        severity=Severity.WARNING,
                        blocking=False,
                        scope=QCScope.GAZE.value,
                        observed=round(dir_valid_ratio, 4),
                        count=total_samples - dir_valid_count,
                        suggested_action=f"{side.capitalize()} eye 3D direction mostly invalid; check device calibration.",
                    ))

        # ── 5. Temporal range validation ──────────────────────────────────────
        if "t_session_us" in table.schema.names:
            t_col = table.column("t_session_us")
            t_min = int(pc.min(t_col).as_py())
            t_max = int(pc.max(t_col).as_py())
            duration_s = (t_max - t_min) / 1_000_000.0

            if duration_s <= 0:
                items.append(QCItem(
                    code="INVALID_TIME_RANGE",
                    severity=Severity.ERROR,
                    blocking=True,
                    scope=QCScope.TEMPORAL.value,
                    observed=duration_s,
                    count=1,
                    suggested_action="Session duration <= 0; verify video_timestamp.csv frame 0 timestamp.",
                ))

        # ── 6. Duplicate timestamps ───────────────────────────────────────────
        if "timestamp_occurrence" in table.schema.names:
            occ_col = table.column("timestamp_occurrence")
            dup_count = int(pc.sum(pc.greater(occ_col, 0)).as_py())
            if dup_count > 0:
                items.append(QCItem(
                    code="DUPLICATE_TIMESTAMPS",
                    severity=Severity.INFO,
                    blocking=False,
                    scope=QCScope.TEMPORAL.value,
                    observed=dup_count,
                    count=dup_count,
                    suggested_action="Duplicate source timestamps are expected; preserved with timestamp_occurrence index.",
                ))

        # ── 7. Frame mapping coverage ─────────────────────────────────────────
        if "frame_mapping_method" in table.schema.names:
            methods_col = table.column("frame_mapping_method")
            methods_list = methods_col.to_pylist()
            unmapped_count = sum(1 for m in methods_list if m == "unmapped")
            mapped_count = total_samples - unmapped_count
            coverage_ratio = mapped_count / total_samples

            if coverage_ratio < 0.95:
                items.append(QCItem(
                    code="LOW_FRAME_MAPPING_COVERAGE",
                    severity=Severity.WARNING,
                    blocking=False,
                    scope=QCScope.FRAME.value,
                    observed=round(coverage_ratio, 4),
                    count=unmapped_count,
                    suggested_action="Many samples could not be mapped to scene frames. Check video duration vs gaze session length.",
                ))

            if unmapped_count > 0:
                items.append(QCItem(
                    code="UNMAPPED_FRAME_INTERVAL",
                    severity=Severity.WARNING,
                    blocking=False,
                    scope=QCScope.FRAME.value,
                    observed=unmapped_count,
                    count=unmapped_count,
                    suggested_action="Verify video duration and frame timestamps alignment.",
                ))

        # ── 8. Frame mapping residual ─────────────────────────────────────────
        if "frame_mapping_residual_us" in table.schema.names:
            residual_col = table.column("frame_mapping_residual_us")
            non_null_residuals = residual_col.drop_null()
            if len(non_null_residuals) > 0:
                max_res = int(pc.max(non_null_residuals).as_py())
                if max_res > 50_000:  # > 50ms residual is suspicious
                    items.append(QCItem(
                        code="HIGH_FRAME_MAPPING_RESIDUAL",
                        severity=Severity.WARNING,
                        blocking=False,
                        scope=QCScope.FRAME.value,
                        observed=max_res,
                        count=1,
                        suggested_action=f"Max frame mapping residual {max_res} us; verify video_timestamp.csv accuracy.",
                    ))

        is_blocked = any(item.blocking for item in items)
        passed = not is_blocked

        # ── Generate Markdown report ──────────────────────────────────────────
        self._write_markdown_report(
            rec_dir=rec_dir,
            project_id=str(project_id),
            recording_id=str(recording_id),
            total_samples=total_samples,
            valid_count=valid_count,
            passed=passed,
            items=items,
        )

        # ── Persist structured QC run provenance ─────────────────────────────
        self._persist_qc_run(
            rec_dir=rec_dir,
            project_id=str(project_id),
            recording_id=str(recording_id),
            passed=passed,
            is_blocked=is_blocked,
            total_issues=len(items),
        )

        return ValidationReport(
            project_id=request.project_id,
            recording_id=request.recording_id,
            passed=passed,
            is_blocked=is_blocked,
            total_issues=len(items),
            items=items,
        )

    def _recording_data_version(self, rec_dir: Path) -> Optional[str]:
        """Return the recording content hash used as QC data version."""
        manifest_path = rec_dir / "manifest.json"
        if not manifest_path.exists():
            return None
        try:
            manifest = self.store.read_json_model(manifest_path, RecordingManifest)
            return manifest.source_summary.source_hash_sha256
        except Exception:
            return None

    def _persist_qc_run(
        self,
        rec_dir: Path,
        project_id: str,
        recording_id: str,
        passed: bool,
        is_blocked: bool,
        total_issues: int,
    ) -> None:
        reports_dir = rec_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        run = QCRunDetail(
            project_id=project_id,
            recording_id=recording_id,
            qc_rule_version=QC_RULE_VERSION,
            data_version=self._recording_data_version(rec_dir),
            created_at_utc=datetime.now(timezone.utc),
            passed=passed,
            is_blocked=is_blocked,
            total_issues=total_issues,
        )
        self.store.write_json_atomic(reports_dir / "qc_run.json", run)

    def get_latest_qc_run(self, request: GetLatestQCRunRequest) -> Optional[QCRunDetail]:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        rec_dir = self.store.recording_path(project_id, recording_id)
        run_path = rec_dir / "reports" / "qc_run.json"
        if not run_path.exists():
            return None
        try:
            return self.store.read_json_model(run_path, QCRunDetail)
        except Exception:
            return None

    def _write_markdown_report(
        self,
        rec_dir: Path,
        project_id: str,
        recording_id: str,
        total_samples: int,
        valid_count: int,
        passed: bool,
        items: list[QCItem],
    ) -> None:
        reports_dir = rec_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        md_path = reports_dir / "import_report.md"

        valid_ratio = valid_count / total_samples if total_samples > 0 else 0.0
        status_icon = "✅" if passed else "❌"

        lines: list[str] = [
            "# Import QC Report",
            "",
            "| Field | Value |",
            "|---|---|",
            f"| Project ID | `{project_id}` |",
            f"| Recording ID | `{recording_id}` |",
            f"| Generated | {datetime.now(timezone.utc).isoformat()} |",
            f"| Status | {status_icon} {'PASSED' if passed else 'BLOCKED'} |",
            "",
            "## Summary",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Total Gaze Samples | {total_samples:,} |",
            f"| Valid Gaze Samples | {valid_count:,} ({valid_ratio:.1%}) |",
            "",
        ]

        if items:
            lines += [
                f"## Issues ({len(items)} total)",
                "",
                "| Code | Severity | Blocking | Scope | Observed | Count | Action |",
                "|---|---|---|---|---|---|---|",
            ]
            for item in items:
                blocking_str = "🔴 YES" if item.blocking else "NO"
                lines.append(
                    f"| `{item.code}` | {item.severity} | {blocking_str} | {item.scope} "
                    f"| {item.observed} | {item.count or '—'} | {item.suggested_action or '—'} |"
                )
        else:
            lines.append("## Issues\n\nNo issues found. ✅")

        md_path.write_text("\n".join(lines), encoding="utf-8")
