from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator
from headgaze_v01.domain.enums import PackageStatus
from headgaze_v01.domain.validation import validate_utc_datetime

class SourceSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    
    total_files: int = Field(..., ge=0)
    total_bytes: int = Field(..., ge=0)
    # None is an explicit pending identity for relative-link imports.  It is
    # never filled with a metadata digest or partial media sample.
    source_hash_sha256: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    source_identity_status: Literal["pending", "verified", "failed"] = "verified"
    storage_mode: Literal["copy_all", "relative_link"] = "copy_all"
    copied_bytes: Optional[int] = Field(None, ge=0)
    linked_bytes: Optional[int] = Field(None, ge=0)

    @model_validator(mode="after")
    def validate_identity_state(self) -> SourceSummary:
        if self.source_identity_status == "verified" and self.source_hash_sha256 is None:
            raise ValueError("verified source identity requires a complete source hash")
        if self.source_identity_status == "pending" and self.source_hash_sha256 is not None:
            raise ValueError("pending source identity cannot carry a source hash")
        return self

class ImportRunRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    
    import_run_id: str = Field(..., pattern=r"^imp_(?:[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}|[0-7][0-9abcdefghjkmnp-tv-z]{25})$")
    started_at_utc: datetime
    completed_at_utc: datetime
    gaze_rows_total: int = Field(..., ge=0)
    scene_frames_total: Optional[int] = Field(None, ge=0)
    scene_width_px: Optional[int] = Field(None, ge=0)
    scene_height_px: Optional[int] = Field(None, ge=0)
    dimension_source: Optional[str] = None
    frame_index_base: int = Field(0, ge=0)
    import_warnings: list[str] = Field(default_factory=list)

    @field_validator("started_at_utc", "completed_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class SourceFileRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    
    relative_path: str
    size_bytes: int = Field(..., ge=0)
    sha256: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    file_kind: str
    hash_status: Literal["pending", "verified", "failed"] = "verified"

    @model_validator(mode="after")
    def validate_hash_state(self) -> SourceFileRecord:
        if self.hash_status == "verified" and self.sha256 is None:
            raise ValueError("verified source file requires a complete SHA-256 hash")
        if self.hash_status == "pending" and self.sha256 is not None:
            raise ValueError("pending source file cannot carry a SHA-256 hash")
        return self

class SourceFilesManifest(RootModel[list[SourceFileRecord]]):
    pass


class RelativeMediaFileRecord(BaseModel):
    """One declared original media file and its project-side relative link."""

    model_config = ConfigDict(extra="forbid")

    project_relative_path: str
    source_relative_path: str
    source_recording_relative_path: str
    media_role: str
    observed_size_bytes: int = Field(..., ge=0)
    observed_mtime_ns: int = Field(..., ge=0)
    source_identity_status: Literal["pending", "verified", "failed"] = "pending"
    link_status: Literal["linked", "missing", "changed", "failed"] = "linked"
    hash_status: Literal["pending", "verified", "failed"] = "pending"
    sha256: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    checked_at_utc: Optional[datetime] = None
    diagnostic: Optional[str] = None


class RelativeMediaManifest(BaseModel):
    """Versioned authority for links from one recording to raw media."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    storage_mode: Literal["relative_link"] = "relative_link"
    recording_id: str
    common_root_relative_path: str
    source_recording_relative_path: str
    source_identity_status: Literal["pending", "verified", "failed"] = "pending"
    files: list[RelativeMediaFileRecord] = Field(default_factory=list)

class RecordingManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    
    # 1.0.0 is the legacy copy-all contract. 1.1.0 adds explicit pending
    # source identity semantics for relative-link recordings.
    manifest_version: Literal["1.0.0", "1.1.0"] = "1.0.0"
    project_id: str = Field(..., pattern=r"^prj_(?:[a-z0-9_-]+|[0-7][0-9abcdefghjkmnp-tv-z]{25})$")
    recording_id: str = Field(..., pattern=r"^rec_(?:[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}|[0-7][0-9abcdefghjkmnp-tv-z]{25}|[0-9abcdefghjkmnp-tv-z]{10})$")
    # Participant identity is intentionally optional for backwards
    # compatibility with manifests written before Statistics Analysis was
    # introduced.  New imports persist the explicit participant label so the
    # statistics source picker can group several recordings without guessing.
    participant_id: Optional[str] = None
    status: PackageStatus
    adapter_id: str
    adapter_version: str
    schema_version: Literal["1.0.0"] = "1.0.0"
    created_at_utc: datetime
    updated_at_utc: datetime
    source_summary: SourceSummary
    import_run: Optional[ImportRunRecord] = None

    @field_validator("created_at_utc", "updated_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

    @model_validator(mode="after")
    def validate_ready_status(self) -> RecordingManifest:
        if (
            self.source_summary.storage_mode == "relative_link"
            and self.manifest_version != "1.1.0"
        ):
            raise ValueError(
                "relative-link recordings require manifest version 1.1.0"
            )
        if (
            self.source_summary.storage_mode == "copy_all"
            and self.manifest_version == "1.1.0"
            and self.source_summary.source_identity_status == "pending"
        ):
            raise ValueError(
                "pending source identity is only supported for relative-link recordings"
            )
        if self.status == PackageStatus.READY and self.import_run is None:
            raise ValueError("READY status package manifest must include a completed import_run record")
        return self

class ProjectManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    
    manifest_version: Literal["1.0.0"] = "1.0.0"
    project_id: str = Field(..., pattern=r"^prj_(?:[a-z0-9_-]+|[0-7][0-9abcdefghjkmnp-tv-z]{25})$")
    name: str
    slug: str
    description: Optional[str] = None
    created_at_utc: datetime
    updated_at_utc: datetime
    recording_count: int = Field(0, ge=0)
    last_active_recording_id: Optional[str] = None

    @field_validator("created_at_utc", "updated_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class EventRunManifest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    event_run_id: str
    event_source_mode: Literal["recompute", "device_native"]
    input_data_kind: Literal["canonical_raw", "preprocessed"]
    input_preprocess_run_id: Optional[str] = None
    input_data_sha256: str
    detector_id: str
    detector_version: str
    parameters_sha256: str
    created_at_utc: datetime
    total_events: int
    project_id: str
    recording_id: str

    @field_validator("created_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)
