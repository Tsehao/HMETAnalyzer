"""Operator-facing labels for immutable analysis-source identities.

The source id remains the only value used for persistence and routing.  This
module is deliberately presentation-only: it converts a source's creation
timestamp into the compact label used by the Analysis surfaces while keeping
the raw id available in tooltips and payloads.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo
from PySide6.QtCore import QCoreApplication


_LOCAL_TIMEZONE = ZoneInfo("Asia/Shanghai")


def source_created_timestamp(value: Any) -> str:
    """Return ``YYYYMMDDHHmm`` for an ISO timestamp, or an empty string.

    Source manifests store ``created_at_utc`` as an aware UTC timestamp.  A
    defensive parser is used here because legacy catalogs may contain a
    missing or naive value; a naive value is treated as UTC rather than being
    allowed to move the label by the machine's local timezone.
    """

    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(_LOCAL_TIMEZONE).strftime("%Y%m%d%H%M")
    except (OverflowError, ValueError):
        return ""


def analysis_source_display_name(
    source: Any = None,
    *,
    source_id: str | None = None,
    source_kind: str | None = None,
    created_at_utc: str | None = None,
    fallback: str | None = None,
    original_label: str | None = None,
) -> str:
    """Build one stable visible name without changing source identity.

    Synced external sources intentionally share the same Chinese prefix and
    differ by their publication timestamp.  The timestamp comes from the
    immutable source manifest, not from a filesystem path or a truncated UUID.
    """

    if source is not None:
        source_id = source_id or getattr(source, "source_id", None)
        source_kind = source_kind or getattr(source, "kind", None)
        created_at_utc = created_at_utc or getattr(source, "created_at_utc", None)
        fallback = fallback or getattr(source, "display_name", None)

    normalized_id = str(source_id or "").strip()
    normalized_kind = str(source_kind or "").strip().casefold()
    is_original = normalized_id == "original_scene" or normalized_kind == "original_scene"
    if is_original:
        return str(original_label or QCoreApplication.translate("AnalysisSourceDisplay", "Original scene dataset"))

    is_synced = normalized_kind in {"synced_external", "external_sync"} or normalized_id.startswith("sync:")
    if is_synced:
        timestamp = source_created_timestamp(created_at_utc)
        if getattr(source, "full_source_id", None):
            # Listed beside its full source, whose timestamp is usually the same.
            label = QCoreApplication.translate("AnalysisSourceDisplay", "Partial synced data (has saved work)")
            return f"{label} + {timestamp}" if timestamp else label
        return QCoreApplication.translate("AnalysisSourceDisplay", "Synced video + synced events + {timestamp}").format(timestamp=timestamp) if timestamp else QCoreApplication.translate("AnalysisSourceDisplay", "Synced video + synced events")

    return str(fallback or normalized_id or QCoreApplication.translate("AnalysisSourceDisplay", "Unnamed dataset"))


def analysis_source_tooltip(source: Any) -> str:
    """Return raw provenance details suitable for a Qt tooltip."""

    source_id = str(getattr(source, "source_id", "") or "")
    raw_name = str(getattr(source, "display_name", "") or "")
    timestamp = str(getattr(source, "created_at_utc", "") or "")
    details = [QCoreApplication.translate("AnalysisSourceDisplay", "Data source ID: {source_id}").format(source_id=source_id) if source_id else QCoreApplication.translate("AnalysisSourceDisplay", "Data source ID: —")]
    if raw_name:
        details.append(QCoreApplication.translate("AnalysisSourceDisplay", "Original name: {raw_name}").format(raw_name=raw_name))
    if timestamp:
        details.append(QCoreApplication.translate("AnalysisSourceDisplay", "Created (UTC): {timestamp}").format(timestamp=timestamp))
    return "\n".join(details)



# ----------------------------------------------------------------------
# Menu rows: short name + when it was made
# ----------------------------------------------------------------------
def _local_moment(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(_LOCAL_TIMEZONE)
    except (OverflowError, ValueError):
        return None


def option_time_text(value: Any) -> str:
    """``YYYY-MM-DD HH:MM`` in the label time zone, or ``""``."""
    moment = _local_moment(value)
    return moment.strftime("%Y-%m-%d %H:%M") if moment else ""


def option_stamp(value: Any) -> str:
    """Short ``MM-DD HH:MM`` shown at the right end of a closed picker."""
    moment = _local_moment(value)
    return moment.strftime("%m-%d %H:%M") if moment else ""


def _join(*parts: str) -> str:
    return " · ".join(p for p in parts if p)


def _created_part(created_at_utc: Any) -> str:
    text = option_time_text(created_at_utc)
    return QCoreApplication.translate("AnalysisSourceDisplay", "Created {time}").format(time=text) if text else ""


def analysis_source_short_name(source: Any) -> str:
    """The source's name without its timestamp (the menu row shows the time below)."""
    source_id = str(getattr(source, "source_id", "") or "")
    kind = str(getattr(source, "kind", "") or "").casefold()
    if source_id == "original_scene" or kind == "original_scene":
        return QCoreApplication.translate("AnalysisSourceDisplay", "Original scene dataset")
    if kind in {"synced_external", "external_sync"} or source_id.startswith("sync:"):
        if getattr(source, "full_source_id", None):
            return QCoreApplication.translate("AnalysisSourceDisplay", "Partial synced data (has saved work)")
        return QCoreApplication.translate("AnalysisSourceDisplay", "Synced video + synced events")
    return str(getattr(source, "display_name", "") or source_id
               or QCoreApplication.translate("AnalysisSourceDisplay", "Unnamed dataset"))


