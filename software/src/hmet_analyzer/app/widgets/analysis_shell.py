"""Page4 analysis shell widgets.

These widgets deliberately own presentation and navigation only.  They do
not load projects, call controllers, or make assumptions about backend data.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QRect,
    QPropertyAnimation,
    QTimer,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.i18n import AppLanguage, LanguageManager, translate
from hmet_analyzer.app.widgets.analysis_icons import AnalysisLineIcon

# --- Analysis navigation rail (Plan A: opaque warm-gray rail) ---------------
# The rail replaces the former floating capsule: one continuous strip flush
# with the workspace's left edge, opaque #F2EFE8, 1 px right separator.
ANALYSIS_NAV_RAIL_WIDTH = 68        # former 56 px dock + the 12 px left inset
ANALYSIS_NAV_ITEM_WIDTH = 52
ANALYSIS_NAV_ITEM_HEIGHT = 58
ANALYSIS_NAV_ITEM_SPACING = 10
ANALYSIS_NAV_ICON_SIZE = 20
ANALYSIS_NAV_ICON_COLOR = "#667080"
ANALYSIS_NAV_TEXT_COLOR = "#596477"


@dataclass(frozen=True)
class AnalysisDockItem:
    """One visible Page4 analysis navigation entry."""

    source_title: str
    display_title: str
    stack_index: int | None
    icon_kind: str
    tooltip: str


class AnalysisDockButton(QPushButton):
    """A fixed-width icon-over-label navigation target."""

    def __init__(
        self,
        item: AnalysisDockItem,
        language_manager: LanguageManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._item = item
        self._language_manager = language_manager
        self._last_active_state: bool | None = None
        self.setObjectName("analysisDockButton")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(ANALYSIS_NAV_ITEM_WIDTH, ANALYSIS_NAV_ITEM_HEIGHT)
        self.setToolTip(item.tooltip)
        self.setAccessibleName(item.source_title)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 7, 0, 7)
        layout.setSpacing(6)
        self.icon_label = AnalysisLineIcon(
            item.icon_kind,
            size=ANALYSIS_NAV_ICON_SIZE,
            color=ANALYSIS_NAV_ICON_COLOR,
            active_color="#FFFFFF",
            parent=self,
        )
        self.icon_label.setObjectName("analysisDockIcon")
        self.icon_label.setAccessibleName(item.source_title)
        self.icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.title_label = QLabel(
            translate(item.display_title, language_manager.language)
        )
        self.title_label.setObjectName("analysisDockTitle")
        self.title_label.setProperty("i18nSourceText", item.display_title)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.toggled.connect(lambda _checked: self._refresh_state())
        self._refresh_state()

    @property
    def item(self) -> AnalysisDockItem:
        return self._item

    def refresh_language(self, language: AppLanguage) -> None:
        self.title_label.setText(translate(self._item.display_title, language))
        self.setToolTip(translate(self._item.tooltip, language))

    def setChecked(self, checked: bool) -> None:
        super().setChecked(checked)
        self._refresh_state()

    def nextCheckState(self) -> None:
        super().nextCheckState()
        self._refresh_state()

    def _refresh_state(self) -> None:
        active = self.isChecked()
        if self._last_active_state is active:
            return
        self._last_active_state = active
        self.setProperty("activeTab", active)
        self.icon_label.setProperty("activeTab", active)
        self.title_label.setProperty("activeTab", active)
        self.title_label.setStyleSheet(
            "color: #FFFFFF;" if active else f"color: {ANALYSIS_NAV_TEXT_COLOR};"
        )
        self.icon_label.set_active(active)
        self.update()


class AnalysisLeftNavigation(QWidget):
    """Non-collapsible Page4 analysis dock placed on the left."""

    tab_selected = Signal(int)
    statistics_requested = Signal()

    PILL_ANIMATION_DURATION_MS = 240
    PILL_ANIMATION_OVERSHOOT = 1.12

    ITEMS = (
        AnalysisDockItem(
            "Project summary", "Overview", 0, "folder", "Project summary",
        ),
        AnalysisDockItem(
            "Event detection", "Events", 1, "wave", "Event detection",
        ),
        AnalysisDockItem(
            "Sync", "Sync", 2, "sync", "Camera synchronization and spatial mapping",
        ),
        AnalysisDockItem(
            "AOI & visual recognition", "AOI", 3, "target", "AOI & visual recognition",
        ),
        AnalysisDockItem(
            "Epoch labeling", "Epoch", 6, "play", "Epoch labeling",
        ),
        AnalysisDockItem(
            "Statistics", "Statistics", None, "stats", "Statistics",
        ),
    )

    def __init__(
        self,
        language_manager: LanguageManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("analysisLeftNavigation")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedWidth(ANALYSIS_NAV_RAIL_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self._language_manager = language_manager or LanguageManager()
        self._buttons: list[AnalysisDockButton] = []
        self._button_group = QButtonGroup(self)
        self._button_group.setExclusive(True)
        self._active_button: AnalysisDockButton | None = None
        self._pending_clicked_index: int | None = None
        self._suppress_pill_animation = False
        self._surface_height_override: int | None = None
        # Keep the shell widget's geometry available to the horizontal
        # workspace layout, while rendering the opaque navigation rail as a
        # child surface.  The rail spans the dock's full height; pages no
        # longer shorten it because the strip is a continuous visual layer.
        self._surface = QFrame(self)
        self._surface.setObjectName("analysisLeftNavigationSurface")
        self._surface.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._surface.setFixedWidth(ANALYSIS_NAV_RAIL_WIDTH)
        self._surface.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Expanding,
        )
        shell_layout = QVBoxLayout(self)
        self._shell_layout = shell_layout
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)
        # No vertical alignment: the opaque rail must stretch to the dock's
        # full height instead of stopping at the last item's size hint.
        shell_layout.addWidget(self._surface, 1)
        self._build_ui()
        self._language_manager.language_changed.connect(self._refresh_language)

    def _build_ui(self) -> None:
        self._active_pill = QFrame(self._surface)
        self._active_pill.setObjectName("analysisDockActivePill")
        self._active_pill.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._active_pill.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )

        self._pill_animation = QPropertyAnimation(
            self._active_pill,
            b"geometry",
            self,
        )
        self._pill_animation.setDuration(self.PILL_ANIMATION_DURATION_MS)
        easing = QEasingCurve(QEasingCurve.Type.OutBack)
        easing.setOvershoot(self.PILL_ANIMATION_OVERSHOOT)
        self._pill_animation.setEasingCurve(easing)
        self._pill_animation.finished.connect(self._on_pill_animation_finished)

        self._layout = QVBoxLayout(self._surface)
        # Equal 8 px side margins centre the 52 px items inside the 68 px rail;
        # 12 px keeps breathing room above the first item.
        self._layout.setContentsMargins(8, 12, 8, 10)
        self._layout.setSpacing(ANALYSIS_NAV_ITEM_SPACING)

        for index, item in enumerate(self.ITEMS):
            button = AnalysisDockButton(item, self._language_manager, self._surface)
            button.clicked.connect(
                lambda _checked=False, item_index=index: self._on_item_clicked(item_index)
            )
            self._button_group.addButton(button, index)
            self._layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
            button.installEventFilter(self)
            button.raise_()
            self._buttons.append(button)
        self._layout.addStretch(1)
        self._active_pill.lower()
        self._surface.installEventFilter(self)
        self._button_group.buttonToggled.connect(self._on_button_toggled)
        self.set_active_index(0, animated=False)

    @property
    def surface(self) -> QFrame:
        """Return the top-aligned white surface used by the shared dock."""
        return self._surface

    @property
    def active_pill(self) -> QFrame:
        """Return the sliding active-background pill frame."""
        return self._active_pill

    @property
    def pill_animation(self) -> QPropertyAnimation:
        """Return the QPropertyAnimation driving the active pill position."""
        return self._pill_animation

    def set_surface_height(self, height: int | None) -> None:
        """Set the visual surface height without changing the dock's bounds.

        ``None`` restores the surface's expanding behavior.  A fixed height
        is used when the active Analysis page exposes a shorter content card;
        the outer dock remains in the shared shell layout so its top edge and
        horizontal position stay stable during page switches/resizes.
        """
        normalized = None if height is None else max(0, int(height))
        if self._surface_height_override == normalized:
            return
        self._surface_height_override = normalized
        if normalized is None:
            self._surface.setMinimumHeight(0)
            self._surface.setMaximumHeight(16777215)
            self._surface.setSizePolicy(
                QSizePolicy.Policy.Fixed,
                QSizePolicy.Policy.Expanding,
            )
            return
        self._surface.setFixedHeight(normalized)

    def set_page5_grid_backdrop(self, enabled: bool) -> None:
        """Let an opted-in Analysis grid show through the shared dock surface."""
        enabled = bool(enabled)
        if self._surface.property("page5GridBackdrop") == enabled:
            return
        self._surface.setProperty("page5GridBackdrop", enabled)
        style = self._surface.style()
        style.unpolish(self._surface)
        style.polish(self._surface)
        self._surface.update()

    def set_surface_top_offset(self, offset: int) -> None:
        """Inset the visual surface while leaving the outer dock geometry fixed."""
        normalized = max(0, int(offset))
        if self._shell_layout.contentsMargins().top() == normalized:
            return
        self._shell_layout.setContentsMargins(0, normalized, 0, 0)

    @property
    def buttons(self) -> list[AnalysisDockButton]:
        return list(self._buttons)

    def _emit_item_selected(self, index: int) -> None:
        item = self.ITEMS[index]
        if item.stack_index is None:
            self.statistics_requested.emit()
            return
        self.tab_selected.emit(item.stack_index)

    def _on_item_clicked(self, index: int) -> None:
        if self._pill_animation.state() == QAbstractAnimation.State.Running:
            # Let the fast 240 ms slide finish on an unblocked main thread
            # before triggering the heavy workspace page switch.
            self._pending_clicked_index = index
            return
        self._pending_clicked_index = None
        self._emit_item_selected(index)

    def _on_pill_animation_finished(self) -> None:
        if self._pending_clicked_index is None:
            return
        index = self._pending_clicked_index
        self._pending_clicked_index = None
        self._emit_item_selected(index)

    def _target_geometry_for_button(self, button: AnalysisDockButton) -> QRect:
        pos = button.pos()
        if pos.x() <= 0 and pos.y() <= 0:
            if self.layout() is not None:
                self.layout().activate()
            if self._layout is not None:
                self._layout.activate()
            pos = button.pos()
        if pos.x() <= 0 and pos.y() <= 0 and button in self._buttons:
            index = self._buttons.index(button)
            margins = self._layout.contentsMargins()
            step = button.height() + self._layout.spacing()
            pos = QPoint(margins.left(), margins.top() + index * step)
        return QRect(pos, button.size())

    def _on_button_toggled(self, button: QPushButton, checked: bool) -> None:
        if not checked or not isinstance(button, AnalysisDockButton):
            return
        self._sync_active_pill(
            animated=not self._suppress_pill_animation and self.isVisible()
        )

    def _sync_active_pill(self, *, animated: bool) -> None:
        checked_button = self._button_group.checkedButton()
        if not isinstance(checked_button, AnalysisDockButton):
            self._pill_animation.stop()
            self._active_button = None
            self._active_pill.hide()
            return

        self._active_pill.show()
        self._active_pill.lower()
        target_geometry = self._target_geometry_for_button(checked_button)

        if not animated:
            self._pill_animation.stop()
            self._active_button = checked_button
            self._active_pill.setGeometry(target_geometry)
            return

        if (
            self._active_button is checked_button
            and self._pill_animation.state() == QAbstractAnimation.State.Running
            and self._pill_animation.endValue() == target_geometry
        ):
            return

        start_geometry = self._active_pill.geometry()
        if self._active_button is None or start_geometry == target_geometry:
            self._pill_animation.stop()
            self._active_button = checked_button
            self._active_pill.setGeometry(target_geometry)
            return

        # Stopping QPropertyAnimation leaves the target at its interpolated
        # current geometry. Using that as the new start keeps rapid retargets
        # continuous instead of jumping back to the previous item's origin.
        self._pill_animation.stop()
        self._active_button = checked_button
        self._pill_animation.setStartValue(start_geometry)
        self._pill_animation.setEndValue(target_geometry)
        self._pill_animation.start()

    def set_active_index(
        self,
        stack_index: int | None,
        *,
        animated: bool = True,
    ) -> None:
        self._pending_clicked_index = None
        self._suppress_pill_animation = not animated
        try:
            for button in self._buttons:
                statistics_active = stack_index is None and button.item.stack_index is None
                button.setChecked(
                    button.item.stack_index == stack_index
                    or statistics_active
                )
        finally:
            self._suppress_pill_animation = False
        self._sync_active_pill(animated=animated and self.isVisible())

    def _realign_active_pill(self) -> None:
        if self._active_button is None:
            return
        target_geometry = self._target_geometry_for_button(self._active_button)
        if self._pill_animation.state() == QAbstractAnimation.State.Running:
            if self._pill_animation.endValue() != target_geometry:
                # Keep the current interpolated rectangle and retarget the
                # active animation when the button layout changes.
                current_geometry = self._active_pill.geometry()
                self._pill_animation.stop()
                self._pill_animation.setStartValue(current_geometry)
                self._pill_animation.setEndValue(target_geometry)
                self._pill_animation.start()
        else:
            if self._active_pill.geometry() != target_geometry:
                self._active_pill.setGeometry(target_geometry)

    def eventFilter(self, watched: object, event: QEvent) -> bool:
        if isinstance(event, QEvent) and watched is self._surface:
            if event.type() == QEvent.Type.Resize:
                # Let QVBoxLayout finish assigning child geometries before
                # reading the active button's target rectangle.
                QTimer.singleShot(0, self._realign_active_pill)
            elif event.type() == QEvent.Type.LayoutRequest:
                QTimer.singleShot(0, self._realign_active_pill)
        elif watched in self._buttons and isinstance(event, QEvent):
            if event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
                QTimer.singleShot(0, self._realign_active_pill)
        return super().eventFilter(watched, event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._realign_active_pill()

    def hideEvent(self, event) -> None:
        # A hidden dock has no useful animation to finish. Snap the background
        # to the selected item so it is already aligned when the shell returns.
        # Complete any deferred click so hiding the shell cannot swallow a
        # navigation request that was already accepted by the button.
        self._pill_animation.stop()
        self._realign_active_pill()
        super().hideEvent(event)
        self._on_pill_animation_finished()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)

    def _refresh_language(self, language: AppLanguage) -> None:
        for button in self._buttons:
            button.refresh_language(language)


class _GemmaSpark(QWidget):
    """Small deterministic sparkle mark used by the Gemma strip."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#7C3AED"), 1.8)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        center = self.rect().center()
        path = QPainterPath()
        path.moveTo(center.x(), 2)
        path.lineTo(center.x() + 3, center.y() - 3)
        path.lineTo(self.width() - 2, center.y())
        path.lineTo(center.x() + 3, center.y() + 3)
        path.lineTo(center.x(), self.height() - 2)
        path.lineTo(center.x() - 3, center.y() + 3)
        path.lineTo(2, center.y())
        path.lineTo(center.x() - 3, center.y() - 3)
        path.closeSubpath()
        painter.drawPath(path)


