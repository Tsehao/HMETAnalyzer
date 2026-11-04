"""Unified 3-segment split button for multi-recording selection and serial batch execution."""

from __future__ import annotations

import time
from typing import Any, Iterable, Mapping, Sequence

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from hmet_analyzer.app.themes.analysis_light_theme import is_analysis_light_widget
from hmet_analyzer.app.widgets.recording_multi_select_dropdown import (
    RecordingMultiSelectPopup,
    RecordingSelectionItem,
    build_recording_selection_items,
)

_FULL_SELECTOR_TEXT = "选择 recording"
_COMPACT_SELECTOR_TEXT = "选择记录"
_RUN_SEGMENT_TEXT = "运行"
_ZERO_SELECTION_REASON = "请先选择至少 1 条可运行的 recording"


class RecordingBatchRunButton(QFrame):
    """Unified 3-segment split button: ``[选择 recording | N | 运行]``.

    The left selector segment opens the anchored
    :class:`RecordingMultiSelectPopup`. The middle count segment is a read-only
    integer badge. The right action segment emits :attr:`runRequested` (and
    compatibility alias :attr:`clicked`).
    """

    selectionRequested = Signal()
    runRequested = Signal()
    clicked = Signal()
    selectionChanged = Signal(list)
    popupAboutToOpen = Signal()

    def __init__(
        self,
        text: str = _RUN_SEGMENT_TEXT,
        parent: QWidget | None = None,
        *,
        object_name: str = "recordingBatchRunButton",
        fixed_height: int | None = 40,
        border_radius: int = 8,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setProperty("recordingBatchRunButton", True)
        self._border_radius = max(2, int(border_radius))
        if fixed_height is not None:
            self.setFixedHeight(int(fixed_height))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._status_text = str(text or _RUN_SEGMENT_TEXT)
        self._project_id: str | None = None
        self._items: tuple[RecordingSelectionItem, ...] = ()
        self._selected_ids: list[str] = []
        self._selection_count: int = 0
        self._frozen_count: int | None = None
        self._run_enabled: bool = True
        self._selector_enabled: bool = True
        self._busy: bool = False
        self._disabled_reason: str = ""
        self._initialized_selection: bool = False
        self._user_cleared_selection: bool = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.left_button = QPushButton(_FULL_SELECTOR_TEXT, self)
        self.left_button.setObjectName("recordingBatchRunLeftSegment")
        self.left_button.setToolTip(_FULL_SELECTOR_TEXT)
        self.left_button.setAccessibleName(_FULL_SELECTOR_TEXT)
        self.left_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.left_button.setMinimumWidth(0)
        self.left_button.setMinimumHeight(0)
        self.left_button.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.left_button.clicked.connect(self._toggle_popup)
        layout.addWidget(self.left_button, 1)

        self.divider_1 = QFrame(self)
        self.divider_1.setObjectName("recordingBatchRunDivider")
        self.divider_1.setFrameShape(QFrame.Shape.VLine)
        self.divider_1.setFixedWidth(1)
        layout.addWidget(self.divider_1, 0)

        self.count_label = QLabel("0", self)
        self.count_label.setObjectName("recordingBatchRunCountSegment")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_label.setMinimumWidth(0)
        self.count_label.setMinimumHeight(0)
        self.count_label.setCursor(Qt.CursorShape.ArrowCursor)
        self.count_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        layout.addWidget(self.count_label, 1)

        self.divider_2 = QFrame(self)
        self.divider_2.setObjectName("recordingBatchRunDivider")
        self.divider_2.setFrameShape(QFrame.Shape.VLine)
        self.divider_2.setFixedWidth(1)
        layout.addWidget(self.divider_2, 0)

        self.right_button = QPushButton(_RUN_SEGMENT_TEXT, self)
        self.right_button.setObjectName("recordingBatchRunRightSegment")
        self.right_button.setMinimumWidth(0)
        self.right_button.setMinimumHeight(0)
        self.right_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.right_button.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.right_button.clicked.connect(self._on_right_button_clicked)
        layout.addWidget(self.right_button, 1)

        self.popup = RecordingMultiSelectPopup(self, with_controls=True)
        self.popup.selectionChanged.connect(self._on_popup_selection_changed)

        self._apply_inline_segment_styles()
        self._sync_state()

    def set_project_id(self, project_id: str | None) -> None:
        """Reset per-project selection state when switching projects."""
        normalized = str(project_id).strip() if project_id else None
        if normalized != self._project_id:
            self._project_id = normalized
            self._initialized_selection = False
            self._user_cleared_selection = False
            self._selected_ids = []
            self._selection_count = 0
            if self.popup.isVisible():
                self.popup.close()
            self._sync_state()

    def set_recordings(
        self,
        recordings: Sequence[Any],
        default_recording_id: str | None = None,
        *,
        active_recording_id: str | None = None,
        eligibility_overrides: Mapping[str, tuple[bool, str]] | None = None,
        selected_ids: Iterable[str] | None = None,
        selected_recording_ids: Iterable[str] | None = None,
        preserve_selection: bool = True,
        preserve_ineligible_selected: bool = False,
    ) -> None:
        """Populate popup choices from raw recording views or items."""
        if (
            recordings
            and all(isinstance(item, RecordingSelectionItem) for item in recordings)
            and eligibility_overrides is None
        ):
            items: tuple[RecordingSelectionItem, ...] = tuple(recordings)
        else:
            items = build_recording_selection_items(
                recordings, eligibility_overrides=eligibility_overrides
            )
        resolved_default = (
            default_recording_id
            if default_recording_id is not None
            else active_recording_id
        )
        resolved_selected = (
            selected_ids if selected_ids is not None else selected_recording_ids
        )
        self.set_selection_items(
            items,
            default_recording_id=resolved_default,
            selected_ids=resolved_selected,
            preserve_selection=preserve_selection,
            preserve_ineligible_selected=preserve_ineligible_selected,
        )

    def set_selection_items(
        self,
        items: Sequence[RecordingSelectionItem],
        default_recording_id: str | None = None,
        *,
        active_recording_id: str | None = None,
        selected_ids: Iterable[str] | None = None,
        selected_recording_ids: Iterable[str] | None = None,
        preserve_selection: bool = True,
        preserve_ineligible_selected: bool = False,
    ) -> None:
        """Populate popup choices from normalized :class:`RecordingSelectionItem` rows."""
        if default_recording_id is None and active_recording_id is not None:
            default_recording_id = active_recording_id
        if selected_ids is None and selected_recording_ids is not None:
            selected_ids = selected_recording_ids
        self._items = tuple(items)
        all_ids = [item.recording_id for item in self._items]
        all_set = set(all_ids)
        eligible_ids = [item.recording_id for item in self._items if item.eligible]
        eligible_set = set(eligible_ids)
        allowed_set = all_set if preserve_ineligible_selected else eligible_set

        if selected_ids is not None:
            requested = [
                str(rid)
                for rid in selected_ids
                if str(rid) in allowed_set
            ]
            resolved_set = set(requested)
            self._initialized_selection = True
        elif preserve_selection and self._initialized_selection:
            if self._user_cleared_selection:
                resolved_set = set()
            else:
                preserved = [rid for rid in self._selected_ids if rid in allowed_set]
                if preserved:
                    resolved_set = set(preserved)
                elif default_recording_id and default_recording_id in eligible_set:
                    resolved_set = {str(default_recording_id)}
                elif eligible_ids:
                    resolved_set = {eligible_ids[0]}
                else:
                    resolved_set = set()
        else:
            self._initialized_selection = True
            self._user_cleared_selection = False
            if default_recording_id and str(default_recording_id) in eligible_set:
                resolved_set = {str(default_recording_id)}
            elif eligible_ids:
                resolved_set = {eligible_ids[0]}
            else:
                resolved_set = set()

        self._selected_ids = [
            item.recording_id
            for item in self._items
            if item.recording_id in resolved_set
            and (preserve_ineligible_selected or item.eligible)
        ]
        self._selection_count = len(self._selected_ids)
        self.popup.set_recordings(self._items, self._selected_ids)
        self._sync_state()

    def selected_recording_ids(self) -> list[str]:
        """Return currently checked recording IDs in canonical list order."""
        if self._items:
            selected_set = set(self.popup.selected_ids())
            return [
                item.recording_id
                for item in self._items
                if item.recording_id in selected_set
            ]
        return list(self._selected_ids)

    def set_selected_recording_ids(
        self,
        recording_ids: Iterable[str],
        *,
        emit_signal: bool = False,
        preserve_ineligible: bool = False,
    ) -> None:
        """Programmatically set the checked recording IDs."""
        target_set = {str(rid) for rid in recording_ids if str(rid).strip()}
        if self._items:
            allowed_set = (
                {item.recording_id for item in self._items}
                if preserve_ineligible
                else {item.recording_id for item in self._items if item.eligible}
            )
            target_set &= allowed_set
            self._selected_ids = [
                item.recording_id
                for item in self._items
                if item.recording_id in target_set
            ]
            self.popup.set_recordings(self._items, self._selected_ids)
        else:
            self._selected_ids = sorted(target_set)
        self._initialized_selection = True
        self._user_cleared_selection = len(self._selected_ids) == 0
        self._selection_count = len(self._selected_ids)
        self._sync_state()
        if emit_signal:
            self.selectionChanged.emit(list(self._selected_ids))

    def selection_count(self) -> int:
        """Return the number of currently selected recordings."""
        return self._selection_count

    def setSelectionCount(self, count: int) -> None:  # noqa: N802
        """Update the displayed count badge directly."""
        self._selection_count = max(0, int(count))
        self._sync_state()

    def setRunEnabled(self, enabled: bool, reason: str = "") -> None:  # noqa: N802
        """Enable or disable the right-side execution segment without locking the selector."""
        self._run_enabled = bool(enabled)
        self._disabled_reason = str(reason or "").strip()
        self._sync_state()

    def _first_ineligible_selected_reason(self) -> str:
        if not self._items or not self._selected_ids:
            return ""
        selected_set = set(self._selected_ids)
        for item in self._items:
            if item.recording_id in selected_set and not item.eligible:
                detail = item.disabled_reason or "不可运行"
                return f"{item.display_name}: {detail}"
        return ""

    def isRunEnabled(self) -> bool:  # noqa: N802
        """Return whether the right-side execution segment is currently clickable."""
        has_ineligible_selected = bool(self._first_ineligible_selected_reason())
        return bool(
            not self._busy
            and self._run_enabled
            and self._selection_count > 0
            and not has_ineligible_selected
        )

    def setSelectorEnabled(self, enabled: bool) -> None:  # noqa: N802
        """Enable or disable the left-side recording selector segment."""
        self._selector_enabled = bool(enabled)
        self._sync_state()

    def setBusy(self, busy: bool, *, frozen_count: int | None = None) -> None:  # noqa: N802
        """Lock or unlock all three segments during batch execution."""
        was_busy = self._busy
        self._busy = bool(busy)
        if self._busy:
            if frozen_count is not None:
                self._frozen_count = max(0, int(frozen_count))
            elif not was_busy or self._frozen_count is None:
                self._frozen_count = self._selection_count
            if self.popup.isVisible():
                self.popup.close()
        else:
            self._frozen_count = None
        self._sync_state()

    def isBusy(self) -> bool:  # noqa: N802
        """Return whether the button is in the busy/running state."""
        return self._busy

    # --- QPushButton compatibility shims ---

    def click(self) -> None:
        """Trigger the right-side execution action when enabled."""
        if self.right_button.isEnabled():
            self.right_button.click()

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        """Compatibility setter: controls the execution segment while keeping selector openable."""
        super().setEnabled(True)
        self.setRunEnabled(bool(enabled), self._disabled_reason)

    def isEnabled(self) -> bool:  # noqa: N802
        """Compatibility getter: reports whether the execution action can currently run."""
        return bool(super().isEnabled() and self.isRunEnabled())

    def text(self) -> str:
        """Return the logical action/status text for compatibility with legacy callers."""
        return self._status_text

    def setText(self, text: str) -> None:  # noqa: N802
        """Store logical status text without overwriting the fixed 3-segment labels."""
        self._status_text = str(text or _RUN_SEGMENT_TEXT)
        self._sync_state()

    def setToolTip(self, tip: str) -> None:  # noqa: N802
        """Forward caller tooltip updates to the execution reason when disabled."""
        super().setToolTip(tip)
        if tip and not self._run_enabled:
            self._disabled_reason = str(tip)
        self._sync_state()

    # --- Internal event & popup handling ---

    def _apply_inline_segment_styles(self) -> None:
        inner_radius = max(1, self._border_radius - 1)
        self.setStyleSheet(
            f"""
            QFrame[recordingBatchRunButton="true"] {{
                background-color: #3B82F6;
                border: 1px solid #2563EB;
                border-radius: {self._border_radius}px;
                padding: 0px;
                margin: 0px;
            }}
            QFrame[recordingBatchRunButton="true"][runEnabled="false"] {{
                background-color: #FAF8F2;
                border: 1px solid #DED8CB;
            }}
            QPushButton#recordingBatchRunLeftSegment {{
                background-color: #3B82F6;
                color: #FFFFFF;
                border: none;
                border-top-left-radius: {inner_radius}px;
                border-bottom-left-radius: {inner_radius}px;
                border-top-right-radius: 0px;
                border-bottom-right-radius: 0px;
                padding: 0px 2px;
                margin: 0px;
                min-width: 0px;
                min-height: 0px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#recordingBatchRunLeftSegment:hover:enabled {{
                background-color: #2563EB;
                color: #FFFFFF;
            }}
            QPushButton#recordingBatchRunLeftSegment:disabled {{
                background-color: #E7E3DB;
                color: #9B988F;
            }}
            QFrame#recordingBatchRunDivider {{
                background-color: rgba(255, 255, 255, 235);
                color: rgba(255, 255, 255, 235);
                border: none;
                min-width: 1px;
                max-width: 1px;
                margin: 0px;
                padding: 0px;
            }}
            QLabel#recordingBatchRunCountSegment {{
                background-color: #3B82F6;
                color: #FFFFFF;
                border: none;
                padding: 0px 2px;
                margin: 0px;
                min-width: 0px;
                min-height: 0px;
                font-size: 12px;
                font-weight: 700;
            }}
            QLabel#recordingBatchRunCountSegment[zeroCount="true"] {{
                background-color: #E7E3DB;
                color: #9B988F;
            }}
            QLabel#recordingBatchRunCountSegment:disabled {{
                background-color: #E7E3DB;
                color: #77756D;
            }}
            QPushButton#recordingBatchRunRightSegment {{
                background-color: #3B82F6;
                color: #FFFFFF;
                border: none;
                border-top-left-radius: 0px;
                border-bottom-left-radius: 0px;
                border-top-right-radius: {inner_radius}px;
                border-bottom-right-radius: {inner_radius}px;
                padding: 0px 2px;
                margin: 0px;
                min-width: 0px;
                min-height: 0px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#recordingBatchRunRightSegment:hover:enabled {{
                background-color: #2563EB;
            }}
            QPushButton#recordingBatchRunRightSegment:pressed:enabled {{
                background-color: #1D4ED8;
            }}
            QPushButton#recordingBatchRunRightSegment:disabled {{
                background-color: #E7E3DB;
                color: #9B988F;
            }}
            """
        )

    def _toggle_popup(self) -> None:
        if self._busy or not self._selector_enabled:
            return
        if self.popup.isVisible():
            self.popup.close()
            return
        if time.monotonic() - self.popup.last_hide_time < 0.15:
            return
        self.selectionRequested.emit()
        self.popupAboutToOpen.emit()
        self.popup.setProperty(
            "analysisLightTheme", is_analysis_light_widget(self)
        )
        self.popup.open_anchored(self)

    def _on_popup_selection_changed(self, selected_ids: list[str]) -> None:
        if self._busy:
            return
        selected_set = {str(rid) for rid in selected_ids}
        if self._items:
            previously_selected = set(self._selected_ids)
            self._selected_ids = [
                item.recording_id
                for item in self._items
                if item.recording_id in selected_set
                and (item.eligible or item.recording_id in previously_selected)
            ]
        else:
            self._selected_ids = list(selected_ids)
        self._initialized_selection = True
        self._user_cleared_selection = len(self._selected_ids) == 0
        self._selection_count = len(self._selected_ids)
        self._sync_state()
        self.selectionChanged.emit(list(self._selected_ids))

    def _on_right_button_clicked(self) -> None:
        if not self.isRunEnabled():
            return
        if self.popup.isVisible():
            self.popup.close()
        self.runRequested.emit()
        self.clicked.emit()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_responsive_labels()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._update_responsive_labels()
        self._sync_theme_properties()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
            QEvent.Type.ParentChange,
        ):
            self._sync_theme_properties()

    def _update_responsive_labels(self) -> None:
        total_width = self.width()
        if total_width <= 100 and not self.isVisible():
            use_compact = False
        else:
            left_third_inner = max(0, (total_width - 2) // 3 - 8)
            full_text_width = self.left_button.fontMetrics().horizontalAdvance(
                _FULL_SELECTOR_TEXT
            )
            use_compact = total_width > 0 and (
                total_width < 275 or full_text_width > left_third_inner
            )
        target_text = _COMPACT_SELECTOR_TEXT if use_compact else _FULL_SELECTOR_TEXT
        if self.left_button.minimumWidth() != 0:
            self.left_button.setMinimumWidth(0)
        if self.left_button.text() != target_text:
            self.left_button.setText(target_text)
        self.left_button.setToolTip(_FULL_SELECTOR_TEXT)
        self.left_button.setAccessibleName(_FULL_SELECTOR_TEXT)

    def _sync_theme_properties(self) -> None:
        light = is_analysis_light_widget(self)
        for widget in (
            self,
            self.left_button,
            self.divider_1,
            self.count_label,
            self.divider_2,
            self.right_button,
        ):
            if widget.property("analysisLightTheme") != light:
                widget.setProperty("analysisLightTheme", light)
                style = widget.style()
                if style is not None:
                    style.unpolish(widget)
                    style.polish(widget)

    def _sync_state(self) -> None:
        displayed_count = (
            self._frozen_count
            if (self._busy and self._frozen_count is not None)
            else self._selection_count
        )
        displayed_count = max(0, int(displayed_count))
        displayed_count_text = str(displayed_count)
        if self.count_label.text() != displayed_count_text:
            self.count_label.setText(displayed_count_text)

        selector_enabled = bool(not self._busy and self._selector_enabled)
        ineligible_selected_reason = self._first_ineligible_selected_reason()
        exec_enabled = bool(
            not self._busy
            and self._run_enabled
            and self._selection_count > 0
            and not ineligible_selected_reason
        )

        # Check the widget's explicit disabled bit rather than effective
        # isEnabled(): a disabled ancestor must not make us overwrite the
        # segment's local enabled state on every refresh.
        for widget, enabled in (
            (self.left_button, selector_enabled),
            (self.count_label, selector_enabled),
            (self.right_button, exec_enabled),
        ):
            locally_enabled = not widget.testAttribute(
                Qt.WidgetAttribute.WA_ForceDisabled
            )
            if locally_enabled != enabled:
                widget.setEnabled(enabled)

        for widget, cursor_shape in (
            (
                self.left_button,
                Qt.CursorShape.PointingHandCursor
                if selector_enabled
                else Qt.CursorShape.ForbiddenCursor,
            ),
            (self.count_label, Qt.CursorShape.ArrowCursor),
            (
                self.right_button,
                Qt.CursorShape.PointingHandCursor
                if exec_enabled
                else Qt.CursorShape.ForbiddenCursor,
            ),
        ):
            if widget.cursor().shape() != cursor_shape:
                widget.setCursor(cursor_shape)

        if self.left_button.toolTip() != _FULL_SELECTOR_TEXT:
            self.left_button.setToolTip(_FULL_SELECTOR_TEXT)
        if self.left_button.accessibleName() != _FULL_SELECTOR_TEXT:
            self.left_button.setAccessibleName(_FULL_SELECTOR_TEXT)

        if self._busy:
            busy_reason = (
                self._disabled_reason or "批量任务运行中，请等待当前任务完成或取消"
            )
            right_tool_tip = busy_reason
            count_tool_tip = f"当前批次共 {displayed_count} 条 recording"
        elif self._selection_count == 0:
            zero_reason = self._disabled_reason or _ZERO_SELECTION_REASON
            right_tool_tip = zero_reason
            count_tool_tip = "已选 0 条 recording"
        elif not self._run_enabled or ineligible_selected_reason:
            unmet_reason = (
                self._disabled_reason
                or ineligible_selected_reason
                or "当前条件未就绪，暂不可运行"
            )
            right_tool_tip = unmet_reason
            count_tool_tip = f"已选 {displayed_count} 条 recording"
        else:
            run_tip = (
                f"{self._status_text}（共 {displayed_count} 条 recording）"
                if self._status_text and self._status_text != _RUN_SEGMENT_TEXT
                else f"运行已选的 {displayed_count} 条 recording"
            )
            right_tool_tip = run_tip
            count_tool_tip = f"已选 {displayed_count} 条 recording"

        if self.right_button.toolTip() != right_tool_tip:
            self.right_button.setToolTip(right_tool_tip)
        if self.count_label.toolTip() != count_tool_tip:
            self.count_label.setToolTip(count_tool_tip)

        zero_flag = displayed_count == 0
        style_state = (exec_enabled, self._busy, zero_flag)
        for widget in (
            self,
            self.left_button,
            self.divider_1,
            self.count_label,
            self.divider_2,
            self.right_button,
        ):
            current_style_state = (
                widget.property("runEnabled"),
                widget.property("busyState"),
                widget.property("zeroCount"),
            )
            if current_style_state != style_state:
                widget.setProperty("runEnabled", exec_enabled)
                widget.setProperty("busyState", self._busy)
                widget.setProperty("zeroCount", zero_flag)
                style = widget.style()
                if style is not None:
                    style.unpolish(widget)
                    style.polish(widget)
                widget.update()
