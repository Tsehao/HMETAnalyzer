from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Protocol

class AdapterError(Exception):
    def __init__(self, code: str, message: str, suggested_action: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.suggested_action = suggested_action

@dataclass(frozen=True)
class AdapterDescriptor:
    adapter_id: str
    adapter_version: str
    display_name: str
    vendor_name: str

@dataclass(frozen=True)
class AdapterMatch:
    matched: bool
    confidence: float
    reason: str
    matched_files: tuple[str, ...]

@dataclass(frozen=True)
class AdapterQuickInspection:
    """Side-effect-free file inventory for one device recording folder.

    Each device adapter owns its required/recommended filename rules; the
    engine and the batch coordinator only see this generic shape.
    """

    adapter_id: str
    required_found: tuple[str, ...]
    required_missing: tuple[str, ...]
    optional_found: tuple[str, ...]
    optional_missing: tuple[str, ...]
    unreadable_files: tuple[str, ...]
    import_eligible: bool
    has_warnings: bool

@dataclass(frozen=True)
class AdapterFileInspection:
    relative_path: str
    size_bytes: int
    exists: bool
    file_kind: str

@dataclass(frozen=True)
class AdapterIssue:
    code: str
    severity: str
    message: str
    params: dict[str, str] = field(default_factory=dict)

@dataclass(frozen=True)
class AdapterInspection:
    adapter_id: str
    adapter_version: str
    matched: bool
    confidence: float
    files: tuple[AdapterFileInspection, ...]
    gaze_rows_estimated: Optional[int] = None
    scene_duration_s: Optional[float] = None
    scene_width: Optional[int] = None
    scene_height: Optional[int] = None
    blocking_issues: tuple[AdapterIssue, ...] = field(default_factory=tuple)
    warnings: tuple[AdapterIssue, ...] = field(default_factory=tuple)
    ignored_pii_fields: tuple[str, ...] = field(default_factory=tuple)

@dataclass(frozen=True)
class ColumnMappingSpec:
    source_column: str
    internal_name: str
    target_type: str
    unit: Optional[str] = None
    required: bool = True

@dataclass(frozen=True)
class CanonicalColumnMap:
    """One source column projected into a canonical (Sol-compatible) file."""

    source_column: str
    canonical_column: str
    # Source time unit for scaling into milliseconds; None copies verbatim.
    time_unit: Optional[str] = None

@dataclass(frozen=True)
class CanonicalFileProjection:
    """Rule for staging a vendor file under a canonical project file name.

    Column-mapped projections are rewritten CSVs (e.g. scene_frames.csv ->
    video_timestamp.csv with ns -> ms scaling); projections without column
    maps are verbatim aliases (hardlink when possible, copy otherwise).
    """

    canonical_name: str
    source_file: str
    column_maps: tuple[CanonicalColumnMap, ...] = ()

@dataclass(frozen=True)
class ConversionPlan:
    adapter_id: str
    adapter_version: str
    gaze_source_file: str
    video_timestamp_file: str
    column_mappings: tuple[ColumnMappingSpec, ...]
    scene_width: Optional[int] = None
    scene_height: Optional[int] = None
    scene_video_file: str = "sceneview.mp4"
    record_info_file: Optional[str] = "record_info.json"
    canonical_projections: tuple[CanonicalFileProjection, ...] = ()

class DeviceAdapter(Protocol):
    @property
    def descriptor(self) -> AdapterDescriptor: ...
    def detect(self, source_dir: Path) -> AdapterMatch: ...
    def inspect(self, source_dir: Path) -> AdapterInspection: ...
    def quick_inspect_files(self, source_dir: Path) -> AdapterQuickInspection: ...
    def build_conversion_plan(self, package_source_dir: Path) -> ConversionPlan: ...
