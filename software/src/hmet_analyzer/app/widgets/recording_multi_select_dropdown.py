"""Reusable multi-select dropdown and checklist popup widgets for project recordings."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Mapping, Sequence

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.pages.analysis.aoi_recording_labels import recording_display_name
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    ANALYSIS_LIGHT_BORDER,
    ANALYSIS_LIGHT_CARD,
    ANALYSIS_LIGHT_MUTED,
    ANALYSIS_LIGHT_TEXT,
    install_analysis_light_card_shadow,
    is_analysis_light_widget,
)
from PySide6.QtCore import QCoreApplication


@dataclass(frozen=True)
class RecordingSelectionItem:
    """Normalized recording item for batch multi-select popups."""

    recording_id: str
    display_name: str
    subtitle: str = ""
    eligible: bool = True
    disabled_reason: str = ""


def _attr_or_key(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _human_display_name(recording: Any) -> str:
    """Return the human-facing recording name, falling back to recording_id only when no name exists."""
    for attribute in (
        "display_name",
        "subject_id",
        "participant_id",
        "display_label",
        "recording_label",
        "name",
        "file_name",
    ):
        value = str(_attr_or_key(recording, attribute, "") or "").strip()
        if value:
            return value
    fallback = recording_display_name(recording)
    if fallback and fallback != "—":
        return fallback
    rec_id = str(_attr_or_key(recording, "recording_id", "") or "").strip()
    return rec_id or "—"


def _extract_auxiliary_hint(recording: Any, primary_name: str) -> str:
    """Return an auxiliary hint to disambiguate duplicate recording display names."""
    for attribute in (
        "subtitle",
        "recording_label",
        "display_label",
        "file_name",
        "name",
        "participant_id",
        "subject_id",
    ):
        value = str(_attr_or_key(recording, attribute, "") or "").strip()
        if value and value != primary_name:
            return value
    rec_id = str(_attr_or_key(recording, "recording_id", "") or "").strip()
    if rec_id and rec_id != primary_name:
        return rec_id[-8:] if len(rec_id) > 10 else rec_id
    return ""


def build_recording_selection_items(
    recordings: Sequence[Any],
    *,
    eligibility_overrides: Mapping[str, tuple[bool, str]] | None = None,
) -> tuple[RecordingSelectionItem, ...]:
    """Normalize arbitrary recording descriptors into RecordingSelectionItem objects.

    Automatically disambiguates duplicate human-facing display names with an
    auxiliary subtitle so internal recording IDs are never used as primary names.
    """
    raw_entries: list[tuple[Any, str, str, bool, str]] = []
    name_counts: dict[str, int] = {}

    for rec in recordings:
        if isinstance(rec, RecordingSelectionItem):
            rec_id = str(rec.recording_id).strip()
            if not rec_id:
                continue
            disp = str(rec.display_name or rec_id).strip()
            eligible = bool(rec.eligible)
            reason = str(rec.disabled_reason or "").strip()
            if eligibility_overrides and rec_id in eligibility_overrides:
                eligible, reason = eligibility_overrides[rec_id]
            name_counts[disp] = name_counts.get(disp, 0) + 1
            raw_entries.append((rec, rec_id, disp, eligible, reason))
            continue

        if isinstance(rec, (tuple, list)) and len(rec) >= 2:
            rec_id = str(rec[0] or "").strip()
            if not rec_id:
                continue
            disp = str(rec[1] or rec_id).strip()
            eligible = bool(rec[2]) if len(rec) >= 3 else True
            reason = str(rec[3] or "").strip() if len(rec) >= 4 else ""
            if eligibility_overrides and rec_id in eligibility_overrides:
                eligible, reason = eligibility_overrides[rec_id]
            name_counts[disp] = name_counts.get(disp, 0) + 1
            raw_entries.append((rec, rec_id, disp, eligible, reason))
            continue

        rec_id = str(_attr_or_key(rec, "recording_id", "") or "").strip()
        if not rec_id:
            continue
        disp = _human_display_name(rec)
        if eligibility_overrides and rec_id in eligibility_overrides:
            eligible, reason = eligibility_overrides[rec_id]
        else:
            raw_eligible = _attr_or_key(rec, "eligible", None)
            if raw_eligible is None:
                raw_eligible = _attr_or_key(rec, "is_ready", None)
            if raw_eligible is None:
                raw_eligible = _attr_or_key(rec, "video_available", None)
            eligible = True if raw_eligible is None else bool(raw_eligible)

            reason = str(
                _attr_or_key(rec, "disabled_reason", "")
                or _attr_or_key(rec, "status_reason", "")
                or _attr_or_key(rec, "unavailable_reason", "")
                or ""
            ).strip()
            if eligible and reason.casefold() in {"ready", "available", "ok"}:
                reason = ""
            elif not eligible and not reason:
                reason = QCoreApplication.translate("RecordingSelectionItem", "Prerequisite data missing")

        name_counts[disp] = name_counts.get(disp, 0) + 1
        raw_entries.append((rec, rec_id, disp, eligible, reason))

    normalized: list[RecordingSelectionItem] = []
    for rec, rec_id, disp, eligible, reason in raw_entries:
        if isinstance(rec, RecordingSelectionItem) and rec.subtitle:
            subtitle = rec.subtitle
        elif name_counts.get(disp, 0) > 1:
            subtitle = _extract_auxiliary_hint(rec, disp)
        else:
            subtitle = str(_attr_or_key(rec, "subtitle", "") or "").strip()
        normalized.append(
            RecordingSelectionItem(
                recording_id=rec_id,
                display_name=disp,
                subtitle=subtitle,
                eligible=eligible,
                disabled_reason=reason if not eligible else "",
            )
        )
    return tuple(normalized)


class CheckmarkIcon(QWidget):
    """Draws a crisp checkmark vector when checked, transparent when unchecked."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self._checked = checked
        self._muted = False

    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        if self._checked != checked:
            self._checked = checked
            self.update()

    def setMuted(self, muted: bool) -> None:  # noqa: N802
        if self._muted != muted:
            self._muted = muted
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._checked:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._muted:
            color = "#B42318"
        else:
            color = ANALYSIS_LIGHT_ACCENT if is_analysis_light_widget(self) else "#2563EB"
        pen = QPen(QColor(color), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(3, 8)
        path.lineTo(6.5, 12)
        path.lineTo(13, 4)
        painter.drawPath(path)


class RecordingItemRow(QFrame):
    """Clickable row representing a recording in the multi-select dropdown."""

    toggled = Signal(str, bool)

    def __init__(
        self,
        recording_id: str,
        display_name: str,
        checked: bool = False,
        parent: QWidget | None = None,
        row_object_name: str = "aoiSaveRecordingRow",
        *,
        subtitle: str = "",
        eligible: bool = True,
        disabled_reason: str = "",
    ) -> None:
        super().__init__(parent)
        self.recording_id = str(recording_id)
        self.display_name = str(display_name)
        self.subtitle = str(subtitle or "").strip()
        self.eligible = bool(eligible)
        self.disabled_reason = str(disabled_reason or "").strip()
        self._checked = bool(checked)
        self.setObjectName(row_object_name)
        self.setProperty("eligible", self.eligible)
        self.setFixedHeight(30)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(8)

        self.check_icon = CheckmarkIcon(self._checked, self)
        self.check_icon.setMuted(not self.eligible)
        self.check_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        label_text = (
            f"{self.display_name} ({self.subtitle})"
            if self.subtitle
            else self.display_name
        )
        self.name_label = QLabel(label_text, self)
        self.name_label.setObjectName("aoiSaveRecordingName")
        self.name_label.setProperty("eligible", self.eligible)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        layout.addWidget(self.check_icon)
        layout.addWidget(self.name_label, 1)

        self.reason_label: QLabel | None = None
        if not self.eligible:
            reason_text = self.disabled_reason or QCoreApplication.translate("RecordingSelectionItem", "Cannot run")
            self.reason_label = QLabel(reason_text, self)
            self.reason_label.setObjectName("recordingRowDisabledReason")
            self.reason_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(self.reason_label, 0, Qt.AlignmentFlag.AlignRight)

        self._apply_row_visual_state()

    def _apply_row_visual_state(self) -> None:
        light = is_analysis_light_widget(self)
        text_color = ANALYSIS_LIGHT_TEXT if light else "#3D3B35"
        muted_color = ANALYSIS_LIGHT_MUTED if light else "#94A3B8"
        if self.eligible:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.name_label.setStyleSheet(
                f"background: transparent; color: {text_color}; font-size: 12px;"
            )
        else:
            # Allow unchecking an item that became ineligible after being checked,
            # but forbid checking an unchecked ineligible item.
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if self._checked
                else Qt.CursorShape.ForbiddenCursor
            )
            name_col = "#B42318" if self._checked else muted_color
            self.name_label.setStyleSheet(
                f"background: transparent; color: {name_col}; font-size: 12px;"
            )
            if self.reason_label is not None:
                reason_col = "#B42318" if self._checked else muted_color
                self.reason_label.setStyleSheet(
                    f"background: transparent; color: {reason_col}; font-size: 11px;"
                )

        tooltip_parts = [self.display_name]
        if self.subtitle:
            tooltip_parts.append(QCoreApplication.translate("RecordingSelectionItem", "ID: {subtitle}").format(subtitle=self.subtitle))
        if not self.eligible and self.disabled_reason:
            tooltip_parts.append(QCoreApplication.translate("RecordingSelectionItem", "Cannot run because: {disabled_reason}").format(disabled_reason=self.disabled_reason))
        self.setToolTip("\n".join(tooltip_parts))

    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, checked: bool, *, emit_signal: bool = True) -> None:  # noqa: N802
        target = bool(checked)
        if target and not self.eligible and not self._checked:
            return
        if self._checked != target:
            self._checked = target
            self.check_icon.setChecked(target)
            self._apply_row_visual_state()
            if emit_signal:
                self.toggled.emit(self.recording_id, self._checked)

    def toggle(self) -> None:
        if not self.eligible and not self._checked:
            return
        self.setChecked(not self._checked)

    def text(self) -> str:
        return self.name_label.text()

    def matches_query(self, needle: str) -> bool:
        q = needle.strip().casefold()
        if not q:
            return True
        haystacks = (
            self.display_name.casefold(),
            self.subtitle.casefold(),
            self.name_label.text().casefold(),
        )
        return any(q in h for h in haystacks if h)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle()
        super().mousePressEvent(event)


