from __future__ import annotations

from typing import Literal, Optional
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

from headgaze_v01.preprocessing.method_registry import (
    is_known_method,
    validate_parameters,
)
from headgaze_v01.preprocessing.serialization import (
    compute_config_sha256,
    to_canonical_dict,
    to_canonical_json_bytes,
)


def _check_registered_method(stage: str, label: str, value: str) -> str:
    """Membership check against the preprocessing method registry ("none" is always accepted)."""
    if not is_known_method(stage, value):
        raise ValueError(f"Unsupported {label} method: '{value}'")
    return value


class ValidityFilterConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    enabled: bool = True
    method: str = "gaze_valid"
    # Extra exclusions, off by default. They apply whatever the method is.
    exclude_blinks: bool = False
    blink_padding_ms: int = Field(0, ge=0, le=1000)
    exclude_out_of_frame: bool = False

    @model_serializer(mode="wrap")
    def serialize_without_unused_exclusions(self, handler):
        """Leave out exclusions that are off, so older configs keep their hash."""
        data = handler(self)
        if not self.exclude_blinks:
            data.pop("exclude_blinks", None)
            data.pop("blink_padding_ms", None)
        if not self.exclude_out_of_frame:
            data.pop("exclude_out_of_frame", None)
        return data

    @field_validator("method")
    @classmethod
    def validate_method_registered(cls, value: str) -> str:
        return _check_registered_method("validity", "validity filter", value)

    @model_validator(mode="after")
    def validate_validity_filter(self) -> "ValidityFilterConfig":
        if not self.enabled:
            return self
        validate_parameters("validity", self.method, {})
        return self

class SmoothingConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    enabled: bool = False
    method: str = "none"
    window_ms: Optional[int] = None
    window_unit: Literal["ms"] = "ms"
    poly_order: Optional[int] = None
    look_ahead: Optional[int] = None
    min_cutoff: Optional[float] = None
    beta_: Optional[float] = None
    d_cutoff: Optional[float] = None

    @field_validator("method")
    @classmethod
    def validate_method_registered(cls, value: str) -> str:
        return _check_registered_method("smoothing", "smoothing", value)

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

        validate_parameters("smoothing", self.method, self.model_dump(mode="python"))
        return self

class InterpolationConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    enabled: bool = False
    method: str = "none"
    max_gap_ms: Optional[int] = None
    max_gap_unit: Literal["ms"] = "ms"

    @field_validator("method")
    @classmethod
    def validate_method_registered(cls, value: str) -> str:
        return _check_registered_method("interpolation", "interpolation", value)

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
        validate_parameters("interpolation", self.method, self.model_dump(mode="python"))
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
