from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Optional

from headgaze_v01.adapters.base import CanonicalColumnMap, CanonicalFileProjection

@dataclass(frozen=True)
class AisSourceColumnSpec:
    source_name: str
    internal_name: str
    source_type: str
    target_type: str
    unit: Optional[str]
    nullable: bool
    semantic_status: str
    required: bool

AIS_GLASSES_ADAPTER_ID: Final[str] = "ais_class4"
AIS_GLASSES_ADAPTER_VERSION: Final[str] = "1.2.0"
AIS_GLASSES_DISPLAY_NAME: Final[str] = "AIS Glasses (AIS Class 4)"
AIS_GLASSES_VENDOR_NAME: Final[str] = "AIS"

REQUIRED_FILES: Final[tuple[str, ...]] = (
    "gaze.csv",
    "scene_frames.csv",
    "scene.mp4",
)

RECOMMENDED_FILES: Final[tuple[str, ...]] = (
    "samples.csv",
    "eye_frames.csv",
    "eye_movement.csv",
    "blink.csv",
    "pupil.csv",
    "imu.csv",
    "events.csv",
    "clock_sync.csv",
    "session.json",
    "left_eye.mp4",
    "right_eye.mp4",
)

# Current 2.1.0 gaze.csv export columns used by the conversion pipeline.
# Coordinates are scene-normalized (0..1) and are scaled by the probed scene
# dimensions.  The field reader also accepts the previous names below.
GAZE_REQUIRED_COLUMNS: Final[tuple[str, ...]] = (
    "gaze_timestamp_ns",
    "binocular_valid",
    "scene_x_normalized",
    "scene_y_normalized",
)

# The timestamp and position columns changed names between AIS exports.  Each
# tuple is one semantic field and lists current name first, followed by
# supported historical aliases.
GAZE_REQUIRED_COLUMN_ALIASES: Final[tuple[tuple[str, ...], ...]] = (
    ("gaze_timestamp_ns", "eye_timestamp_ns"),
    ("binocular_valid",),
    ("scene_x_normalized", "binocular_x_norm"),
    ("scene_y_normalized", "binocular_y_norm"),
)

GAZE_COLUMN_SPECS: Final[tuple[AisSourceColumnSpec, ...]] = (
    AisSourceColumnSpec("gaze_timestamp_ns", "source_timestamp_ms", "int64", "int64", "ns", False, "verified", True),
    AisSourceColumnSpec("binocular_valid", "gaze_valid", "int32", "bool", None, False, "verified", True),
    AisSourceColumnSpec("scene_x_normalized", "gaze_x_px", "float64", "float64", "norm", True, "verified", True),
    AisSourceColumnSpec("scene_y_normalized", "gaze_y_px", "float64", "float64", "norm", True, "verified", True),
    AisSourceColumnSpec("filtered_scene_x_normalized", "gaze_x_px_filtered", "float64", "float64", "norm", True, "vendor_derived", False),
    AisSourceColumnSpec("filtered_scene_y_normalized", "gaze_y_px_filtered", "float64", "float64", "norm", True, "vendor_derived", False),
)

GAZE_COLUMN_MAP: Final[dict[str, str]] = {
    spec.source_name: spec.internal_name for spec in GAZE_COLUMN_SPECS
}

# Canonical (Sol-compatible) staged files every downstream service expects.
# scene_frames.csv -> video_timestamp.csv is rewritten with column renames
# and ns -> ms scaling; scene.mp4 -> sceneview.mp4 is a verbatim alias.
CANONICAL_PROJECTIONS: Final[tuple[CanonicalFileProjection, ...]] = (
    CanonicalFileProjection(
        canonical_name="video_timestamp.csv",
        source_file="scene_frames.csv",
        column_maps=(
            CanonicalColumnMap("scene_timestamp_ns", "timestamp", time_unit="ns"),
            CanonicalColumnMap("video_frame_index", "frame_index"),
        ),
    ),
    CanonicalFileProjection(
        canonical_name="sceneview.mp4",
        source_file="scene.mp4",
    ),
)

IGNORED_PII_FIELDS: Final[tuple[str, ...]] = (
    "session.json/participant/display_name",
    "session.json/session_id",
)