class RecordingMultiSelectPopup(QFrame):
    """Frameless popup window hosting the recording list card with true transparency."""

    POPUP_MARGIN = 8
    selectionChanged = Signal(tuple)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        with_controls: bool = False,
        row_object_name: str = "aoiSaveRecordingRow",
    ) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("aoiSaveRecordingPopup")
        light_theme = is_analysis_light_widget(parent)
        self.popup_margin = 24 if light_theme else self.POPUP_MARGIN
        self.setProperty("analysisLightTheme", light_theme)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("QFrame#aoiSaveRecordingPopup { background: transparent; border: none; }")
        self.last_hide_time = 0.0
        self._row_object_name = row_object_name
        self._items: tuple[RecordingSelectionItem, ...] = ()
        self._selected_ids: set[str] = set()
        self._rows: list[RecordingItemRow] = []

        # Root layout with padding so the inner card's drop shadow diffuses into transparent area
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(
            self.popup_margin,
            self.popup_margin,
            self.popup_margin,
            self.popup_margin,
        )
        root_layout.setSpacing(0)

        # Inner container card hosting the rounded border, solid background, and drop shadow
        self.card = QFrame(self)
        self.card.setObjectName("aoiRecordingDropdownCard")
        self.card.setProperty("analysisLightTheme", light_theme)
        if light_theme:
            self.card.setStyleSheet(
                "QFrame#aoiRecordingDropdownCard {"
                f" background: {ANALYSIS_LIGHT_CARD};"
                f" border: 1px solid {ANALYSIS_LIGHT_BORDER};"
                " border-radius: 12px; }"
            )
            install_analysis_light_card_shadow(self.card)
        else:
            self.card.setStyleSheet(
                "QFrame#aoiRecordingDropdownCard {"
                " background: #FFFFFF; border: 1px solid #D7E0EA;"
                " border-radius: 8px; }"
            )
            shadow = QGraphicsDropShadowEffect(self.card)
            shadow.setBlurRadius(16)
            shadow.setOffset(0, 4)
            shadow.setColor(QColor(24, 48, 84, 40))
            self.card.setGraphicsEffect(shadow)

        root_layout.addWidget(self.card)

        self.search_edit: QLineEdit | None = None
        self.select_all_btn: QPushButton | None = None
        self.clear_all_btn: QPushButton | None = None
        self.summary_label: QLabel | None = None
        self.scroll_area: QScrollArea | None = None
        self.scroll_content: QWidget | None = None
        self.rows_layout: QVBoxLayout | None = None
        self.empty_label: QLabel | None = None

        if with_controls:
            self._build_checklist_controls(light_theme)

    def _build_checklist_controls(self, light_theme: bool) -> None:
        border_col = ANALYSIS_LIGHT_BORDER if light_theme else "#D7E0EA"
        text_col = ANALYSIS_LIGHT_TEXT if light_theme else "#3D3B35"
        muted_col = ANALYSIS_LIGHT_MUTED if light_theme else "#64748B"
        card_bg = ANALYSIS_LIGHT_CARD if light_theme else "#FFFFFF"

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(8, 8, 8, 8)
        card_layout.setSpacing(6)

        self.search_edit = QLineEdit(self.card)
        self.search_edit.setObjectName("recordingPopupSearchEdit")
        self.search_edit.setPlaceholderText(QCoreApplication.translate("RecordingSelectionItem", "Search recordings..."))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedHeight(28)
        self.search_edit.setStyleSheet(
            f"QLineEdit#recordingPopupSearchEdit {{"
            f" background: {card_bg}; color: {text_col};"
            f" border: 1px solid {border_col}; border-radius: 6px;"
            f" padding: 0 8px; font-size: 12px; }}"
            f"QLineEdit#recordingPopupSearchEdit:focus {{ border-color: #3B82F6; }}"
        )
        self.search_edit.textChanged.connect(self.filter_rows)
        card_layout.addWidget(self.search_edit)

        actions_row = QHBoxLayout()
        actions_row.setContentsMargins(0, 0, 0, 0)
        actions_row.setSpacing(6)

        btn_qss = (
            f"QPushButton#recordingPopupActionBtn {{"
            f" background: #F7F5EF; color: {text_col};"
            f" border: 1px solid {border_col}; border-radius: 5px;"
            f" padding: 0 8px; min-height: 24px; max-height: 24px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton#recordingPopupActionBtn:hover {{"
            f" background: #EAF1FD; color: #2563EB; border-color: #3B82F6; }}"
        )
        self.select_all_btn = QPushButton(QCoreApplication.translate("RecordingSelectionItem", "Select all runnable"), self.card)
        self.select_all_btn.setObjectName("recordingPopupActionBtn")
        self.select_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_all_btn.setStyleSheet(btn_qss)
        self.select_all_btn.clicked.connect(self.select_all_eligible)

        self.clear_all_btn = QPushButton(QCoreApplication.translate("RecordingSelectionItem", "Clear"), self.card)
        self.clear_all_btn.setObjectName("recordingPopupActionBtn")
        self.clear_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_all_btn.setStyleSheet(btn_qss)
        self.clear_all_btn.clicked.connect(self.clear_selection)

        self.summary_label = QLabel(QCoreApplication.translate("RecordingSelectionItem", "0 selected"), self.card)
        self.summary_label.setObjectName("recordingPopupSummaryLabel")
        self.summary_label.setStyleSheet(
            f"background: transparent; color: {muted_col}; font-size: 11px;"
        )

        actions_row.addWidget(self.select_all_btn)
        actions_row.addWidget(self.clear_all_btn)
        actions_row.addStretch(1)
        actions_row.addWidget(self.summary_label)
        card_layout.addLayout(actions_row)

        self.scroll_area = QScrollArea(self.card)
        self.scroll_area.setObjectName("aoiSaveRecordingScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll_area.setStyleSheet(
            "QScrollArea#aoiSaveRecordingScroll { background: transparent; border: none; }"
        )

        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("aoiSaveRecordingScrollContent")
        self.scroll_content.setStyleSheet(
            "QWidget#aoiSaveRecordingScrollContent { background: transparent; }"
        )
        self.rows_layout = QVBoxLayout(self.scroll_content)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(2)

        self.empty_label = QLabel(QCoreApplication.translate("RecordingSelectionItem", "No matching recordings"), self.scroll_content)
        self.empty_label.setObjectName("recordingPopupEmptyLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet(
            f"background: transparent; color: {muted_col}; font-size: 12px; padding: 12px;"
        )
        self.empty_label.hide()
        self.rows_layout.addWidget(self.empty_label)
        self.rows_layout.addStretch(1)

        self.scroll_area.setWidget(self.scroll_content)
        card_layout.addWidget(self.scroll_area, 1)

    @property
    def rows(self) -> tuple[RecordingItemRow, ...]:
        return tuple(self._rows)

    def set_items(
        self,
        items: Sequence[Any],
        selected_ids: Sequence[str] | set[str] = (),
    ) -> None:
        if self.rows_layout is None or self.scroll_content is None:
            self._build_checklist_controls(bool(self.property("analysisLightTheme")))
        assert self.rows_layout is not None and self.scroll_content is not None

        normalized = build_recording_selection_items(items)
        reuse_rows = normalized == self._items and len(self._rows) == len(normalized)
        self._items = normalized
        valid_ids = {item.recording_id for item in normalized}
        self._selected_ids = {str(rid) for rid in selected_ids if str(rid) in valid_ids}

        if reuse_rows:
            # Selection refreshes are frequent while switching recordings. Keep
            # unchanged Qt rows alive to avoid deferred deletion and style work.
            self.set_selected_ids(self._selected_ids)
            if self.search_edit is not None and self.search_edit.text():
                self.filter_rows(self.search_edit.text())
            elif self.empty_label is not None:
                self.empty_label.setVisible(not self._rows)
            return

        for row in self._rows:
            self.rows_layout.removeWidget(row)
            row.deleteLater()
        self._rows.clear()

        # Insert rows before the trailing stretch
        insert_idx = 0
        for item in normalized:
            is_checked = item.recording_id in self._selected_ids
            row = RecordingItemRow(
                item.recording_id,
                item.display_name,
                is_checked,
                self.scroll_content,
                row_object_name=self._row_object_name,
                subtitle=item.subtitle,
                eligible=item.eligible,
                disabled_reason=item.disabled_reason,
            )
            row.toggled.connect(self._on_checklist_row_toggled)
            self._rows.append(row)
            self.rows_layout.insertWidget(insert_idx, row)
            insert_idx += 1

        self._update_summary_label()
        if self.search_edit is not None and self.search_edit.text():
            self.filter_rows(self.search_edit.text())
        else:
            if self.empty_label is not None:
                self.empty_label.setVisible(len(self._rows) == 0)

    set_recordings = set_items

    def _on_checklist_row_toggled(self, recording_id: str, checked: bool) -> None:
        if checked:
            self._selected_ids.add(recording_id)
        else:
            self._selected_ids.discard(recording_id)
        self._update_summary_label()
        self.selectionChanged.emit(self.selected_ids())

    def _update_summary_label(self) -> None:
        if self.summary_label is None:
            return
        eligible_count = sum(1 for item in self._items if item.eligible)
        self.summary_label.setText(QCoreApplication.translate("RecordingSelectionItem", "Selected {selected_ids}/{eligible_count} runnable").format(selected_ids=len(self._selected_ids), eligible_count=eligible_count))

    def selected_ids(self) -> tuple[str, ...]:
        """Return selected recording IDs preserving the project recording order."""
        return tuple(
            item.recording_id
            for item in self._items
            if item.recording_id in self._selected_ids
        )

    def set_selected_ids(
        self,
        selected_ids: Sequence[str] | set[str],
        *,
        emit_signal: bool = False,
    ) -> None:
        valid_ids = {item.recording_id for item in self._items}
        target_ids = {str(rid) for rid in selected_ids if str(rid) in valid_ids}
        self._selected_ids = target_ids
        for row in self._rows:
            checked = row.recording_id in target_ids
            if row._checked == checked:
                continue
            # Update the state directly so programmatic callers can preserve a
            # checked, newly ineligible row; only user interaction is gated.
            row._checked = checked
            row.check_icon.setChecked(checked)
            row._apply_row_visual_state()
        self._update_summary_label()
        if emit_signal:
            self.selectionChanged.emit(self.selected_ids())

    def select_all_eligible(self) -> None:
        """Select all eligible items (including those currently filtered by search)."""
        self._selected_ids = {item.recording_id for item in self._items if item.eligible}
        for row in self._rows:
            row.setChecked(row.eligible, emit_signal=False)
        self._update_summary_label()
        self.selectionChanged.emit(self.selected_ids())

    def clear_selection(self) -> None:
        """Clear all selected items (including those currently filtered by search)."""
        self._selected_ids.clear()
        for row in self._rows:
            row.setChecked(False, emit_signal=False)
        self._update_summary_label()
        self.selectionChanged.emit(self.selected_ids())

    def filter_rows(self, text: str) -> None:
        """Filter visible rows by display name / subtitle without losing checked state."""
        visible_count = 0
        for row in self._rows:
            matched = row.matches_query(text)
            row.setVisible(matched)
            if matched:
                visible_count += 1
        if self.empty_label is not None:
            self.empty_label.setVisible(visible_count == 0)

    def open_anchored(self, anchor_widget: QWidget, *, min_width: int = 280) -> None:
        """Position and show the popup anchored to ``anchor_widget``."""
        light_theme = is_analysis_light_widget(anchor_widget)
        if light_theme != bool(self.property("analysisLightTheme")):
            self.setProperty("analysisLightTheme", light_theme)
            self.card.setProperty("analysisLightTheme", light_theme)

        margin = self.popup_margin
        card_width = max(anchor_widget.width(), min_width)
        row_count = max(1, len(self._rows))
        header_overhead = 78 if self.search_edit is not None else 12
        card_height = min(max(row_count * 32 + header_overhead, 120), 320)
        window_width = card_width + margin * 2
        window_height = card_height + margin * 2

        self.resize(window_width, window_height)

        anchor = anchor_widget.mapToGlobal(QPoint(-margin, anchor_widget.height() + 3 - margin))
        screen = anchor_widget.screen()
        if screen is not None:
            available = screen.availableGeometry()
            x = max(available.left(), min(anchor.x(), available.right() - window_width + 1))
            y = anchor.y()
            if y + window_height > available.bottom() + 1:
                y = max(
                    available.top(),
                    anchor_widget.mapToGlobal(QPoint(-margin, -window_height - 3 + margin)).y(),
                )
            self.move(x, y)
        else:
            self.move(anchor)

        self.show()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.last_hide_time = time.monotonic()
        super().hideEvent(event)


