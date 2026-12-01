from __future__ import annotations

from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

from headgaze_v01.domain.enums import JobStatus
from headgaze_v01.domain.validation import validate_utc_datetime
from headgaze_v01.preprocessing.config import PreprocessingConfig

class PreprocessingRunRequest(BaseModel):
    """Immutable command to start a preprocessing run.

    Frozen before task submission so runtime UI modifications do not mutate the running request.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")

    project_id: str
    recording_id: str
    config: PreprocessingConfig
    preprocess_run_id: Optional[str] = None

class PreprocessingQualityMetrics(BaseModel):
    """Metrics tracking quality and sample state transitions through preprocessing pipeline."""
    model_config = ConfigDict(extra="forbid")

    total_samples: int = Field(..., ge=0)
    valid_samples_before: int = Field(..., ge=0)
    valid_samples_after: int = Field(..., ge=0)
    interpolated_samples: int = Field(0, ge=0)
    smoothed_samples: int = Field(0, ge=0)
    excluded_samples: int = Field(0, ge=0)
    exclusion_reasons: dict[str, int] = Field(default_factory=dict)

class PreprocessingExclusionRecord(BaseModel):
    """Record describing a single excluded sample and the rationale."""
    model_config = ConfigDict(extra="forbid")

    sample_id: int
    t_session_us: int
    reason: str
    original_gaze_valid: int

class PreprocessingRunSummary(BaseModel):
    """Summary of a completed or executing preprocessing job."""
    model_config = ConfigDict(extra="forbid")

    job_id: str
    status: JobStatus
    project_id: str
    recording_id: str
    preprocess_run_id: Optional[str] = None
    started_at_utc: datetime
    completed_at_utc: Optional[datetime] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    quality_metrics: Optional[PreprocessingQualityMetrics] = None

    @field_validator("started_at_utc", "completed_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str | None) -> datetime | None:
        if v is None:
            return None
        return validate_utc_datetime(v)
