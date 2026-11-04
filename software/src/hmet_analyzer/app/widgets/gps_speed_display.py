"""GPS speed formatting at the UI boundary; source speeds remain in m/s."""

from __future__ import annotations

SPEED_MPS_TO_KMH = 3.6


def format_gps_speed(speed_mps: float | None) -> str:
    return f"{speed_mps * SPEED_MPS_TO_KMH:.1f} km/h" if speed_mps is not None else "— km/h"
