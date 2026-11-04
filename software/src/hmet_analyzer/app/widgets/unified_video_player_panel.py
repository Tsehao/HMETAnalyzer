"""Shared presentation chrome for Analysis scene-video players."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QSize
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class UnifiedVideoPlayerPanel(QFrame):
    """Common player card that composes, but never owns, page behavior.

    The viewport and controls are supplied by the page. This class deliberately
    has no playback signals or frame logic so SYN, AOI, Tracking and Epoch can
    retain independent controllers and renderer interactions.
    """

    STANDARD_VIEWPORT_MIN_WIDTH = 320
    STANDARD_VIEWPORT_MIN_HEIGHT = 220
    STANDARD_VIEWPORT_MAX_HEIGHT = 420

    def __init__(
        self,
        title: str,
        parent: Optional[QWidget] = None,
        *,
        min_width: Optional[int] = None,
        min_viewport_height: Optional[int] = None,
        max_viewport_height: Optional[int] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("unifiedVideoPlayerPanel")
        self.setMinimumWidth(max(0, int(min_width if min_width is not None else 640)))
        self.setMinimumHeight(360)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._viewport: QWidget | None = None
        self._controls: QWidget | None = None
        self._status: QWidget | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        header = QWidget(self)
        header.setObjectName("unifiedVideoPlayerHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(10)
        self.title_label = QLabel(title, header)
        self.title_label.setObjectName("unifiedVideoPlayerTitle")
        self.title_label.setAccessibleName("Video player title")
        header_layout.addWidget(self.title_label)
        header_layout.addStretch(1)
        self._status_host = QWidget(header)
        self._status_host.setObjectName("unifiedVideoPlayerStatus")
        self._status_layout = QHBoxLayout(self._status_host)
        self._status_layout.setContentsMargins(0, 0, 0, 0)
        self._status_layout.setSpacing(0)
        header_layout.addWidget(self._status_host)
        root.addWidget(header)

        self._viewport_host = QWidget(self)
        self._viewport_host.setObjectName("unifiedVideoPlayerViewport")
        self._viewport_host.setMinimumSize(
            self.STANDARD_VIEWPORT_MIN_WIDTH,
            max(
                self.STANDARD_VIEWPORT_MIN_HEIGHT,
                int(min_viewport_height if min_viewport_height is not None else self.STANDARD_VIEWPORT_MAX_HEIGHT),
            ),
        )
        self._viewport_host.setMaximumHeight(
            max(
                self.STANDARD_VIEWPORT_MIN_HEIGHT,
                int(max_viewport_height if max_viewport_height is not None else self.STANDARD_VIEWPORT_MAX_HEIGHT),
            )
        )
        self._viewport_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._viewport_layout = QVBoxLayout(self._viewport_host)
        self._viewport_layout.setContentsMargins(0, 0, 0, 0)
        self._viewport_layout.setSpacing(0)
        root.addWidget(self._viewport_host, 1)

        self._controls_host = QWidget(self)
        self._controls_host.setObjectName("unifiedVideoPlayerControls")
        self._controls_layout = QVBoxLayout(self._controls_host)
        self._controls_layout.setContentsMargins(0, 0, 0, 0)
        self._controls_layout.setSpacing(8)
        root.addWidget(self._controls_host)

    def set_title(self, title: str) -> None:
        self.title_label.setText(str(title))

    def set_viewport(self, viewport: QWidget) -> None:
        self._apply_standard_viewport_constraints(viewport)
        self._viewport = self._replace_slot(self._viewport_layout, self._viewport, viewport)

    def set_controls_widget(self, controls: QWidget | None) -> None:
        self._controls = self._replace_slot(self._controls_layout, self._controls, controls)

    def set_status_widget(self, status: QWidget | None) -> None:
        self._status = self._replace_slot(self._status_layout, self._status, status)

    def viewport(self) -> QWidget | None:
        return self._viewport

    def controls_widget(self) -> QWidget | None:
        return self._controls

    def status_widget(self) -> QWidget | None:
        return self._status

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        viewport_width = max(self.STANDARD_VIEWPORT_MIN_WIDTH, int(width) - 32)
        viewport_height = min(
            self.STANDARD_VIEWPORT_MAX_HEIGHT,
            round(viewport_width * 9 / 16),
        )
        return max(360, viewport_height + 94)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(960, self.heightForWidth(960))

    @classmethod
    def _apply_standard_viewport_constraints(cls, viewport: QWidget) -> None:
        """Normalize renderer bounds without taking ownership of playback."""
        viewport.setMinimumWidth(max(viewport.minimumWidth(), cls.STANDARD_VIEWPORT_MIN_WIDTH))
        viewport.setMinimumHeight(max(viewport.minimumHeight(), cls.STANDARD_VIEWPORT_MIN_HEIGHT))
        viewport.setMaximumHeight(min(viewport.maximumHeight(), cls.STANDARD_VIEWPORT_MAX_HEIGHT))

    @staticmethod
    def _replace_slot(layout: QVBoxLayout | QHBoxLayout, previous: QWidget | None, next_widget: QWidget | None) -> QWidget | None:
        if previous is next_widget:
            return previous
        if previous is not None:
            layout.removeWidget(previous)
            previous.setParent(None)
            previous.hide()
        if next_widget is not None:
            layout.addWidget(next_widget)
        return next_widget
