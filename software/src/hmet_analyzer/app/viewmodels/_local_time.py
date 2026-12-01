"""Local display text for stored UTC timestamps."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def local_time_text(value: Any) -> str:
    """Format a stored UTC timestamp in the user's local time."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")
