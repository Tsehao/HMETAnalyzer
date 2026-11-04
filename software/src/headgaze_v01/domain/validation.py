"""Shared domain validation/time-provenance helpers.

Single home for the UTC datetime contract previously duplicated across
``api.contracts``, ``domain.manifests`` and ``preprocessing.models``;
``utc_now_iso`` is the write-side counterpart of the same contract.
"""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now_iso() -> str:
    """Return a UTC timestamp with an explicit offset for persisted provenance."""
    return datetime.now(timezone.utc).isoformat()


def validate_utc_datetime(value: datetime | str) -> datetime:
    """Parse an ISO datetime string or pass through a datetime, normalised to UTC.

    Naive datetimes are rejected so recorded provenance timestamps always carry
    an explicit offset. Optional fields keep their own ``None`` check at the
    call site; ``None`` is deliberately not accepted here.
    """
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception as e:
            raise ValueError(f"Invalid ISO datetime string: '{value}'") from e
    elif isinstance(value, datetime):
        dt = value
    else:
        raise ValueError(f"Expected datetime or ISO string, got {type(value)}")

    if dt.tzinfo is None:
        raise ValueError(f"Datetime must be timezone-aware (e.g., UTC): '{value}'")
    return dt.astimezone(timezone.utc)
