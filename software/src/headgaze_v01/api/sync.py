"""Public sync-preview surface for the app bridge (constants and pure helpers only).

File-reading sync operations are engine methods; this module only re-exports
names the bridge needs for cache keys and provider wiring.
"""

from __future__ import annotations

from headgaze_v01.application.media_resolver import stems_from_provider
from headgaze_v01.events.vendor import VENDOR_EVENT_SUMMARY_VERSION

__all__ = [
    "VENDOR_EVENT_SUMMARY_VERSION",
    "stems_from_provider",
]
