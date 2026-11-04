"""Shared visual tokens and small presentation helpers for light Analysis pages."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QListView, QWidget


ANALYSIS_LIGHT_BACKGROUND = QColor("#F5F0E5")
ANALYSIS_LIGHT_GRID_COLOR = QColor(126, 117, 98, 22)
ANALYSIS_LIGHT_GRID_SPACING = 44
ANALYSIS_LIGHT_CARD = "#FFFEFA"
ANALYSIS_LIGHT_SECONDARY = "#F7F5EF"
ANALYSIS_LIGHT_BORDER = "#DED8CB"
ANALYSIS_LIGHT_ACCENT = "#3B82F6"
ANALYSIS_LIGHT_TEXT = "#3D3B35"
ANALYSIS_LIGHT_MUTED = "#77756D"
ANALYSIS_LIGHT_SHADOW_COLOR = QColor(66, 58, 43, 32)
ANALYSIS_LIGHT_SHADOW_BLUR = 18
ANALYSIS_LIGHT_SHADOW_GUTTER = 24


def register_analysis_light_page(page: QWidget) -> None:
    """Opt a page into the scoped light stylesheet and shared grid backdrop."""
    page.setProperty("analysisLightTheme", True)


def register_analysis_light_grid_host(
    page: QWidget,
    content: QWidget,
    scroll_area: QWidget | None = None,
) -> None:
    """Expose a visible page content widget for shared grid phase alignment."""
    page._analysis_light_grid_content = content
    if scroll_area is not None:
        page._analysis_light_grid_scroll = scroll_area


def is_analysis_light_widget(widget: QWidget) -> bool:
    """Return whether a widget belongs to a page opted into the light theme."""
    current: QWidget | None = widget
    while current is not None:
        if current.property("analysisLightTheme") is not None:
            return bool(current.property("analysisLightTheme"))
        current = current.parentWidget()
    return False


REVIEW_POPUP_CARD = "#FFFFFF"
REVIEW_POPUP_BORDER = "#D7E0EA"


def prepare_translucent_popup_window(popup: QWidget) -> None:
    """Make a detached combo popup a real frameless, shadow-free window.

    ``WA_TranslucentBackground`` only yields transparent pixels on Windows
    when the top-level window is also ``FramelessWindowHint``; a bare
    ``Qt.Popup`` container keeps its native frame, so every unpainted pixel
    (rounded corners, the layout margin around the list) is composited as
    black, and the native drop shadow adds a dark rim.  The flags must be set
    while the popup is hidden, before its native window is (re)created.
    """
    if popup is None or popup.isVisible():
        return
    flags = (
        popup.windowFlags()
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.NoDropShadowWindowHint
    )
    if popup.windowFlags() != flags:
        popup.setWindowFlags(flags)
    popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)


def install_review_selector_popup_surface(popup: QWidget, view: QListView) -> None:
    """Paint the Review selector popup as one opaque rounded white card.

    The application QSS makes ``aoiRunComboPopup[reviewSelector]`` transparent
    and relies on the list to draw the card, which leaves the container's
    margin unpainted.  A widget-level stylesheet (always preferred over the
    application sheet) gives the container itself the card surface, and the
    list/viewport stay opaque white inside it.
    """
    if popup is None or view is None:
        return
    frame_name = popup.objectName() or "aoiRunComboPopup"
    view_name = view.objectName() or "aoiRunComboPopupView"
    popup.setStyleSheet(
        f"""
        QFrame#{frame_name} {{
            background-color: {REVIEW_POPUP_CARD};
            border: 1px solid {REVIEW_POPUP_BORDER};
            border-radius: 8px;
        }}
        QListView#{view_name} {{
            background-color: {REVIEW_POPUP_CARD};
            color: {ANALYSIS_LIGHT_TEXT};
            border: none;
            border-radius: 6px;
            outline: none;
            padding: 4px;
        }}
        QWidget#qt_scrollarea_viewport {{
            background-color: {REVIEW_POPUP_CARD};
            border: none;
        }}
        """
    )
    popup.style().unpolish(popup)
    popup.style().polish(popup)
    layout = popup.layout()
    if layout is not None:
        layout.setContentsMargins(2, 2, 2, 2)
        layout.activate()
    popup.update()


def install_analysis_light_combo_popup_style(
    popup: QWidget,
    view: QListView,
    *,
    preserve_golden_geometry: bool = False,
) -> None:
    """Give a detached combo popup its own rounded light surface styling.

    Qt reparents combo popup containers into a top-level window, where a
    stylesheet attached only to the owning page may no longer reach the
    frame. The popup and its list therefore receive the same narrowly scoped
    rules directly when their page opts into the Analysis light theme.
    """
    if not is_analysis_light_widget(popup):
        return
    frame_name = popup.objectName()
    view_name = view.objectName()
    if not frame_name or not view_name:
        return

    prepare_translucent_popup_window(popup)
    popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    view.setProperty("analysisLightTheme", True)
    if view.viewport() is not None:
        view.viewport().setProperty("analysisLightTheme", True)
    popup.setStyleSheet(
        f"""
        QFrame#{frame_name}[analysisLightTheme="true"] {{
            background-color: {ANALYSIS_LIGHT_CARD};
            color: {ANALYSIS_LIGHT_TEXT};
            border: 1px solid {ANALYSIS_LIGHT_BORDER};
            border-radius: 8px;
        }}
        QListView#{view_name}[analysisLightTheme="true"] {{
            background-color: {ANALYSIS_LIGHT_CARD};
            color: {ANALYSIS_LIGHT_TEXT};
            border: none;
            border-radius: 8px;
            outline: none;
            padding: 4px;
        }}
        QListView#{view_name}[analysisLightTheme="true"]::item {{
            color: {ANALYSIS_LIGHT_TEXT};
        }}
        QListView#{view_name}[analysisLightTheme="true"]::item:selected,
        QListView#{view_name}[analysisLightTheme="true"]::item:hover {{
            background-color: #EAF1FD;
            color: {ANALYSIS_LIGHT_TEXT};
        }}
        QWidget#qt_scrollarea_viewport {{
            background-color: {ANALYSIS_LIGHT_CARD};
            border: none;
        }}
        """
    )
    popup.style().unpolish(popup)
    popup.style().polish(popup)
    layout = popup.layout()
    if layout is not None:
        # Styling a detached QComboBox frame switches it from Qt's native
        # panel spacing to stylesheet spacing. Keep the Golden popup's 4 px
        # top inset.
        layout.setContentsMargins(0, 3, 0, 3)
        layout.activate()
    if preserve_golden_geometry:
        model = view.model()
        viewport = view.viewport()
        visible_rects = []
        if model is not None and viewport is not None:
            viewport_rect = viewport.rect()
            for row in range(model.rowCount()):
                item_rect = view.visualRect(model.index(row, 0))
                if item_rect.isValid() and viewport_rect.intersects(item_rect):
                    visible_rects.append(item_rect)
        if visible_rects:
            # The Page5 popup leaves two pixels after its last 28 px row.
            # Repeated Qt popup layouts can add a second pair of pixels to
            # the detached AOI container, so size it to the visible rows.
            desired_view_height = visible_rects[-1].bottom() + 3
            view.setFixedHeight(desired_view_height)
            popup.setFixedHeight(desired_view_height + 8)
            popup.setProperty("analysisLightPopupGeometryManaged", True)
    popup.update()


def paint_analysis_grid(
    painter: QPainter,
    rect: QRect,
    origin: QPoint = QPoint(),
) -> None:
    """Paint the shared 44 px warm grid at the supplied content origin."""
    if rect.isEmpty():
        return
    painter.save()
    painter.fillRect(rect, ANALYSIS_LIGHT_BACKGROUND)
    painter.setPen(QPen(ANALYSIS_LIGHT_GRID_COLOR, 1))
    spacing = ANALYSIS_LIGHT_GRID_SPACING
    x_offset = origin.x() % spacing
    y_offset = origin.y() % spacing
    for x in range(x_offset - spacing, rect.width() + spacing, spacing):
        painter.drawLine(rect.left() + x, rect.top(), rect.left() + x, rect.bottom())
    for y in range(y_offset - spacing, rect.height() + spacing, spacing):
        painter.drawLine(rect.left(), rect.top() + y, rect.right(), rect.top() + y)
    painter.restore()


class AnalysisLightGridContent(QWidget):
    """Content host that paints the Golden grid beneath transparent page UI."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoFillBackground(False)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        paint_analysis_grid(painter, self.rect())


def paint_analysis_empty_hatch(
    painter: QPainter,
    rect: QRect | QRectF,
    color: QColor = QColor(126, 117, 98, 24),
    spacing: int = 12,
) -> None:
    """Paint a restrained diagonal hatch within an actually empty preview."""
    if rect.isEmpty():
        return
    painter.save()
    painter.setClipRect(rect)
    painter.setPen(QPen(color, 1))
    start = int(rect.left() - rect.height())
    end = int(rect.right() + rect.height())
    for x in range(start, end, max(4, int(spacing))):
        painter.drawLine(
            QPoint(x, int(rect.bottom())),
            QPoint(x + int(rect.height()), int(rect.top())),
        )
    painter.restore()


def install_analysis_light_card_shadow(widget: QWidget) -> QGraphicsDropShadowEffect:
    """Apply the Golden Page's symmetric soft shadow to a real workspace card."""
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(ANALYSIS_LIGHT_SHADOW_BLUR)
    effect.setOffset(0, 0)
    effect.setColor(ANALYSIS_LIGHT_SHADOW_COLOR)
    widget.setGraphicsEffect(effect)
    return effect
