from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Optional

from headgaze_v01.adapters.base import (
    AdapterDescriptor,
    AdapterFileInspection,
    AdapterInspection,
    AdapterIssue,
    AdapterMatch,
    AdapterQuickInspection,
    ColumnMappingSpec,
    ConversionPlan,
    DeviceAdapter,
)
from headgaze_v01.adapters.ais_class4_mapping import (
    AIS_GLASSES_ADAPTER_ID,
    AIS_GLASSES_ADAPTER_VERSION,
    AIS_GLASSES_DISPLAY_NAME,
    AIS_GLASSES_VENDOR_NAME,
    CANONICAL_PROJECTIONS,
    GAZE_COLUMN_SPECS,
    GAZE_REQUIRED_COLUMN_ALIASES,
    IGNORED_PII_FIELDS,
    RECOMMENDED_FILES,
    REQUIRED_FILES,
)
from headgaze_v01.adapters.registry import get_global_registry
from headgaze_v01.infrastructure.csv_reader import count_csv_rows, read_csv_header
from headgaze_v01.infrastructure.media_probe import probe_media_file

class AisClass4Adapter(DeviceAdapter):
    def __init__(self) -> None:
        self._descriptor = AdapterDescriptor(
            adapter_id=AIS_GLASSES_ADAPTER_ID,
            adapter_version=AIS_GLASSES_ADAPTER_VERSION,
            display_name=AIS_GLASSES_DISPLAY_NAME,
            vendor_name=AIS_GLASSES_VENDOR_NAME,
        )

    @property
    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    def detect(self, source_dir: Path) -> AdapterMatch:
        missing_required: list[str] = []
        found_matched: list[str] = []

        for req_file in REQUIRED_FILES:
            file_path = source_dir / req_file
            if file_path.exists():
                found_matched.append(req_file)
            else:
                missing_required.append(req_file)

        if missing_required:
            return AdapterMatch(
                matched=False,
                confidence=0.0,
                reason=f"Missing required files: {missing_required}",
                matched_files=tuple(found_matched),
            )

        # Check one field from each semantic alias group and compute the
        # complete source-header fingerprint. AIS 2.1.0 uses gaze_timestamp_ns
        # and scene_x/y_normalized; older exports used eye_timestamp_ns and
        # binocular_x/y_norm.
        try:
            header = read_csv_header(source_dir / "gaze.csv")
            header_set = set(header)
            missing_groups = [
                aliases for aliases in GAZE_REQUIRED_COLUMN_ALIASES
                if not (set(aliases) & header_set)
            ]
            if missing_groups:
                missing_cols = [
                    " or ".join(aliases) for aliases in missing_groups
                ]
                return AdapterMatch(
                    matched=False,
                    confidence=0.0,
                    reason=(
                        "gaze.csv header missing required columns: "
                        + "; ".join(missing_cols)
                    ),
                    matched_files=tuple(found_matched),
                )

            normalized_header = ",".join(sorted(header)).encode("utf-8")
            schema_fingerprint = hashlib.sha256(normalized_header).hexdigest()[:16]
        except Exception as e:
            return AdapterMatch(
                matched=False,
                confidence=0.0,
                reason=f"Failed to read gaze.csv: {e}",
                matched_files=tuple(found_matched),
            )

        return AdapterMatch(
            matched=True,
            confidence=1.0,
            reason=f"Matched AIS Class 4 schema fingerprint {schema_fingerprint}",
            matched_files=tuple(found_matched),
        )

    def inspect(self, source_dir: Path) -> AdapterInspection:
        match = self.detect(source_dir)
        file_inspections: list[AdapterFileInspection] = []
        blocking_issues: list[AdapterIssue] = []
        warnings: list[AdapterIssue] = []

        all_files = list(REQUIRED_FILES) + list(RECOMMENDED_FILES)
        for rel_name in all_files:
            fp = source_dir / rel_name
            exists = fp.exists()
            size = fp.stat().st_size if exists else 0
            file_kind = "required" if rel_name in REQUIRED_FILES else "recommended"
            file_inspections.append(
                AdapterFileInspection(
                    relative_path=rel_name,
                    size_bytes=size,
                    exists=exists,
                    file_kind=file_kind,
                )
            )
            if not exists and rel_name in REQUIRED_FILES:
                blocking_issues.append(
                    AdapterIssue(
                        code="REQUIRED_FILE_MISSING",
                        severity="error",
                        message=f"Required file '{rel_name}' is missing",
                        params={"file": rel_name},
                    )
                )

        if not match.matched:
            if match.reason.startswith("gaze.csv header missing required columns:"):
                blocking_issues.append(
                    AdapterIssue(
                        code="SOURCE_SCHEMA_UNSUPPORTED",
                        severity="error",
                        message=match.reason,
                        params={"file": "gaze.csv"},
                    )
                )
            elif match.reason.startswith("Failed to read gaze.csv:"):
                blocking_issues.append(
                    AdapterIssue(
                        code="SOURCE_FILE_UNREADABLE",
                        severity="error",
                        message=match.reason,
                        params={"file": "gaze.csv"},
                    )
                )

        gaze_rows: Optional[int] = None
        if (source_dir / "gaze.csv").exists():
            try:
                gaze_rows = count_csv_rows(source_dir / "gaze.csv")
            except Exception as e:
                warnings.append(
                    AdapterIssue(
                        code="ROW_COUNT_FAILED",
                        severity="warning",
                        message=f"Could not count gaze.csv rows: {e}",
                    )
                )

        # scene_frames.csv is the authoritative scene frame timeline
        if (source_dir / "scene_frames.csv").exists():
            try:
                scene_header = read_csv_header(source_dir / "scene_frames.csv")
                req_scene_cols = {"scene_timestamp_ns", "video_frame_index"}
                if not (req_scene_cols <= set(scene_header)):
                    blocking_issues.append(
                        AdapterIssue(
                            code="SOURCE_SCHEMA_UNSUPPORTED",
                            severity="error",
                            message=f"scene_frames.csv missing required columns: {req_scene_cols - set(scene_header)}",
                        )
                    )
            except Exception as e:
                blocking_issues.append(
                    AdapterIssue(
                        code="SOURCE_FILE_UNREADABLE",
                        severity="error",
                        message=f"Could not read scene_frames.csv: {e}",
                    )
                )

        media_info = probe_media_file(source_dir / "scene.mp4")

        pupil_source_present = (source_dir / "pupil.csv").is_file()
        warnings.append(
            AdapterIssue(
                code=(
                    "AIS_PUPIL_PIXEL_MEASUREMENTS_PRESERVED"
                    if pupil_source_present else "AIS_PUPIL_SOURCE_MISSING"
                ),
                severity="info",
                message=(
                    "AIS pupil.csv measurements are preserved with the source files. "
                    "They are eye-frame pixel measurements, so canonical pupil-size "
                    "millimeters are unavailable without a verified calibration."
                    if pupil_source_present
                    else "No AIS pupil.csv source is available; pupil metrics will be unavailable."
                ),
            )
        )

        return AdapterInspection(
            adapter_id=AIS_GLASSES_ADAPTER_ID,
            adapter_version=AIS_GLASSES_ADAPTER_VERSION,
            matched=match.matched,
            confidence=match.confidence,
            files=tuple(file_inspections),
            gaze_rows_estimated=gaze_rows,
            scene_duration_s=media_info.duration_s,
            scene_width=media_info.width,
            scene_height=media_info.height,
            blocking_issues=tuple(blocking_issues),
            warnings=tuple(warnings),
            ignored_pii_fields=IGNORED_PII_FIELDS,
        )

    def quick_inspect_files(self, source_dir: Path) -> AdapterQuickInspection:
        """Side-effect-free inventory of required/recommended device files."""
        source = source_dir.resolve()
        required_found, required_missing = self._inventory(source, REQUIRED_FILES)
        optional_found, optional_missing = self._inventory(source, RECOMMENDED_FILES)
        unreadable = [
            name
            for name in (*required_found, *optional_found)
            if not os.access(source / name, os.R_OK)
        ]
        blocked = bool(required_missing) or any(
            name in REQUIRED_FILES for name in unreadable
        )
        return AdapterQuickInspection(
            adapter_id=AIS_GLASSES_ADAPTER_ID,
            required_found=tuple(required_found),
            required_missing=tuple(required_missing),
            optional_found=tuple(optional_found),
            optional_missing=tuple(optional_missing),
            unreadable_files=tuple(unreadable),
            import_eligible=not blocked,
            has_warnings=bool(optional_missing or unreadable),
        )

    @staticmethod
    def _inventory(source: Path, names: tuple[str, ...]) -> tuple[list[str], list[str]]:
        found: list[str] = []
        missing: list[str] = []
        for name in names:
            path = source / name
            if path.is_file() and not path.is_symlink():
                found.append(name)
            else:
                missing.append(name)
        return found, missing

    def build_conversion_plan(self, package_source_dir: Path) -> ConversionPlan:
        column_specs: list[ColumnMappingSpec] = []
        for spec in GAZE_COLUMN_SPECS:
            column_specs.append(
                ColumnMappingSpec(
                    source_column=spec.source_name,
                    internal_name=spec.internal_name,
                    target_type=spec.target_type,
                    unit=spec.unit,
                    required=spec.required,
                )
            )

        return ConversionPlan(
            adapter_id=AIS_GLASSES_ADAPTER_ID,
            adapter_version=AIS_GLASSES_ADAPTER_VERSION,
            gaze_source_file="gaze.csv",
            # The canonical video_timestamp.csv is staged from scene_frames.csv
            # before conversion runs; see canonical_projections.
            video_timestamp_file="video_timestamp.csv",
            column_mappings=tuple(column_specs),
            scene_video_file="scene.mp4",
            record_info_file=None,
            canonical_projections=CANONICAL_PROJECTIONS,
        )

# Register AisClass4Adapter in global registry
_AIS_CLASS4_ADAPTER = AisClass4Adapter()
try:
    get_global_registry().register(_AIS_CLASS4_ADAPTER)
except Exception:
    pass
