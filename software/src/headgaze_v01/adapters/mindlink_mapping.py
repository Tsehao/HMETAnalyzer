from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Optional


@dataclass(frozen=True)
class MindLinkSourceColumnSpec:
    source_name: str
    internal_name: str
    source_type: str
    target_type: str
    unit: Optional[str]
    nullable: bool
    semantic_status: str
    required: bool


MINDLINK_ADAPTER_ID: Final[str] = "mindlink"
MINDLINK_ADAPTER_VERSION: Final[str] = "1.0.0"
MINDLINK_DISPLAY_NAME: Final[str] = "MindLink (AdHawk)"
MINDLINK_VENDOR_NAME: Final[str] = "AdHawk"

MERGED_VIDEO_FILENAME: Final[str] = "session_merged.mp4"
MERGED_GAZE_FILENAME: Final[str] = "gaze_data_merged.csv"

GAZE_REQUIRED_COLUMNS: Final[tuple[str, ...]] = (
    "Timestamp",
    "Image_X",
    "Image_Y",
)

GAZE_COLUMN_SPECS: Final[tuple[MindLinkSourceColumnSpec, ...]] = (
    MindLinkSourceColumnSpec("Timestamp", "source_timestamp_ms", "float64", "int64", "s", False, "verified", True),
    MindLinkSourceColumnSpec("Image_X", "gaze_x_px", "float64", "float64", "norm", True, "verified", True),
    MindLinkSourceColumnSpec("Image_Y", "gaze_y_px", "float64", "float64", "norm", True, "verified", True),
    MindLinkSourceColumnSpec("Gaze_X_Left", "left_gaze_direction_x", "float64", "float64", None, True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_Y_Left", "left_gaze_direction_y", "float64", "float64", None, True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_Z_Left", "left_gaze_direction_z", "float64", "float64", None, True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_X_Right", "right_gaze_direction_x", "float64", "float64", None, True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_Y_Right", "right_gaze_direction_y", "float64", "float64", None, True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_Z_Right", "right_gaze_direction_z", "float64", "float64", None, True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_X", "combined_gaze_point_x_mm", "float64", "float64", "m", True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_Y", "combined_gaze_point_y_mm", "float64", "float64", "m", True, "verified", False),
    MindLinkSourceColumnSpec("Gaze_Z", "combined_gaze_point_z_mm", "float64", "float64", "m", True, "verified", False),
)

GAZE_COLUMN_MAP: Final[dict[str, str]] = {
    spec.source_name: spec.internal_name for spec in GAZE_COLUMN_SPECS
}

IGNORED_PII_FIELDS: Final[tuple[str, ...]] = (
    "meta_data.json/user_profile/name",
    "meta_data.json/user_profile/age",
    "meta_data.json/user_profile/gender",
    "meta_data.json/user_profile/ethnicity",
    "meta_data.json/user_profile/personalize_blob_id",
)

_SEGMENT_PATTERNS: Final[dict[str, re.Pattern[str]]] = {
    "VIDEO": re.compile(r"^session-(\d+)\.mp4$", re.IGNORECASE),
    "GAZE": re.compile(r"^gaze_data-(\d+)\.csv$", re.IGNORECASE),
    "PUPIL_DIAMETER": re.compile(r"^pupil_diameter_data-(\d+)\.csv$", re.IGNORECASE),
    "BLINK": re.compile(r"^blink_data-(\d+)\.csv$", re.IGNORECASE),
    "PUPIL_POSITION": re.compile(r"^pupil_position_data-(\d+)\.csv$", re.IGNORECASE),
    "IPD": re.compile(r"^ipd_data-(\d+)\.csv$", re.IGNORECASE),
    "IMU": re.compile(r"^imu_data-(\d+)\.csv$", re.IGNORECASE),
    "AUDIO": re.compile(r"^audio-(\d+)\.aac$", re.IGNORECASE),
}


@dataclass(frozen=True)
class MindLinkSegmentEntry:
    index: int
    file_name: str
    start_time_ms: Optional[int] = None
    end_time_ms: Optional[int] = None


@dataclass(frozen=True)
class MindLinkSegmentInventory:
    meta_valid: bool
    video_files: tuple[str, ...]
    gaze_files: tuple[str, ...]
    pupil_diameter_files: tuple[str, ...]
    blink_files: tuple[str, ...]
    pupil_position_files: tuple[str, ...]
    ipd_files: tuple[str, ...]
    imu_files: tuple[str, ...]
    audio_files: tuple[str, ...]
    video_entries: tuple[MindLinkSegmentEntry, ...]
    gaze_entries: tuple[MindLinkSegmentEntry, ...]
    declared_video_missing: tuple[str, ...]
    declared_gaze_missing: tuple[str, ...]
    manifest_video_start_ms: Optional[int]
    manifest_gaze_start_ms: Optional[int]
    gps_file: Optional[str]
    date_file: Optional[str]
    camera_config_file: Optional[str]


def _is_allowed_file(path: Path, *, allow_symlinks: bool) -> bool:
    try:
        if allow_symlinks:
            return path.is_file()
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def _coerce_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _scan_numeric_files(
    source_dir: Path, pattern: re.Pattern[str], *, allow_symlinks: bool = False
) -> list[MindLinkSegmentEntry]:
    matches: list[MindLinkSegmentEntry] = []
    try:
        children = sorted(source_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return matches
    for child in children:
        if not _is_allowed_file(child, allow_symlinks=allow_symlinks):
            continue
        m = pattern.match(child.name)
        if m:
            matches.append(MindLinkSegmentEntry(index=int(m.group(1)), file_name=child.name))
    matches.sort(key=lambda e: (e.index, e.file_name.casefold()))
    return matches


def discover_mindlink_segments(
    source_dir: Path, *, allow_symlinks: bool = False
) -> MindLinkSegmentInventory:
    """Discover MindLink recording files and segments without mutating disk."""
    meta_path = source_dir / "meta_data.json"
    meta_valid = False
    camera_config_file: Optional[str] = None
    manifest_entries_by_type: dict[str, list[MindLinkSegmentEntry]] = {
        key: [] for key in _SEGMENT_PATTERNS
    }
    declared_gps_name: Optional[str] = None

    if _is_allowed_file(meta_path, allow_symlinks=allow_symlinks):
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            payload = None
        if isinstance(payload, dict) and any(
            key in payload for key in ("manifest", "recording_config", "camera_config")
        ):
            meta_valid = True
            cam_cfg = payload.get("camera_config")
            if isinstance(cam_cfg, dict):
                cfg_raw = cam_cfg.get("config_file")
                if isinstance(cfg_raw, str) and cfg_raw.strip():
                    camera_config_file = cfg_raw.strip()
            manifest = payload.get("manifest")
            entries = manifest.get("entries") if isinstance(manifest, dict) else None
            if isinstance(entries, list):
                for raw_entry in entries:
                    if not isinstance(raw_entry, dict):
                        continue
                    file_name = str(raw_entry.get("file_name") or "").strip()
                    if not file_name:
                        continue
                    # Reject path traversal in untrusted manifest entries.
                    if Path(file_name).name != file_name:
                        continue
                    entry_type = str(raw_entry.get("type") or "").strip().upper()
                    attr = raw_entry.get("attribute")
                    attr_dict = attr if isinstance(attr, dict) else {}
                    idx = _coerce_int(attr_dict.get("index"))
                    if idx is None:
                        idx = 0
                    seg = MindLinkSegmentEntry(
                        index=idx,
                        file_name=file_name,
                        start_time_ms=_coerce_int(attr_dict.get("start_time_ms")),
                        end_time_ms=_coerce_int(attr_dict.get("end_time_ms")),
                    )
                    if entry_type in manifest_entries_by_type:
                        manifest_entries_by_type[entry_type].append(seg)
                    elif file_name.casefold() == "gps.csv":
                        declared_gps_name = file_name

    def _merge_ordered(entry_type: str) -> tuple[list[MindLinkSegmentEntry], list[str]]:
        declared = sorted(
            manifest_entries_by_type[entry_type],
            key=lambda e: (e.index, e.file_name.casefold()),
        )
        scanned = _scan_numeric_files(
            source_dir, _SEGMENT_PATTERNS[entry_type], allow_symlinks=allow_symlinks
        )
        existing_entries: list[MindLinkSegmentEntry] = []
        missing_names: list[str] = []
        seen_names: set[str] = set()

        for entry in declared:
            key = entry.file_name.casefold()
            if key in seen_names:
                continue
            seen_names.add(key)
            if _is_allowed_file(source_dir / entry.file_name, allow_symlinks=allow_symlinks):
                existing_entries.append(entry)
            else:
                missing_names.append(entry.file_name)

        for entry in scanned:
            key = entry.file_name.casefold()
            if key in seen_names:
                continue
            seen_names.add(key)
            existing_entries.append(entry)

        existing_entries.sort(key=lambda e: (e.index, e.file_name.casefold()))
        return existing_entries, missing_names

    video_entries, video_missing = _merge_ordered("VIDEO")
    gaze_entries, gaze_missing = _merge_ordered("GAZE")
    pupil_diam_entries, _ = _merge_ordered("PUPIL_DIAMETER")
    blink_entries, _ = _merge_ordered("BLINK")
    pupil_pos_entries, _ = _merge_ordered("PUPIL_POSITION")
    ipd_entries, _ = _merge_ordered("IPD")
    imu_entries, _ = _merge_ordered("IMU")
    audio_entries, _ = _merge_ordered("AUDIO")

    gps_candidate = declared_gps_name or "gps.csv"
    gps_file = (
        gps_candidate
        if _is_allowed_file(source_dir / gps_candidate, allow_symlinks=allow_symlinks)
        else None
    )
    date_file = (
        "date"
        if _is_allowed_file(source_dir / "date", allow_symlinks=allow_symlinks)
        else None
    )

    declared_videos = sorted(
        manifest_entries_by_type["VIDEO"],
        key=lambda e: (e.index, e.file_name.casefold()),
    )
    declared_gazes = sorted(
        manifest_entries_by_type["GAZE"],
        key=lambda e: (e.index, e.file_name.casefold()),
    )

    return MindLinkSegmentInventory(
        meta_valid=meta_valid,
        video_files=tuple(e.file_name for e in video_entries),
        gaze_files=tuple(e.file_name for e in gaze_entries),
        pupil_diameter_files=tuple(e.file_name for e in pupil_diam_entries),
        blink_files=tuple(e.file_name for e in blink_entries),
        pupil_position_files=tuple(e.file_name for e in pupil_pos_entries),
        ipd_files=tuple(e.file_name for e in ipd_entries),
        imu_files=tuple(e.file_name for e in imu_entries),
        audio_files=tuple(e.file_name for e in audio_entries),
        video_entries=tuple(video_entries),
        gaze_entries=tuple(gaze_entries),
        declared_video_missing=tuple(video_missing),
        declared_gaze_missing=tuple(gaze_missing),
        manifest_video_start_ms=(
            declared_videos[0].start_time_ms if declared_videos else None
        ),
        manifest_gaze_start_ms=(
            declared_gazes[0].start_time_ms if declared_gazes else None
        ),
        gps_file=gps_file,
        date_file=date_file,
        camera_config_file=camera_config_file,
    )
