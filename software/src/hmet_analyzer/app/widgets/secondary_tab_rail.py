"""Secondary Tab Rail Widget (Right-side bookmark navigation)."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QTimer, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.navigation.responsive_policy import LayoutMode
from hmet_analyzer.app.themes.tokens import (
    ANALYSIS_RAIL_WIDTH,
    TAB_RAIL_COLLAPSED_WIDTH,
    TAB_RAIL_EXPANDED_WIDTH,
)
from hmet_analyzer.app.widgets.asset_icons import analysis_asset_icon, analysis_asset_label


_ANALYSIS_DESCRIPTIONS = {
    "项目概览": "查看项目数据与状态",
    "Project summary": "View project data and status",
    "事件检测": "检测注视点与扫视",
    "Event detection": "Detect fixations and saccades",
    "同步与预览": "对齐数据并进行预览",
    "Sync & preview": "Align data and preview",
    "AOI 与视觉识别": "创建感兴趣区域",
    "AOI & visual recognition": "Create areas of interest",
    "外部相机": "配置外部相机",
    "External camera": "Configure external camera",
    "运行监控": "监控变更与系统",
    "Run monitor": "Monitor changes and system",
    "AOI Mapping": "追踪 AOI 与注视行为",
    "Epoch 标注": "标注实验阶段",
    "Epoch labeling": "Label experimental epochs",
}


class SecondaryTabRailItem(QPushButton):
    """Rich interactive navigation item for the expanded analysis secondary navigation."""

    def __init__(
        self,
        index: int,
        title: str,
        status: str,
        icon_asset: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("secondaryTabRailItem")
        self.setCheckable(True)
        self.setProperty("class", "tabRailItemBtn")
        self.setMinimumHeight(48)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._index = index
        self._title = title
        self._status = status
        self._icon_asset = icon_asset
        self._expanded = False
        self._compact_mode = False
        self._analysis_mode = False

        if self._icon_asset:
            self.setIcon(analysis_asset_icon(self._icon_asset))
            self.setIconSize(QSize(0, 0))  # zero paint size for button icon so layout's icon_lbl renders cleanly

        self._build_ui()




    def text(self) -> str:
        """Return label text compatible with callers/tests expecting QPushButton.text()."""
        if self._compact_mode:
            return self._title[:1] if len(self._title) > 0 else ""
        if self._expanded:
            return f"{self._title}\n[{self._status}]"
        return self._abbreviation(self._title)

    @staticmethod
    def _abbreviation(title: str) -> str:
        aliases = {
            "项目概览": "概览", "数据预处理": "预处理", "事件检测": "检测",
            "同步与预览": "预览", "视觉识别": "视觉", "AOI 计算": "AOI",
            "外部相机": "相机", "运行监控": "监控", "AOI 与视觉识别": "AOI",
            "Project summary": "SUM", "Data preprocessing": "PRE",
            "Event detection": "EVT", "Sync & preview": "SYN",
            "AOI & visual recognition": "AOI", "Visual recognition": "VIS",
            "AOI calculation": "AOI", "External camera": "CAM",
            "Run monitor": "RUN", "AOI Mapping": "AOI",
            "Epoch 标注": "标注", "Epoch labeling": "EPC",
        }
        return aliases.get(title, title[:1] if len(title) > 0 else "")

    def set_compact_mode(self, compact: bool) -> None:
        self._compact_mode = compact

    def set_analysis_mode(self, enabled: bool) -> None:
        """Use the numbered, descriptive layout from the Analysis reference."""
        self._analysis_mode = enabled
        self.description_lbl.setText(_ANALYSIS_DESCRIPTIONS.get(self._title, ""))
        self._apply_visibility()
        self._update_checked_state()

    def _apply_visibility(self) -> None:
        expanded = self._expanded and not self._compact_mode
        # Analysis uses the numbered bookmark markers as its compact affordance.
        # The general rail keeps its icon-only compact presentation.
        self.num_lbl.setVisible(expanded or self._analysis_mode)
        self.title_container.setVisible(expanded)
        self.status_chip.setVisible(expanded and not self._analysis_mode)
        self.description_lbl.setVisible(expanded and self._analysis_mode)
        self.arrow_lbl.setVisible(expanded and self._analysis_mode)
        self.icon_lbl.setVisible(not self._analysis_mode)



    def _build_ui(self) -> None:
        self.main_layout = QHBoxLayout(self)
        self.main_layout.setContentsMargins(10, 6, 12, 6)
        self.main_layout.setSpacing(10)

        # 1. Number index label (01, 02...)
        self.num_lbl = QLabel(f"{self._index:02d}")
        self.num_lbl.setObjectName("tabRailItemNumber")
        self.num_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.num_lbl.setFixedWidth(24)

        # 2. Icon
        if self._icon_asset:
            self.icon_lbl = analysis_asset_label(
                self._icon_asset,
                size=24,
                object_name="tabRailItemIcon",
                accessible_name=self._title,
            )
        else:
            self.icon_lbl = QLabel()
            self.icon_lbl.setFixedSize(24, 24)

        # 3. Title and description labels
        self.title_lbl = QLabel(self._title)
        self.title_lbl.setObjectName("tabRailItemTitle")
        self.description_lbl = QLabel()
        self.description_lbl.setObjectName("tabRailItemDescription")
        self.description_lbl.setWordWrap(True)
        title_layout = QVBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(2)
        title_layout.addWidget(self.title_lbl)
        title_layout.addWidget(self.description_lbl)
        self.title_container = QWidget()
        self.title_container.setObjectName("tabRailItemTitleContainer")
        self.title_container.setLayout(title_layout)

        # 4. Status chip label (Current, Next, Pending)
        self.status_chip = QLabel(self._status_chip_text(self._status))
        self.status_chip.setObjectName("tabRailItemStatusChip")
        self.status_chip.setProperty("statusKind", self._status_kind(self._status))
        self.status_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.arrow_lbl = QLabel("›")
        self.arrow_lbl.setObjectName("tabRailItemArrow")
        self.arrow_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.main_layout.addWidget(self.num_lbl)
        self.main_layout.addWidget(self.icon_lbl)
        self.main_layout.addWidget(self.title_container, stretch=1)
        self.main_layout.addWidget(self.status_chip)
        self.main_layout.addWidget(self.arrow_lbl)

        self.set_expanded(False)

    def _status_chip_text(self, status: str) -> str:
        s_lower = status.lower()
        if "ready" in s_lower or "current" in s_lower or "概览" in s_lower:
            return "Current" if self._index == 1 else "Ready"
        elif "next" in s_lower or "推荐" in s_lower:
            return "Next"
        elif "pending" in s_lower or "待处理" in s_lower or "not_configured" in s_lower:
            return "Pending"
        elif "completed" in s_lower:
            return "Done"
        return status

    def _status_kind(self, status: str) -> str:
        s_lower = status.lower()
        if "current" in s_lower or self._index == 1:
            return "current"
        elif "next" in s_lower:
            return "next"
        elif "pending" in s_lower or "not_configured" in s_lower:
            return "pending"
        return "default"

    def nextCheckState(self) -> None:
        super().nextCheckState()
        self._update_checked_state()

    def setChecked(self, checked: bool) -> None:
        super().setChecked(checked)
        self._update_checked_state()

    def _update_checked_state(self) -> None:
        is_chk = self.isChecked()
        self.setProperty("activeTab", is_chk)
        self.num_lbl.setProperty("activeTab", is_chk)
        self.title_lbl.setProperty("activeTab", is_chk)
        self.description_lbl.setProperty("activeTab", is_chk)
        self.status_chip.setProperty("activeTab", is_chk)
        if self._analysis_mode:
            self.setProperty(
                "analysisStep",
                "current" if is_chk else ("next" if self._index == 2 else "pending"),
            )
        for w in (self, self.num_lbl, self.title_lbl, self.description_lbl, self.status_chip):
            w.style().unpolish(w)
            w.style().polish(w)
            w.update()

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._apply_visibility()
        if expanded:
            self.main_layout.setContentsMargins(14, 6, 14, 6)
            self.main_layout.setSpacing(10)
        else:
            self.main_layout.setContentsMargins(4, 4, 4, 4)
            self.main_layout.setSpacing(0)

    def set_status(self, status: str) -> None:
        self._status = status
        self.status_chip.setText(self._status_chip_text(status))
        self.status_chip.setProperty("statusKind", self._status_kind(status))
        self.status_chip.style().unpolish(self.status_chip)
        self.status_chip.style().polish(self.status_chip)
        self.status_chip.update()



class SecondaryTabRail(QWidget):
    """Right side secondary tab rail for workspace sub-page navigation."""

    tab_selected = Signal(int)  # sub-page stack index
    width_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("secondaryTabRail")
        self._buttons: list[SecondaryTabRailItem | QPushButton] = []
        self._tabs_config: list[tuple[str, str]] = []  # (title, status)
        self._built_analysis_mode: bool | None = None
        self._header_widget: QWidget | None = None
        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)
        self._layout_mode = LayoutMode.EXPANDED
        self._compact_labels = True
        self._hover_expand = False
        self._expanded = True
        self._persistent_expanded = False
        self._persistent_width = TAB_RAIL_EXPANDED_WIDTH
        self._collapsed_width = 58
        self._hover_expanded_width = 390
        self._width_animation = QVariantAnimation(self)
        self._width_animation.setDuration(160)

        self._width_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_animation.valueChanged.connect(
            lambda value: self._set_overlay_width(round(float(value)))
        )
        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(120)
        self._collapse_timer.timeout.connect(self.collapse)

        self.setup_ui()

    def setup_ui(self) -> None:
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(8, 12, 8, 12)
        self.layout.setSpacing(8)
        self.setFixedWidth(TAB_RAIL_EXPANDED_WIDTH)

    def set_tabs(self, tabs: list[tuple[str, str]]) -> bool:
        """Set sub-pages list [(title, status_text), ...] and rebuild buttons when needed.

        Returns True when the button widgets were rebuilt, or False when existing
        buttons were updated in-place.
        """
        tabs_list = list(tabs)
        analysis_mode = self.property("analysisRail") is True
        if (
            self._built_analysis_mode == analysis_mode
            and len(tabs_list) == len(self._buttons)
            and [title for title, _ in tabs_list] == [title for title, _ in self._tabs_config]
        ):
            self._tabs_config = tabs_list
            for idx, ((title, status), btn) in enumerate(zip(tabs_list, self._buttons)):
                if isinstance(btn, SecondaryTabRailItem) and btn._status != status:
                    btn.set_status(status)
                    btn.setToolTip(f"{title} ({status})")
                if idx == 0 and self._btn_group.checkedButton() is None:
                    btn.setChecked(True)
            self._apply_display_mode()
            return False

        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                if isinstance(widget, QAbstractButton):
                    self._btn_group.removeButton(widget)
                widget.deleteLater()
        self._buttons.clear()
        self._tabs_config = tabs_list
        self._built_analysis_mode = analysis_mode
        self._header_widget = None

        if analysis_mode:
            header = QHBoxLayout()
            header.setContentsMargins(14, 4, 14, 4)
            header_title = QLabel("Analysis flow")
            header_title.setObjectName("tabRailHeaderTitle")
            header_title.setProperty("i18nSourceText", "Analysis flow")
            header_action = QLabel("Collapse ＾")
            header_action.setObjectName("tabRailHeaderAction")
            header_action.setProperty("i18nSourceText", "Collapse ＾")
            header.addWidget(header_title)
            header.addStretch(1)
            header.addWidget(header_action)
            header_widget = QWidget(self)
            header_widget.setObjectName("tabRailHeader")
            header_widget.setLayout(header)
            self._header_widget = header_widget
            self.layout.addWidget(header_widget)

        for idx, (title, status) in enumerate(tabs_list):
            icon_name = self._analysis_icon_name(title)
            btn = SecondaryTabRailItem(
                index=idx + 1,
                title=title,
                status=status,
                icon_asset=icon_name,
                parent=self,
            )
            btn.set_analysis_mode(analysis_mode)
            btn.setToolTip(f"{title} ({status})")
            if idx == 0:
                btn.setChecked(True)

            btn.clicked.connect(lambda _, i=idx: self.tab_selected.emit(i))
            self._btn_group.addButton(btn)
            self.layout.addWidget(btn)
            self._buttons.append(btn)

        self.layout.addStretch()
        self._apply_display_mode()
        return True


    @staticmethod
    def _analysis_icon_name(title: str) -> str | None:
        names = {
            "Project summary": "An_E2.png", "项目概览": "An_E2.png",
            "Data preprocessing": "An_E3.png", "数据预处理": "An_E3.png",
            "Event detection": "An_E4.png", "事件检测": "An_E4.png",
            "Sync & preview": "An_E5.png", "同步与预览": "An_E5.png",
            "AOI & visual recognition": "An_E7.png", "AOI 与视觉识别": "An_E7.png",
            "Visual recognition": "An_E6.png", "视觉识别": "An_E6.png",
            "AOI calculation": "An_E7.png", "AOI 计算": "An_E7.png",
            "External camera": "An_E8.png", "外部相机": "An_E8.png",
            "Run monitor": "An_E9.png", "运行监控": "An_E9.png",
            "AOI Mapping": "An_E7.png",
            "Epoch labeling": "An_E10.png", "Epoch 标注": "An_E10.png",
        }
        return names.get(title)

    def set_compact_labels(self, enabled: bool) -> None:
        """Choose whether COMPACT mode uses a narrow, single-character rail."""
        if self._compact_labels == enabled:
            return
        self._compact_labels = enabled
        self._apply_display_mode()

    def set_persistent_expanded(
        self,
        enabled: bool,
        *,
        width: int = ANALYSIS_RAIL_WIDTH,
    ) -> None:
        """Keep a contextual rail expanded instead of using hover disclosure."""
        self._persistent_expanded = enabled
        self._persistent_width = max(220, int(width))
        self._apply_display_mode()

    def _uses_compact_labels(self) -> bool:
        return (
            self._hover_expand and not self._expanded
        ) or (self._layout_mode == LayoutMode.COMPACT and self._compact_labels)

    def _apply_display_mode(self) -> None:
        is_compact = self._uses_compact_labels()
        if is_compact:
            target_width = (
                self._collapsed_width if self._hover_expand else TAB_RAIL_COLLAPSED_WIDTH
            )
        elif self._persistent_expanded and self._layout_mode != LayoutMode.DRAWER:
            target_width = self._persistent_width
        else:
            target_width = (
                self._hover_expanded_width
                if self._hover_expand
                else TAB_RAIL_EXPANDED_WIDTH
            )
        self.setFixedWidth(target_width)
        if self._header_widget is not None:
            self._header_widget.setVisible(not is_compact)

        is_single_char = (self._layout_mode == LayoutMode.COMPACT and self._compact_labels)
        for btn in self._buttons:
            if isinstance(btn, SecondaryTabRailItem):
                btn.set_compact_mode(is_single_char)
                btn.set_expanded(not is_compact)

    def set_hover_expand_enabled(self, enabled: bool) -> None:
        """Use a compact bookmark strip that expands leftward on hover."""
        self._hover_expand = enabled
        self._expanded = not enabled
        self.setProperty("hoverExpand", enabled)
        self._apply_display_mode()

    def expand(self, *, animated: bool = True) -> None:
        if not self._hover_expand:
            return
        self._collapse_timer.stop()
        self._expanded = True
        for btn in self._buttons:
            if isinstance(btn, SecondaryTabRailItem):
                btn.set_expanded(True)
        self._animate_width(self._hover_expanded_width, animated)
        self.setProperty("expanded", True)
        self.style().unpolish(self)
        self.style().polish(self)

    def collapse(self, *, animated: bool = True) -> None:
        if not self._hover_expand:
            return
        self._expanded = False
        for btn in self._buttons:
            if isinstance(btn, SecondaryTabRailItem):
                btn.set_expanded(False)
        self._animate_width(self._collapsed_width, animated)
        self.setProperty("expanded", False)
        self.style().unpolish(self)
        self.style().polish(self)


    def _animate_width(self, target: int, animated: bool) -> None:
        self._width_animation.stop()
        if not animated:
            self._set_overlay_width(target)
            return
        self._width_animation.setStartValue(self.width())
        self._width_animation.setEndValue(target)
        self._width_animation.start()

    def _set_overlay_width(self, width: int) -> None:
        """Keep the right edge fixed while the floating bookmark expands left."""
        parent = self.parentWidget()
        right_edge = parent.width() if parent is not None else self.geometry().right() + 1
        self.setFixedWidth(width)
        self.width_changed.emit(width)
        if self._hover_expand and parent is not None:
            self.move(right_edge - width, self.y())

    def enterEvent(self, event: QEvent) -> None:
        self.expand()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        if self._hover_expand:
            self._collapse_timer.start()
        super().leaveEvent(event)

    def update_responsive_mode(self, mode: LayoutMode) -> None:
        """Adapt rail width and label expansion."""
        self._layout_mode = mode
        self._apply_display_mode()

    def set_active_index(self, index: int) -> None:
        """Keep the bookmark selection aligned with the workspace stack."""
        if 0 <= index < len(self._buttons):
            self._buttons[index].setChecked(True)
