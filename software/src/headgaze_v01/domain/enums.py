from __future__ import annotations

from enum import Enum

class PackageStatus(str, Enum):
    STAGING = "staging"
    READY = "ready"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"

class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

class FrameMappingMethod(str, Enum):
    VIDEO_TIMESTAMP_INTERVAL = "video_timestamp_interval"
    SOURCE_FRAME_VALIDATED = "source_frame_validated"
    AIS_TIMESTAMP_FALLBACK = "ais_timestamp_fallback"
    UNMAPPED = "unmapped"

class QCScope(str, Enum):
    SOURCE = "source"
    SCHEMA = "schema"
    TEMPORAL = "temporal"
    COORDINATE = "coordinate"
    FRAME = "frame"
    GAZE = "gaze"
    PRIVACY = "privacy"
