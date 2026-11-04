"""Shared application icon for the Qt frontends and macOS bundle."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QGuiApplication, QIcon


_APP_ICON_PATH = Path(__file__).resolve().parent / "assets" / "app_icon.png"


def application_icon_path() -> Path:
    """Return the packaged square HMET mark used as the application icon."""

    return _APP_ICON_PATH


def application_icon() -> QIcon:
    """Load the square HMET mark as a Qt icon."""

    return QIcon(str(_APP_ICON_PATH))


def install_application_icon(app: QGuiApplication) -> bool:
    """Set the default icon for all windows created by the Qt application."""

    icon = application_icon()
    if icon.isNull():
        return False
    app.setWindowIcon(icon)
    return True