class RecordingMultiSelectDropdown(QPushButton):
    """Dropdown button with chevron and multi-select popup menu."""

    selectionChanged = Signal()

    def __init__(
        self,
        recordings: Sequence[Any] = (),
        selected_ids: set[str] | Sequence[str] = (),
        parent: QWidget | None = None,
        dropdown_object_name: str = "aoiSaveRecordingDropdownBtn",
        row_object_name: str = "aoiSaveRecordingRow",
    ) -> None:
        super().__init__(parent)
        self.setObjectName(dropdown_object_name)
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._row_object_name = row_object_name
        self._recordings = tuple(recordings)
        self._selected_ids = {str(rid) for rid in selected_ids}
        self._rows: list[RecordingItemRow] = []

        self._popup = RecordingMultiSelectPopup(self)

        card_layout = QVBoxLayout(self._popup.card)
        card_layout.setContentsMargins(4, 4, 4, 4)
        card_layout.setSpacing(2)

        scroll = QScrollArea(self._popup.card)
        scroll.setObjectName("aoiSaveRecordingScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._scroll_content = QWidget()
        self._scroll_content.setObjectName("aoiSaveRecordingScrollContent")
        self._content_layout = QVBoxLayout(self._scroll_content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(2)
        self._content_layout.addStretch()

        scroll.setWidget(self._scroll_content)
        card_layout.addWidget(scroll)

        self.clicked.connect(self._toggle_popup)
        self.set_recordings(self._recordings, self._selected_ids)

    def set_recordings(
        self,
        recordings: Sequence[Any],
        selected_ids: set[str] | Sequence[str] | None = None,
    ) -> None:
        self._recordings = tuple(recordings)
        normalized_items = build_recording_selection_items(self._recordings)
        if selected_ids is None:
            self._selected_ids = {
                item.recording_id for item in normalized_items if item.eligible
            }
        else:
            self._selected_ids = {str(rid) for rid in selected_ids}

        for row in self._rows:
            self._content_layout.removeWidget(row)
            row.deleteLater()
        self._rows.clear()

        for idx, item in enumerate(normalized_items):
            is_checked = item.recording_id in self._selected_ids
            row = RecordingItemRow(
                item.recording_id,
                item.display_name,
                is_checked,
                self._scroll_content,
                row_object_name=self._row_object_name,
                subtitle=item.subtitle,
                eligible=item.eligible,
                disabled_reason=item.disabled_reason,
            )
            row.toggled.connect(self._on_row_toggled)
            self._rows.append(row)
            self._content_layout.insertWidget(idx, row)

        self._update_button_text()

    def _update_button_text(self) -> None:
        total = len(self._recordings)
        selected_count = len(self._selected_ids)
        self.setText(QCoreApplication.translate("RecordingSelectionItem", "Selected {selected_count}/{total} recordings").format(selected_count=selected_count, total=total))

    def _on_row_toggled(self, recording_id: str, checked: bool) -> None:
        if checked:
            self._selected_ids.add(recording_id)
        else:
            self._selected_ids.discard(recording_id)
        self._update_button_text()
        self.selectionChanged.emit()

    def _toggle_popup(self) -> None:
        if time.monotonic() - self._popup.last_hide_time < 0.15:
            return
        if self._popup.isVisible():
            self._popup.hide()
            return

        margin = self._popup.popup_margin
        card_width = max(self.width(), 260)
        card_height = min(max(len(self._rows) * 32 + 12, 48), 240)
        window_width = card_width + margin * 2
        window_height = card_height + margin * 2

        self._popup.resize(window_width, window_height)

        # Align inner card directly with the button geometry
        anchor = self.mapToGlobal(QPoint(-margin, self.height() + 3 - margin))
        screen = self.screen()
        if screen is not None:
            available = screen.availableGeometry()
            x = max(available.left(), min(anchor.x(), available.right() - window_width + 1))
            y = anchor.y()
            if y + window_height > available.bottom() + 1:
                y = max(available.top(), self.mapToGlobal(QPoint(-margin, -window_height - 3 + margin)).y())
            self._popup.move(x, y)
        else:
            self._popup.move(anchor)

        self._popup.show()

    def selected_ids(self) -> tuple[str, ...]:
        return tuple(row.recording_id for row in self._rows if row.isChecked())

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = ANALYSIS_LIGHT_MUTED if is_analysis_light_widget(self) else "#64748B"
        painter.setPen(QPen(QColor(color), 1.5))
        x = self.width() - 17
        y = self.height() // 2 - 2
        painter.drawLine(x, y, x + 4, y + 4)
        painter.drawLine(x + 4, y + 4, x + 8, y)
