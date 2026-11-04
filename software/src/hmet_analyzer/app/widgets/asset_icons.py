"""Small helpers for the supplied Create Project icon assets."""

from __future__ import annotations

from pathlib import Path
from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import QLabel


_ASSET_DIR = Path(__file__).resolve().parents[1] / "assets" / "create_project_icons"
_ANALYSIS_ASSET_DIR = Path(__file__).resolve().parents[1] / "assets" / "analysis_icons"


def icon_path(asset_name: str) -> Path:
    """Return a bundled icon asset by its supplied filename."""
    return _ASSET_DIR / asset_name


@lru_cache(maxsize=16)
def _cropped_source(asset_name: str) -> QPixmap:
    """Trim transparent export padding before an icon is scaled for Qt."""
    image = QImage(str(icon_path(asset_name))).convertToFormat(QImage.Format.Format_ARGB32)
    if image.isNull() or not image.hasAlphaChannel():
        return QPixmap.fromImage(image)
    # The supplied exports have very large transparent canvases.  Find their
    # content bounds on a small proxy, then crop the full-resolution image.
    proxy = image.scaled(
        256, 256, Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.FastTransformation,
    )
    left, top = proxy.width(), proxy.height()
    right = bottom = -1
    for y in range(proxy.height()):
        for x in range(proxy.width()):
            # Ignore the very faint halo around the exported marks: at small
            # UI sizes it otherwise makes the usable symbol look tiny.
            if proxy.pixelColor(x, y).alpha() > 16:
                left = min(left, x)
                top = min(top, y)
                right = max(right, x)
                bottom = max(bottom, y)
    if right < left or bottom < top:
        return QPixmap.fromImage(image)
    scale_x = image.width() / proxy.width()
    scale_y = image.height() / proxy.height()
    margin = 3
    source_left = max(0, int((left - margin) * scale_x))
    source_top = max(0, int((top - margin) * scale_y))
    source_right = min(image.width(), int((right + margin + 1) * scale_x))
    source_bottom = min(image.height(), int((bottom + margin + 1) * scale_y))
    return QPixmap.fromImage(image.copy(
        source_left,
        source_top,
        source_right - source_left,
        source_bottom - source_top,
    ))


def asset_icon(asset_name: str) -> QIcon:
    if asset_name.endswith(".svg"):
        return QIcon(str(icon_path(asset_name)))
    return QIcon(_cropped_source(asset_name))


@lru_cache(maxsize=16)
def analysis_asset_pixmap(asset_name: str) -> QPixmap:
    """Return the raw QPixmap for an analysis icon asset."""
    path = _ANALYSIS_ASSET_DIR / asset_name
    return QPixmap(str(path))


@lru_cache(maxsize=16)
def analysis_asset_icon(asset_name: str) -> QIcon:
    """Return one of the supplied Analysis navigation icons."""
    return QIcon(analysis_asset_pixmap(asset_name))


def analysis_asset_label(
    asset_name: str,
    size: int = 48,
    *,
    object_name: str = "",
    accessible_name: str = "",
) -> QLabel:
    """Return a QLabel presenting the square analysis icon."""
    label = QLabel()
    if object_name:
        label.setObjectName(object_name)
    if accessible_name:
        label.setAccessibleName(accessible_name)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setFixedSize(size, size)
    pixmap = analysis_asset_pixmap(asset_name).scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    label.setPixmap(pixmap)
    return label


def asset_label(
    asset_name: str,
    size: int,
    *,
    object_name: str,
    accessible_name: str,
) -> QLabel:
    label = QLabel()
    label.setObjectName(object_name)
    label.setAccessibleName(accessible_name)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setFixedSize(size, size)
    pixmap = _cropped_source(asset_name).scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    label.setPixmap(pixmap)
    return label

