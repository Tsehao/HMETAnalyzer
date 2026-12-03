"""Single source of truth for the HMET Analyzer application version."""

from __future__ import annotations

__version__: str = "0.1.7"
APP_VERSION: str = __version__
APP_RELEASE_CHANNEL: str = "beta"
APP_RELEASE_DATE: str = "2026-12-03"  # shown in Settings > About and the BibTeX entry


def app_version_tag() -> str:
    """Return the version prefixed with ``v`` (e.g. ``v0.1.5``)."""
    return APP_VERSION if APP_VERSION.startswith("v") else f"v{APP_VERSION}"


def app_version_display(*, with_v: bool = False, separator: str = " ") -> str:
    """Return the human-facing version string including the release channel."""
    base = app_version_tag() if with_v else APP_VERSION
    if APP_RELEASE_CHANNEL:
        return f"{base}{separator}{APP_RELEASE_CHANNEL}"
    return base


__all__ = [
    "APP_RELEASE_CHANNEL",
    "APP_VERSION",
    "__version__",
    "app_version_display",
    "app_version_tag",
]