def analysis_source_option(source: Any) -> dict[str, str]:
    """One picker row for an analysis source: ``text``, ``detail``, ``stamp``, ``tooltip``."""
    source_id = str(getattr(source, "source_id", "") or "")
    created = getattr(source, "created_at_utc", "")
    is_original = source_id == "original_scene" or str(getattr(source, "kind", "")) == "original_scene"
    file_name = str(getattr(source, "video_file_name", "") or "")
    origin = (QCoreApplication.translate("AnalysisSourceDisplay", "Eye-tracker video")
              if is_original else
              QCoreApplication.translate("AnalysisSourceDisplay", "External camera"))
    detail = _join(_created_part(created) if not is_original else "", origin, file_name)
    return {
        "value": source_id,
        "text": analysis_source_short_name(source),
        "detail": detail,
        "stamp": "" if is_original else option_stamp(created),
        "tooltip": analysis_source_tooltip(source),
    }


def event_run_option(
    run_id: str,
    *,
    algorithm: str = "",
    created_at_utc: Any = "",
    label: str = "",
    total_events: int = 0,
) -> dict[str, str]:
    """One picker row for a computed Event run."""
    name = label or QCoreApplication.translate("AnalysisSourceDisplay", "Computed events · {algorithm}").format(
        algorithm=algorithm or "event")
    count = (QCoreApplication.translate("AnalysisSourceDisplay", "{count} events").format(count=int(total_events))
             if total_events else "")
    short_id = str(run_id or "")[:8]
    return {
        "value": str(run_id or ""),
        "text": name,
        "detail": _join(_created_part(created_at_utc), count,
                        QCoreApplication.translate("AnalysisSourceDisplay", "Run {id}").format(id=short_id) if short_id else ""),
        "stamp": option_stamp(created_at_utc),
        "tooltip": _join(f"event_run_id: {run_id}", f"{algorithm}" if algorithm else "",
                         f"created_at_utc: {created_at_utc}" if created_at_utc else ""),
    }


def vendor_events_option(value: str, total_events: int = 0) -> dict[str, str]:
    count = (QCoreApplication.translate("AnalysisSourceDisplay", "{count} events").format(count=int(total_events))
             if total_events else "")
    return {
        "value": value,
        "text": QCoreApplication.translate("AnalysisSourceDisplay", "Vendor events"),
        "detail": _join(QCoreApplication.translate("AnalysisSourceDisplay", "Exported by the eye tracker with the recording"), count),
        "stamp": "",
        "tooltip": "",
    }
