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