class _GemmaChatMark(QWidget):
    """Simple outlined chat glyph without relying on a platform font glyph."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#64748B"), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(3, 4, 18, 13, 2, 2)
        painter.drawLine(7, 17, 7, 21)
        painter.drawLine(7, 21, 11, 17)


class _GemmaChevron(QWidget):
    """Design-led chevron used by the Gemma4 collapse affordance."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._expanded = False

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#7C3AED"), 1.7))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # The panel is anchored to the right edge.  A collapsed panel points
        # inward (expand), while an expanded panel points outward (collapse).
        if self._expanded:
            painter.drawLine(9, 8, 15, 12)
            painter.drawLine(15, 12, 9, 16)
        else:
            painter.drawLine(15, 8, 9, 12)
            painter.drawLine(9, 12, 15, 16)


class Gemma4Panel(QWidget):
    """Collapsible assistant strip anchored to the right edge."""

    width_changed = Signal(int)

    COLLAPSED_WIDTH = 48
    EXPANDED_WIDTH = 180

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gemma4Panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedWidth(self.COLLAPSED_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self._expanded = False
        self._pinned = False
        self._surface_height_override: int | None = None
        self._width_animation = QVariantAnimation(self)
        self._width_animation.setDuration(320)
        self._width_animation.valueChanged.connect(
            lambda value: self._set_width(int(value))
        )
        # Keep the floating shell bounds independent from the visible white
        # rail surface.  MainWindow synchronizes this child surface with the
        # active page's image/recording baseline, so the AI rail can shorten
        # from the bottom without changing its top anchor or width animation.
        self._surface = QFrame(self)
        self._surface.setObjectName("gemma4Surface")
        self._surface.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._surface.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        shell_layout = QVBoxLayout(self)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)
        shell_layout.addWidget(
            self._surface,
            1,
            Qt.AlignmentFlag.AlignTop,
        )
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self._surface)
        root.setContentsMargins(0, 9, 0, 14)
        root.setSpacing(0)

        self.collapsed_panel = QWidget(self)
        self.collapsed_panel.setObjectName("gemma4CollapsedContent")
        collapsed_layout = QVBoxLayout(self.collapsed_panel)
        collapsed_layout.setContentsMargins(0, 0, 0, 0)
        collapsed_layout.setSpacing(0)
        collapsed_layout.addWidget(_GemmaSpark(), 0, Qt.AlignmentFlag.AlignHCenter)
        status_dot = QLabel()
        status_dot.setObjectName("gemma4StatusDot")
        status_dot.setFixedSize(6, 6)
        collapsed_layout.addSpacing(10)
        collapsed_layout.addWidget(status_dot, 0, Qt.AlignmentFlag.AlignHCenter)
        # Keep the collapsed rail legible at its fixed 36 px width.  The
        # previous letter-by-letter stack read like a prototype marker; the
        # assistant spark plus one compact AI label is the product affordance.
        collapsed_layout.addSpacing(18)
        tag = QLabel("AI")
        tag.setObjectName("assistantCollapsedTag")
        tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tag.setFixedSize(26, 20)
        tag.setAccessibleName("AI assistant")
        tag.setToolTip("AI assistant")
        collapsed_layout.addSpacing(14)
        collapsed_layout.addWidget(tag, 0, Qt.AlignmentFlag.AlignHCenter)
        collapsed_layout.addSpacing(12)
        divider = QFrame()
        divider.setObjectName("gemma4Divider")
        divider.setFrameShape(QFrame.Shape.HLine)
        collapsed_layout.addWidget(divider)
        collapsed_layout.addStretch(1)
        collapsed_layout.addWidget(_GemmaChatMark(), 0, Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self.collapsed_panel, 1)

        self.expanded_panel = QWidget(self)
        self.expanded_panel.setObjectName("gemma4ExpandedContent")
        expanded_layout = QVBoxLayout(self.expanded_panel)
        expanded_layout.setContentsMargins(16, 14, 16, 12)
        expanded_layout.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(_GemmaSpark())
        header_copy = QVBoxLayout()
        header_copy.setContentsMargins(0, 0, 0, 0)
        header_copy.setSpacing(1)
        title = QLabel("assistant")
        title.setObjectName("assistantTitle")
        subtitle = QLabel("Local assistant")
        subtitle.setObjectName("assistantSubtitle")
        header_copy.addWidget(title)
        header_copy.addWidget(subtitle)
        header.addLayout(header_copy, 1)
        expanded_layout.addLayout(header)
        status = QLabel("Ready · UI assistant")
        status.setObjectName("assistantExpandedStatus")
        expanded_layout.addWidget(status)
        prompt = QLabel("Ask assistant about the current analysis workspace.")
        prompt.setObjectName("assistantPromptHint")
        prompt.setWordWrap(True)
        expanded_layout.addWidget(prompt)
        expanded_layout.addStretch(1)
        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self.prompt_input = QLineEdit()
        self.prompt_input.setObjectName("assistantPromptInput")
        self.prompt_input.setPlaceholderText("Ask assistant…")
        self.prompt_input.setEnabled(False)
        input_row.addWidget(self.prompt_input, 1)
        self.send_button = QToolButton()
        self.send_button.setObjectName("assistantSendButton")
        self.send_button.setText("→")
        self.send_button.setToolTip("assistant is not connected")
        self.send_button.setEnabled(False)
        input_row.addWidget(self.send_button)
        expanded_layout.addLayout(input_row)
        root.addWidget(self.expanded_panel, 1)

        toggle_row = QHBoxLayout()
        toggle_row.setContentsMargins(0, 4, 0, 0)
        toggle_row.setSpacing(0)
        toggle_row.addStretch(1)
        self.toggle_button = QToolButton()
        self.toggle_button.setObjectName("assistantToggleButton")
        self.toggle_button.setFixedSize(24, 24)
        self.toggle_button.setToolTip("Expand assistant")
        self.toggle_button.clicked.connect(self._toggle_pinned)
        self.toggle_icon = _GemmaChevron(self.toggle_button)
        self.toggle_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        toggle_button_layout = QHBoxLayout(self.toggle_button)
        toggle_button_layout.setContentsMargins(0, 0, 0, 0)
        toggle_button_layout.addWidget(self.toggle_icon, 0, Qt.AlignmentFlag.AlignCenter)
        toggle_row.addWidget(self.toggle_button, 0, Qt.AlignmentFlag.AlignHCenter)
        toggle_row.addStretch(1)
        root.addLayout(toggle_row)
        self._sync_display()

    @property
    def surface(self) -> QFrame:
        """Return the top-aligned white surface used by the assistant rail."""
        return self._surface

    def set_surface_height(self, height: int | None) -> None:
        """Set the assistant's visible surface height without moving its shell."""
        normalized = None if height is None else max(0, int(height))
        if self._surface_height_override == normalized:
            return
        self._surface_height_override = normalized
        if normalized is None:
            self._surface.setMinimumHeight(0)
            self._surface.setMaximumHeight(16777215)
            self._surface.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Expanding,
            )
            return
        self._surface.setFixedHeight(normalized)

    def _toggle_pinned(self) -> None:
        self._pinned = not self._pinned
        if self._pinned:
            self.expand(animated=True)
        else:
            self.collapse(animated=True)

    def _sync_display(self) -> None:
        self.collapsed_panel.setVisible(not self._expanded)
        self.expanded_panel.setVisible(self._expanded)
        self.toggle_icon.set_expanded(self._expanded)
        self.toggle_button.setToolTip(
            "Collapse assistant" if self._expanded else "Expand assistant"
        )
        self.setProperty("expanded", self._expanded)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def _set_width(self, width: int) -> None:
        width = max(self.COLLAPSED_WIDTH, min(self.EXPANDED_WIDTH, int(width)))
        if self.width() != width:
            self.setFixedWidth(width)
            self.width_changed.emit(width)

    def expand(self, *, animated: bool = True) -> None:
        self._width_animation.stop()
        self._expanded = True
        self._sync_display()
        if animated:
            self._width_animation.setStartValue(self.width())
            self._width_animation.setEndValue(self.EXPANDED_WIDTH)
            self._width_animation.start()
        else:
            self._set_width(self.EXPANDED_WIDTH)

    def collapse(self, *, animated: bool = True) -> None:
        self._width_animation.stop()
        self._expanded = False
        self._sync_display()
        if animated:
            self._width_animation.setStartValue(self.width())
            self._width_animation.setEndValue(self.COLLAPSED_WIDTH)
            self._width_animation.start()
        else:
            self._set_width(self.COLLAPSED_WIDTH)

    def enterEvent(self, event: QEvent) -> None:
        # Expansion is intentionally click-only.  Hovering the right edge
        # must not cover the analysis workspace or change its geometry.
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        super().leaveEvent(event)
