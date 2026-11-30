from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Optional

from headgaze_v01.adapters.base import (
    AdapterDescriptor,
    AdapterFileInspection,
    AdapterInspection,
    AdapterIssue,
    AdapterMatch,
    AdapterQuickInspection,
    CanonicalFileProjection,
    ColumnMappingSpec,
    ConversionPlan,
    DeviceAdapter,
)
from headgaze_v01.adapters.mindlink_mapping import (
    GAZE_COLUMN_SPECS,
    GAZE_REQUIRED_COLUMNS,
    IGNORED_PII_FIELDS,
    MERGED_GAZE_FILENAME,
    MERGED_VIDEO_FILENAME,
    MINDLINK_ADAPTER_ID,
    MINDLINK_ADAPTER_VERSION,
    MINDLINK_DISPLAY_NAME,
    MINDLINK_VENDOR_NAME,
    discover_mindlink_segments,
)
from headgaze_v01.adapters.registry import get_global_registry
from headgaze_v01.infrastructure.csv_reader import count_csv_rows, read_csv_header
from headgaze_v01.infrastructure.media_probe import FrameCountPolicy, probe_media_file

_CAMERA_CONFIG_DIM_RE = re.compile(r"(\d{3,5})x(\d{3,5})")


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


class MindLinkAdapter(DeviceAdapter):
    def __init__(self) -> None:
        self._descriptor = AdapterDescriptor(
            adapter_id=MINDLINK_ADAPTER_ID,
            adapter_version=MINDLINK_ADAPTER_VERSION,
            display_name=MINDLINK_DISPLAY_NAME,
            vendor_name=MINDLINK_VENDOR_NAME,
        )

    @property
    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    def detect(self, source_dir: Path) -> AdapterMatch:
        inv = discover_mindlink_segments(source_dir)
        matched_files: list[str] = []
        if (source_dir / "meta_data.json").is_file() and not (source_dir / "meta_data.json").is_symlink():
            matched_files.append("meta_data.json")
        matched_files.extend(inv.gaze_files)
        matched_files.extend(inv.video_files)

        if not inv.meta_valid:
            return AdapterMatch(
                matched=False,
                confidence=0.0,
                reason="Missing or invalid MindLink meta_data.json",
                matched_files=tuple(matched_files),
            )
        if not inv.gaze_files or not inv.video_files:
            missing = []
            if not inv.gaze_files:
                missing.append("gaze_data-*.csv")
            if not inv.video_files:
                missing.append("session-*.mp4")
            return AdapterMatch(
                matched=False,
                confidence=0.0,
                reason=f"Missing required MindLink files: {missing}",
                matched_files=tuple(matched_files),
            )
        if inv.declared_gaze_missing or inv.declared_video_missing:
            missing_declared = [*inv.declared_gaze_missing, *inv.declared_video_missing]
            return AdapterMatch(
                matched=False,
                confidence=0.0,
                reason=f"Missing declared MindLink segment files: {missing_declared}",
                matched_files=tuple(matched_files),
            )

        try:
            header = read_csv_header(source_dir / inv.gaze_files[0])
            header_set = set(header)
            req_cols = set(GAZE_REQUIRED_COLUMNS)
            if not (req_cols <= header_set):
                missing_cols = sorted(req_cols - header_set)
                return AdapterMatch(
                    matched=False,
                    confidence=0.0,
                    reason=f"{inv.gaze_files[0]} missing required columns: {missing_cols}",
                    matched_files=tuple(matched_files),
                )
            normalized_header = ",".join(sorted(header)).encode("utf-8")
            schema_fingerprint = hashlib.sha256(normalized_header).hexdigest()[:16]
        except Exception as exc:
            return AdapterMatch(
                matched=False,
                confidence=0.0,
                reason=f"Failed to read {inv.gaze_files[0]}: {exc}",
                matched_files=tuple(matched_files),
            )

        return AdapterMatch(
            matched=True,
            confidence=1.0,
            reason=f"Matched AdHawk MindLink schema fingerprint {schema_fingerprint}",
            matched_files=tuple(matched_files),
        )

    def inspect(self, source_dir: Path) -> AdapterInspection:
        match = self.detect(source_dir)
        inv = discover_mindlink_segments(source_dir)
        file_inspections: list[AdapterFileInspection] = []
        blocking_issues: list[AdapterIssue] = []
        warnings: list[AdapterIssue] = []

        meta_path = source_dir / "meta_data.json"
        meta_exists = meta_path.is_file() and not meta_path.is_symlink()
        file_inspections.append(
            AdapterFileInspection(
                relative_path="meta_data.json",
                size_bytes=meta_path.stat().st_size if meta_exists else 0,
                exists=meta_exists,
                file_kind="required",
            )
        )
        if not meta_exists:
            blocking_issues.append(
                AdapterIssue(
                    code="REQUIRED_FILE_MISSING",
                    severity="error",
                    message="Required file 'meta_data.json' is missing",
                    params={"file": "meta_data.json"},
                )
            )
        elif not inv.meta_valid:
            blocking_issues.append(
                AdapterIssue(
                    code="SOURCE_SCHEMA_UNSUPPORTED",
                    severity="error",
                    message="meta_data.json does not contain a valid MindLink manifest",
                    params={"file": "meta_data.json"},
                )
            )

        gaze_list = list(inv.gaze_files) if inv.gaze_files else ["gaze_data-0.csv"]
        video_list = list(inv.video_files) if inv.video_files else ["session-0.mp4"]
        required_names = _dedupe_preserve(
            [
                *gaze_list,
                *inv.declared_gaze_missing,
                *video_list,
                *inv.declared_video_missing,
            ]
        )
        for rel_name in required_names:
            fp = source_dir / rel_name
            exists = fp.is_file() and not fp.is_symlink()
            file_inspections.append(
                AdapterFileInspection(
                    relative_path=rel_name,
                    size_bytes=fp.stat().st_size if exists else 0,
                    exists=exists,
                    file_kind="required",
                )
            )
            if not exists:
                blocking_issues.append(
                    AdapterIssue(
                        code="REQUIRED_FILE_MISSING",
                        severity="error",
                        message=f"Required file '{rel_name}' is missing",
                        params={"file": rel_name},
                    )
                )

        recommended_present = _dedupe_preserve(
            [
                *inv.pupil_diameter_files,
                *inv.blink_files,
                *inv.pupil_position_files,
                *inv.ipd_files,
                *inv.imu_files,
                *inv.audio_files,
                *([] if inv.gps_file is None else [inv.gps_file]),
                *([] if inv.date_file is None else [inv.date_file]),
            ]
        )
        for rel_name in recommended_present:
            fp = source_dir / rel_name
            exists = fp.is_file() and not fp.is_symlink()
            file_inspections.append(
                AdapterFileInspection(
                    relative_path=rel_name,
                    size_bytes=fp.stat().st_size if exists else 0,
                    exists=exists,
                    file_kind="recommended",
                )
            )

        gaze_rows: Optional[int] = None
        if inv.gaze_files:
            total_rows = 0
            for gaze_name in inv.gaze_files:
                gaze_path = source_dir / gaze_name
                try:
                    header = read_csv_header(gaze_path)
                    missing_cols = set(GAZE_REQUIRED_COLUMNS) - set(header)
                    if missing_cols:
                        blocking_issues.append(
                            AdapterIssue(
                                code="SOURCE_SCHEMA_UNSUPPORTED",
                                severity="error",
                                message=f"{gaze_name} missing required columns: {sorted(missing_cols)}",
                                params={"file": gaze_name},
                            )
                        )
                    total_rows += count_csv_rows(gaze_path)
                except Exception as exc:
                    blocking_issues.append(
                        AdapterIssue(
                            code="SOURCE_FILE_UNREADABLE",
                            severity="error",
                            message=f"Could not read {gaze_name}: {exc}",
                            params={"file": gaze_name},
                        )
                    )
            gaze_rows = total_rows

        scene_width: Optional[int] = None
        scene_height: Optional[int] = None
        total_duration_s: Optional[float] = None
        if inv.video_files:
            durations: list[float] = []
            for idx, video_name in enumerate(inv.video_files):
                media_info = probe_media_file(
                    source_dir / video_name,
                    frame_count_policy=FrameCountPolicy.METADATA_ONLY,
                )
                if idx == 0:
                    scene_width = media_info.width
                    scene_height = media_info.height
                if media_info.duration_s is not None:
                    durations.append(float(media_info.duration_s))
            if durations:
                total_duration_s = sum(durations)

        if (scene_width is None or scene_height is None) and inv.camera_config_file:
            dim_match = _CAMERA_CONFIG_DIM_RE.search(inv.camera_config_file)
            if dim_match:
                scene_width = scene_width or int(dim_match.group(1))
                scene_height = scene_height or int(dim_match.group(2))

        if len(inv.video_files) > 1:
            warnings.append(
                AdapterIssue(
                    code="MINDLINK_MULTISEGMENT_MERGE",
                    severity="info",
                    message=(
                        f"Detected {len(inv.video_files)} MindLink video segments; "
                        f"importing will losslessly merge them into '{MERGED_VIDEO_FILENAME}'."
                    ),
                )
            )
        if inv.gps_file is None:
            warnings.append(
                AdapterIssue(
                    code="MINDLINK_GPS_SOURCE_MISSING",
                    severity="info",
                    message="No MindLink gps.csv found; GPS Epoch alignment will be unavailable.",
                )
            )

        return AdapterInspection(
            adapter_id=MINDLINK_ADAPTER_ID,
            adapter_version=MINDLINK_ADAPTER_VERSION,
            matched=match.matched,
            confidence=match.confidence,
            files=tuple(file_inspections),
            gaze_rows_estimated=gaze_rows,
            scene_duration_s=total_duration_s,
            scene_width=scene_width,
            scene_height=scene_height,
            blocking_issues=tuple(blocking_issues),
            warnings=tuple(warnings),
            ignored_pii_fields=IGNORED_PII_FIELDS,
        )

    def quick_inspect_files(self, source_dir: Path) -> AdapterQuickInspection:
        """Side-effect-free inventory of required and optional MindLink files."""
        source = source_dir.resolve()
        inv = discover_mindlink_segments(source)

        required_found: list[str] = []
        required_missing: list[str] = []

        meta_path = source / "meta_data.json"
        if meta_path.is_file() and not meta_path.is_symlink() and inv.meta_valid:
            required_found.append("meta_data.json")
        else:
            required_missing.append("meta_data.json")

        if inv.gaze_files:
            required_found.extend(inv.gaze_files)
        else:
            required_missing.append("gaze_data-0.csv")
        required_missing.extend(inv.declared_gaze_missing)

        if inv.video_files:
            required_found.extend(inv.video_files)
        else:
            required_missing.append("session-0.mp4")
        required_missing.extend(inv.declared_video_missing)

        required_found = _dedupe_preserve(required_found)
        required_missing = _dedupe_preserve(required_missing)

        optional_found = _dedupe_preserve(
            [
                *inv.pupil_diameter_files,
                *inv.blink_files,
                *inv.pupil_position_files,
                *inv.ipd_files,
                *inv.imu_files,
                *inv.audio_files,
                *([] if inv.gps_file is None else [inv.gps_file]),
                *([] if inv.date_file is None else [inv.date_file]),
            ]
        )
        optional_missing: list[str] = []
        if not inv.pupil_diameter_files:
            optional_missing.append("pupil_diameter_data-0.csv")
        if not inv.blink_files:
            optional_missing.append("blink_data-0.csv")
        if inv.gps_file is None:
            optional_missing.append("gps.csv")

        unreadable = [
            name
            for name in (*required_found, *optional_found)
            if not os.access(source / name, os.R_OK)
        ]
        required_found_set = set(required_found)
        blocked = bool(required_missing) or any(
            name in required_found_set for name in unreadable
        )
        return AdapterQuickInspection(
            adapter_id=MINDLINK_ADAPTER_ID,
            required_found=tuple(required_found),
            required_missing=tuple(required_missing),
            optional_found=tuple(optional_found),
            optional_missing=tuple(optional_missing),
            unreadable_files=tuple(unreadable),
            import_eligible=not blocked,
            has_warnings=bool(optional_missing or unreadable),
        )

    def build_conversion_plan(self, package_source_dir: Path) -> ConversionPlan:
        inv = discover_mindlink_segments(package_source_dir, allow_symlinks=True)
        column_specs = [
            ColumnMappingSpec(
                source_column=spec.source_name,
                internal_name=spec.internal_name,
                target_type=spec.target_type,
                unit=spec.unit,
                required=spec.required,
            )
            for spec in GAZE_COLUMN_SPECS
        ]

        scene_video_file = (
            MERGED_VIDEO_FILENAME
            if len(inv.video_files) > 1
            else (inv.video_files[0] if inv.video_files else "session-0.mp4")
        )
        gaze_source_file = (
            MERGED_GAZE_FILENAME
            if len(inv.gaze_files) > 1
            else (inv.gaze_files[0] if inv.gaze_files else "gaze_data-0.csv")
        )

        return ConversionPlan(
            adapter_id=MINDLINK_ADAPTER_ID,
            adapter_version=MINDLINK_ADAPTER_VERSION,
            gaze_source_file=gaze_source_file,
            video_timestamp_file="video_timestamp.csv",
            column_mappings=tuple(column_specs),
            scene_video_file=scene_video_file,
            record_info_file=None,
            canonical_projections=(
                CanonicalFileProjection(
                    canonical_name="sceneview.mp4",
                    source_file=scene_video_file,
                ),
            ),
        )


_MINDLINK_ADAPTER = MindLinkAdapter()
try:
    get_global_registry().register(_MINDLINK_ADAPTER)
except Exception:
    pass
