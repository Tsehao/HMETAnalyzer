from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

@dataclass
class SmoothingCarryState:
    """State carried across consecutive batches for boundary-safe smoothing."""
    trailing_samples: list[dict[str, Any]] = field(default_factory=list)
    last_t_session_us: Optional[int] = None
    filter_objs: dict[str, Any] = field(default_factory=dict)

@dataclass
class GapCarryState:
    """State carried across consecutive batches for boundary-safe gap detection & interpolation."""
    last_valid_sample: Optional[dict[str, Any]] = None
    pending_gap_samples: list[dict[str, Any]] = field(default_factory=list)
    last_t_session_us: Optional[int] = None

@dataclass
class PreprocessingCarryState:
    """Overall pipeline state carried across batches during streaming execution."""
    smoothing: SmoothingCarryState = field(default_factory=SmoothingCarryState)
    interpolation: GapCarryState = field(default_factory=GapCarryState)
    processed_rows_total: int = 0
    excluded_rows_total: int = 0
    reconstructed_rows_total: int = 0
    valid_rows_before: int = 0
    valid_rows_after: int = 0
    exclusion_reason_counts: dict[str, int] = field(default_factory=dict)
