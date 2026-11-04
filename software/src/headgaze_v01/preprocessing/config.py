from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

from headgaze_v01.preprocessing.serialization import (
    compute_config_sha256,
    to_canonical_dict,
    to_canonical_json_bytes,
)

class ValidityFilterConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    enabled: bool = True
    method: Literal["gaze_valid", "none"] = "gaze_valid"

    @model_validator(mode="after")
    def validate_validity_filter(self) -> "ValidityFilterConfig":
        if not self.enabled:
            return self
        if self.method not in ("gaze_valid", "none"):
            raise ValueError(f"Unsupported validity filter method: '{self.method}'")
        return self

class SmoothingConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    enabled: bool = False
    method: Literal["moving_average", "savitzky_golay", "median", "heuristic", "one_euro", "none"] = "none"
    window_ms: Optional[int] = None
    window_unit: Literal["ms"] = "ms"
    poly_order: Optional[int] = None
    look_ahead: Optional[int] = None
    min_cutoff: Optional[float] = None
    beta_: Optional[float] = None
    d_cutoff: Optional[float] = None

    @model_validator(mode="after")
    def validate_smoothing(self) -> "SmoothingConfig":
        if not self.enabled:
            # When disabled, ignore parameters but retain them as-is
            return self
        
        if self.method in ("moving_average", "savitzky_golay", "median"):
            if self.window_ms is None or self.window_ms <= 0:
                raise ValueError(
                    f"Smoothing method '{self.method}' requires a positive window_ms (got {self.window_ms})"
                )
        
        if self.method == "savitzky_golay":
            if self.poly_order is not None:
                if self.poly_order <= 0:
                    raise ValueError(
                        f"Savitzky-Golay polynomial order must be a positive integer (got {self.poly_order})"
                    )
        
        if self.method == "heuristic":
            if self.look_ahead is None or self.look_ahead <= 0:
                raise ValueError("Smoothing method 'heuristic' requires positive look_ahead")
                
        if self.method == "one_euro":
            if self.min_cutoff is None or self.beta_ is None or self.d_cutoff is None:
                raise ValueError("Smoothing method 'one_euro' requires min_cutoff, beta_, and d_cutoff")

        return self

class InterpolationConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    enabled: bool = False
    method: Literal["linear", "cubic_spline", "none"] = "none"
    max_gap_ms: Optional[int] = None
    max_gap_unit: Literal["ms"] = "ms"

    @model_validator(mode="after")
    def validate_interpolation(self) -> "InterpolationConfig":
        if not self.enabled:
            # When disabled, ignore parameters but retain them as-is
            return self
        
        if self.method in ("linear", "cubic_spline"):
            if self.max_gap_ms is None or self.max_gap_ms <= 0:
                raise ValueError(
                    f"Interpolation method '{self.method}' requires a positive max_gap_ms (got {self.max_gap_ms})"
                )
        return self

class PreprocessingConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    validity: ValidityFilterConfig = Field(default_factory=ValidityFilterConfig)
    smoothing: SmoothingConfig = Field(default_factory=SmoothingConfig)
    interpolation: InterpolationConfig = Field(default_factory=InterpolationConfig)

    def canonical_json_bytes(self) -> bytes:
        """Return stable canonical UTF-8 JSON bytes."""
        return to_canonical_json_bytes(self)

    def sha256(self) -> str:
        """Return stable SHA-256 hex digest of the canonical configuration JSON."""
        return compute_config_sha256(self)

    def to_dict(self) -> dict:
        """Return primitive dictionary representation with exclude_none=False."""
        return to_canonical_dict(self)
