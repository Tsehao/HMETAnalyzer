from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Optional

@dataclass(frozen=True)
class SourceColumnSpec:
    source_name: str
    internal_name: str
    source_type: str
    target_type: str
    unit: Optional[str]
    nullable: bool
    semantic_status: str
    required: bool

SOL_GLASSES_ADAPTER_ID: Final[str] = "sol_glasses"
SOL_GLASSES_ADAPTER_VERSION: Final[str] = "1.0.0"
SOL_GLASSES_DISPLAY_NAME: Final[str] = "Sol Glasses Eye Tracker"
SOL_GLASSES_VENDOR_NAME: Final[str] = "Sol Glasses"

REQUIRED_FILES: Final[tuple[str, ...]] = (
    "gaze_data.csv",
    "video_timestamp.csv",
    "sceneview.mp4",
)

RECOMMENDED_FILES: Final[tuple[str, ...]] = (
    "rawGazeDataOnScene.csv",
    "left_eye_video_timestamp.csv",
    "right_eye_video_timestamp.csv",
    "left_eye.mp4",
    "right_eye.mp4",
    "record_info.json",
)

GAZE_COLUMN_SPECS: Final[tuple[SourceColumnSpec, ...]] = (
    SourceColumnSpec("timestamp", "source_timestamp_ms", "int64", "int64", "ms", False, "verified", True),
    SourceColumnSpec("gaze_valid", "gaze_valid", "int32", "bool", None, False, "verified", True),
    SourceColumnSpec("gaze_pos_x", "gaze_x_px", "float64", "float64", "px", True, "verified", True),
    SourceColumnSpec("gaze_pos_y", "gaze_y_px", "float64", "float64", "px", True, "verified", True),
    SourceColumnSpec("left_pupil_size", "left_pupil_size_mm", "float64", "float64", "mm", True, "unknown", False),
    SourceColumnSpec("right_pupil_size", "right_pupil_size_mm", "float64", "float64", "mm", True, "unknown", False),
    SourceColumnSpec("left_eye_3d_gaze_valid", "left_gaze_direction_valid", "int32", "bool", None, False, "verified", False),
    SourceColumnSpec("left_eye_3d_gaze_dir_x", "left_gaze_direction_x", "float64", "float64", None, True, "verified", False),
    SourceColumnSpec("left_eye_3d_gaze_dir_y", "left_gaze_direction_y", "float64", "float64", None, True, "verified", False),
    SourceColumnSpec("left_eye_3d_gaze_dir_z", "left_gaze_direction_z", "float64", "float64", None, True, "verified", False),
    SourceColumnSpec("right_eye_3d_gaze_valid", "right_gaze_direction_valid", "int32", "bool", None, False, "verified", False),
    SourceColumnSpec("right_eye_3d_gaze_dir_x", "right_gaze_direction_x", "float64", "float64", None, True, "verified", False),
    SourceColumnSpec("right_eye_3d_gaze_dir_y", "right_gaze_direction_y", "float64", "float64", None, True, "verified", False),
    SourceColumnSpec("right_eye_3d_gaze_dir_z", "right_gaze_direction_z", "float64", "float64", None, True, "verified", False),
    SourceColumnSpec("combined_3d_gaze_valid", "combined_gaze_valid", "int32", "bool", None, False, "verified", False),
    SourceColumnSpec("combined_3d_gaze_pos_x", "combined_gaze_point_x_mm", "float64", "float64", "mm", True, "verified", False),
    SourceColumnSpec("combined_3d_gaze_pos_y", "combined_gaze_point_y_mm", "float64", "float64", "mm", True, "verified", False),
    SourceColumnSpec("combined_3d_gaze_pos_z", "combined_gaze_point_z_mm", "float64", "float64", "mm", True, "verified", False),
    SourceColumnSpec("left_blink_count", "left_blink_counter_raw", "int64", "int64", None, True, "verified", False),
    SourceColumnSpec("right_blink_count", "right_blink_counter_raw", "int64", "int64", None, True, "verified", False),
)

VIDEO_TIMESTAMP_COLUMN_SPECS: Final[tuple[SourceColumnSpec, ...]] = (
    SourceColumnSpec("timestamp", "scene_frame_timestamp_ms", "int64", "int64", "ms", False, "verified", True),
    SourceColumnSpec("frame_index", "scene_frame_index", "int64", "int64", None, False, "verified", True),
)

VENDOR_GAZE_COLUMN_SPECS: Final[tuple[SourceColumnSpec, ...]] = (
    SourceColumnSpec("Timestamp", "vendor_timestamp_ms", "int64", "int64", "ms", False, "vendor_derived", True),
    SourceColumnSpec("Gaze Valid", "vendor_gaze_valid", "bool", "bool", None, True, "vendor_derived", False),
    SourceColumnSpec("Gaze Position X", "vendor_gaze_x_px", "float64", "float64", "px", True, "vendor_derived", False),
    SourceColumnSpec("Gaze Position Y", "vendor_gaze_y_px", "float64", "float64", "px", True, "vendor_derived", False),
    SourceColumnSpec("Event Name", "vendor_event_type", "string", "string", None, True, "vendor_derived", False),
    SourceColumnSpec("Count", "vendor_event_number_raw", "int64", "int64", None, True, "vendor_derived", False),
    SourceColumnSpec("Onset Timestamp", "vendor_onset_timestamp_ms", "int64", "int64", "ms", True, "vendor_derived", False),
    SourceColumnSpec("Offset Timestamp", "vendor_offset_timestamp_ms", "int64", "int64", "ms", True, "vendor_derived", False),
    SourceColumnSpec("Duration", "vendor_duration_raw", "float64", "float64", None, True, "vendor_derived", False),
    SourceColumnSpec("Onset Position X", "vendor_onset_position_x_px", "float64", "float64", "px", True, "vendor_derived", False),
    SourceColumnSpec("Onset Position Y", "vendor_onset_position_y_px", "float64", "float64", "px", True, "vendor_derived", False),
    SourceColumnSpec("Offset Position X", "vendor_offset_position_x_px", "float64", "float64", "px", True, "vendor_derived", False),
    SourceColumnSpec("Offset Position Y", "vendor_offset_position_y_px", "float64", "float64", "px", True, "vendor_derived", False),
    SourceColumnSpec("Amplitude", "vendor_amplitude_raw", "float64", "float64", None, True, "vendor_derived", False),
    SourceColumnSpec("Velocity", "vendor_velocity_raw", "float64", "float64", None, True, "vendor_derived", False),
    SourceColumnSpec("Flow Vel X", "vendor_flow_velocity_x_raw", "float64", "float64", None, True, "vendor_derived", False),
    SourceColumnSpec("Flow Vel Y", "vendor_flow_velocity_y_raw", "float64", "float64", None, True, "vendor_derived", False),
)

GAZE_COLUMN_MAP: Final[dict[str, str]] = {
    spec.source_name: spec.internal_name for spec in GAZE_COLUMN_SPECS
}

VIDEO_TIMESTAMP_COLUMN_MAP: Final[dict[str, str]] = {
    spec.source_name: spec.internal_name for spec in VIDEO_TIMESTAMP_COLUMN_SPECS
}

VENDOR_GAZE_COLUMN_MAP: Final[dict[str, str]] = {
    spec.source_name: spec.internal_name for spec in VENDOR_GAZE_COLUMN_SPECS
}

IGNORED_PII_FIELDS: Final[tuple[str, ...]] = (
    "record_info.json/participant_info/name",
    "record_info.json/participant_info/date_of_birth",
    "record_info.json/participant_info/uuid",
)
