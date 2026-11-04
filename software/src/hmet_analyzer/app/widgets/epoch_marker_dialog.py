"""Marker-driven Epoch segmentation dialog (three-step workflow).

Step 1 — marker source: recording/source identity, discovered candidates,
         file import, manual add/edit/delete and the marker table.
Step 2 — rules: START/END/IGNORE codes plus one Factor–Level per pair rule;
         project rules are reusable per design revision.
Step 3 — preview & save: candidate intervals, per-row seek, diagnostics and
         one atomic batch commit into the existing Epoch V2 draft flow.

The dialog never touches marker files or the V01 engine directly: every
operation goes through the bound EpochLabelingController, and every state
update arrives through the controller's marker signals.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


_MARKER_STEPS = ("1 标记来源", "2 定义含义", "3 预览与保存")


class EpochMarkerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget,
        *,
        controller,
        design,
        current_frame_provider: Callable[[], int],
        draft_active_provider: Callable[[], bool],
        generation_token: str,
        target_recording_ids: Sequence[str] = (),
    ) -> None:
        super().__init__(parent)
        self._target_recording_ids = tuple(
            dict.fromkeys(str(rid).strip() for rid in (target_recording_ids or ()) if str(rid).strip())
        )
        if len(self._target_recording_ids) > 1:
            self.setWindowTitle(f"按标记生成区间（{len(self._target_recording_ids)} 条录制）")
        else:
            self.setWindowTitle("按标记生成区间")
        self.setModal(False)
        self.setObjectName("epochMarkerDialog")
        self.setMinimumSize(760, 560)
        self._controller = controller
        self._design = design
        self._current_frame_provider = current_frame_provider
        self._draft_active_provider = draft_active_provider
        self._generation_token = str(generation_token)
        self._preview = None
        self._markers = None
        self._rules = None
        self._candidates = ()

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(8)

        context = QLabel(self._context_text(), objectName="epochMarkerContext")
        context.setWordWrap(True)
        root.addWidget(context)
        self._context_label = context

        step_row = QHBoxLayout()
        step_row.setSpacing(8)
        self._step_buttons = []
        for index, label in enumerate(_MARKER_STEPS):
            button = QPushButton(label, objectName="epochMarkerStepButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, step=index: self._show_step(step))
            step_row.addWidget(button, 0)
            self._step_buttons.append(button)
        step_row.addStretch(1)
        root.addLayout(step_row)

        self._stack = QStackedWidget(objectName="epochMarkerStack")
        self._stack.addWidget(self._build_source_page())
        self._stack.addWidget(self._build_rules_page())
        self._stack.addWidget(self._build_preview_page())
        root.addWidget(self._stack, 1)

        footer = QHBoxLayout()
        self._status_label = QLabel("正在加载标记…", objectName="epochMarkerStatus")
        footer.addWidget(self._status_label, 1)
        self._close_button = QPushButton("关闭", objectName="epochMarkerSecondaryButton")
        self._close_button.clicked.connect(self.reject)
        footer.addWidget(self._close_button, 0)
        root.addLayout(footer)

        self._show_step(0)

    # ------------------------------------------------------------------
    # Context helpers
    # ------------------------------------------------------------------
    def _context_text(self) -> str:
        if len(self._target_recording_ids) > 1:
            return f"批量模式：为 {len(self._target_recording_ids)} 条录制生成 Epoch 区间"
        design_name = "未定义实验设计"
        revision = ""
        if self._design is not None:
            design_name = "实验设计已加载"
            revision = str(getattr(self._design, "design_revision_id", "") or "")
        return f"{design_name} · generation {self._generation_token} · {revision}".strip(" ·")

    def design_revision_id(self) -> str:
        return str(getattr(self._design, "design_revision_id", "") or "")

    # ------------------------------------------------------------------
    # Step 1 — marker source
    # ------------------------------------------------------------------
    def _build_source_page(self) -> QWidget:
        page = QWidget(objectName="epochMarkerSourcePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        actions = QHBoxLayout()
        self._import_button = QPushButton("载入标记文件…", objectName="epochMarkerPrimaryButton")
        self._import_button.setToolTip("解析外部 CSV/JSON 标记文件并生成新的不可变标记 revision")
        self._import_button.clicked.connect(self._import_marker_file)
        actions.addWidget(self._import_button)
        self._discover_button = QPushButton("扫描候选", objectName="epochMarkerSecondaryButton")
        self._discover_button.setToolTip("检查当前 recording source 目录中的候选标记文件")
        self._discover_button.clicked.connect(self._controller.discover_marker_candidates)
        actions.addWidget(self._discover_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self._candidate_list = QListWidget(objectName="epochMarkerCandidateList")
        self._candidate_list.setMaximumHeight(64)
        self._candidate_list.setToolTip("仅列出候选文件；文件名本身不代表语义，需经表头校验")
        layout.addWidget(self._candidate_list)

        add_row = QHBoxLayout()
        add_row.addWidget(QLabel("标记 Code", objectName="epochMarkerMuted"), 0)
        self._code_edit = QLineEdit(objectName="epochMarkerCodeEdit")
        self._code_edit.setPlaceholderText("例如 START_TRIAL_1")
        add_row.addWidget(self._code_edit, 1)
        add_row.addWidget(QLabel("帧", objectName="epochMarkerMuted"), 0)
        self._manual_frame_spin = QSpinBox(objectName="epochMarkerFrameSpin")
        self._manual_frame_spin.setRange(0, 0)
        add_row.addWidget(self._manual_frame_spin, 0)
        self._add_marker_button = QPushButton("在当前帧添加", objectName="epochMarkerSecondaryButton")
        self._add_marker_button.clicked.connect(self._add_manual_marker)
        add_row.addWidget(self._add_marker_button, 0)
        layout.addLayout(add_row)

        self._marker_table = QTableWidget(0, 5, objectName="epochMarkerTable")
        self._marker_table.setHorizontalHeaderLabels(("Code", "帧", "来源", "pair_key", "备注"))
        self._marker_table.verticalHeader().setVisible(False)
        self._marker_table.horizontalHeader().setStretchLastSection(True)
        self._marker_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._marker_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self._marker_table, 1)

        edit_row = QHBoxLayout()
        self._edit_frame_spin = QSpinBox(objectName="epochMarkerEditFrameSpin")
        self._edit_frame_spin.setRange(0, 0)
        self._edit_frame_spin.setToolTip("将选中标记移动到该帧（生成新的标记 revision）")
        self._edit_code_edit = QLineEdit(objectName="epochMarkerEditCodeEdit")
        self._edit_code_edit.setPlaceholderText("修改 Code（可选）")
        edit_row.addWidget(QLabel("编辑帧", objectName="epochMarkerMuted"), 0)
        edit_row.addWidget(self._edit_frame_spin, 0)
        edit_row.addWidget(self._edit_code_edit, 1)
        self._update_button = QPushButton("应用修改", objectName="epochMarkerSecondaryButton")
        self._update_button.clicked.connect(self._update_selected_marker)
        edit_row.addWidget(self._update_button, 0)
        self._delete_button = QPushButton("删除标记", objectName="epochMarkerSecondaryButton")
        self._delete_button.clicked.connect(self._delete_selected_marker)
        edit_row.addWidget(self._delete_button, 0)
        layout.addLayout(edit_row)
        return page

    # ------------------------------------------------------------------
    # Step 2 — rules
    # ------------------------------------------------------------------
    def _build_rules_page(self) -> QWidget:
        page = QWidget(objectName="epochMarkerRulesPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        hint = QLabel(
            "每个配对规则选择一个 START code、一个 END code 和一个 Factor–Level 条件。"
            "START 帧包含，END 帧排除（向后对齐到下一个帧起点）。",
            objectName="epochMarkerHint",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._rules_table = QTableWidget(0, 5, objectName="epochMarkerRulesTable")
        self._rules_table.setHorizontalHeaderLabels(("START", "END", "Factor", "Level", ""))
        self._rules_table.verticalHeader().setVisible(False)
        self._rules_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self._rules_table, 1)

        controls = QGridLayout()
        controls.setHorizontalSpacing(8)
        controls.setVerticalSpacing(6)
        controls.addWidget(QLabel("START code", objectName="epochMarkerMuted"), 0, 0)
        self._rule_start_edit = QLineEdit(objectName="epochMarkerRuleStart")
        controls.addWidget(self._rule_start_edit, 0, 1)
        controls.addWidget(QLabel("END code", objectName="epochMarkerMuted"), 0, 2)
        self._rule_end_edit = QLineEdit(objectName="epochMarkerRuleEnd")
        controls.addWidget(self._rule_end_edit, 0, 3)
        controls.addWidget(QLabel("条件 Factor", objectName="epochMarkerMuted"), 1, 0)
        self._rule_factor_combo = QComboBox(objectName="epochMarkerRuleFactor")
        controls.addWidget(self._rule_factor_combo, 1, 1)
        controls.addWidget(QLabel("Level", objectName="epochMarkerMuted"), 1, 2)
        self._rule_level_combo = QComboBox(objectName="epochMarkerRuleLevel")
        controls.addWidget(self._rule_level_combo, 1, 3)
        controls.addWidget(QLabel("忽略 codes（逗号分隔）", objectName="epochMarkerMuted"), 2, 0)
        self._ignore_edit = QLineEdit(objectName="epochMarkerIgnoreCodes")
        self._ignore_edit.setPlaceholderText("例如 REST,BREAK")
        controls.addWidget(self._ignore_edit, 2, 1, 1, 3)
        layout.addLayout(controls)

        rule_actions = QHBoxLayout()
        self._add_rule_button = QPushButton("添加规则", objectName="epochMarkerSecondaryButton")
        self._add_rule_button.clicked.connect(self._add_rule_row)
        rule_actions.addWidget(self._add_rule_button)
        self._remove_rule_button = QPushButton("删除选中规则", objectName="epochMarkerSecondaryButton")
        self._remove_rule_button.clicked.connect(self._remove_selected_rule)
        rule_actions.addWidget(self._remove_rule_button)
        rule_actions.addStretch(1)
        self._save_rules_button = QPushButton("保存规则", objectName="epochMarkerPrimaryButton")
        self._save_rules_button.setToolTip("规则按设计 revision 保存，项目内可复用")
        self._save_rules_button.clicked.connect(self._save_rules)
        rule_actions.addWidget(self._save_rules_button)
        layout.addLayout(rule_actions)
        self._sync_factor_combo()
        return page

    # ------------------------------------------------------------------
    # Step 3 — preview & save
    # ------------------------------------------------------------------
    def _build_preview_page(self) -> QWidget:
        page = QWidget(objectName="epochMarkerPreviewPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("提交模式", objectName="epochMarkerMuted"), 0)
        self._mode_combo = QComboBox(objectName="epochMarkerModeCombo")
        self._mode_combo.addItem("追加不重叠区间", "APPEND_NON_OVERLAPPING")
        self._mode_combo.addItem("替换指定生成批次", "REPLACE_GENERATED_BATCH")
        self._mode_combo.setToolTip("替换模式只覆盖仍属于该生成批次且未被手工修改的区间")
        mode_row.addWidget(self._mode_combo, 1)
        self._preview_button = QPushButton("生成预览", objectName="epochMarkerPrimaryButton")
        self._preview_button.clicked.connect(self._run_preview)
        mode_row.addWidget(self._preview_button, 0)
        layout.addLayout(mode_row)

        self._preview_table = QTableWidget(0, 6, objectName="epochMarkerPreviewTable")
        self._preview_table.setHorizontalHeaderLabels(
            ("起始帧", "结束帧", "条件", "开始标记", "结束标记", "对齐残差 (ms)"),
        )
        self._preview_table.verticalHeader().setVisible(False)
        self._preview_table.horizontalHeader().setStretchLastSection(True)
        self._preview_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self._preview_table, 1)

        self._diagnostics_label = QLabel("", objectName="epochMarkerDiagnostics")
        self._diagnostics_label.setWordWrap(True)
        layout.addWidget(self._diagnostics_label)

        commit_row = QHBoxLayout()
        self._counts_label = QLabel("—", objectName="epochMarkerCounts")
        commit_row.addWidget(self._counts_label, 1)
        self._commit_button = QPushButton("保存生成区间", objectName="epochMarkerPrimaryButton")
        self._commit_button.setEnabled(False)
        self._commit_button.setToolTip("一次原子提交为一个可继续手工修订的 Epoch 草稿 revision")
        self._commit_button.clicked.connect(self._commit)
        commit_row.addWidget(self._commit_button, 0)
        layout.addLayout(commit_row)
        return page

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def _show_step(self, step: int) -> None:
        self._stack.setCurrentIndex(step)
        for index, button in enumerate(self._step_buttons):
            button.setChecked(index == step)

    # ------------------------------------------------------------------
    # Controller bindings (slots for controller signals)
    # ------------------------------------------------------------------
    def set_markers(self, revision) -> None:
        self._markers = revision
        availability = str(getattr(revision, "availability", "ABSENT"))
        count = int(getattr(revision, "row_count", 0) or 0)
        if availability == "ABSENT":
            self._status_label.setText("未发现标记文件（可载入文件或手工添加）")
        elif availability == "EMPTY":
            self._status_label.setText("标记文件为空（合法空表）")
        elif availability == "INVALID":
            self._status_label.setText("标记文件不可用；查看诊断后可重新载入")
        elif availability == "PARTIAL":
            self._status_label.setText(f"标记部分可用（{count} 行有效，存在错误行）")
        else:
            self._status_label.setText(f"{count} 个标记 / 规则未配置" if not self._rules else f"{count} 个标记")
        rows = tuple(getattr(revision, "markers", ()) or ())
        self._marker_table.setRowCount(0)
        max_frame = 0
        for marker in rows:
            if getattr(marker, "tombstone", False):
                continue
            row = self._marker_table.rowCount()
            self._marker_table.insertRow(row)
            frame = getattr(marker, "frame_idx", None)
            frame_text = "—" if frame is None else str(int(frame))
            values = (
                str(getattr(marker, "marker_code", "")),
                frame_text,
                str(getattr(marker, "origin", "")),
                str(getattr(marker, "pair_key", "") or "—"),
                str(getattr(marker, "note", "") or ""),
            )
            for column, value in enumerate(values):
                self._marker_table.setItem(row, column, QTableWidgetItem(value))
            if frame is not None:
                max_frame = max(max_frame, int(frame))
        for spin in (self._manual_frame_spin, self._edit_frame_spin):
            spin.setRange(0, max(0, self._total_frames() - 1))
        self._sync_rule_availability()

    def set_candidates(self, candidates) -> None:
        self._candidates = tuple(candidates)
        self._candidate_list.clear()
        for candidate in self._candidates:
            item = QListWidgetItem(
                f"{getattr(candidate, 'file_name', '?')} · {int(getattr(candidate, 'size_bytes', 0))} bytes"
            )
            item.setToolTip(str(getattr(candidate, "relative_path", "")))
            self._candidate_list.addItem(item)

    def set_rules(self, rule_set) -> None:
        self._rules = rule_set
        self._rules_table.setRowCount(0)
        if rule_set is None:
            self._sync_rule_availability()
            return
        for rule in tuple(getattr(rule_set, "rules", ()) or ()):
            row = self._rules_table.rowCount()
            self._rules_table.insertRow(row)
            values = (
                str(getattr(rule, "start_code", "")),
                str(getattr(rule, "end_code", "")),
                str(getattr(rule, "factor_id", "")),
                str(getattr(rule, "level_id", "")),
            )
            for column, value in enumerate(values):
                self._rules_table.setItem(row, column, QTableWidgetItem(value))
        ignore = tuple(getattr(rule_set, "ignore_codes", ()) or ())
        self._ignore_edit.setText(",".join(ignore))
        self._sync_rule_availability()

    def set_preview(self, preview) -> None:
        self._preview = preview
        self._preview_table.setRowCount(0)
        candidates = tuple(getattr(preview, "candidates", ()) or ())
        for candidate in candidates:
            row = self._preview_table.rowCount()
            self._preview_table.insertRow(row)
            residual_start = getattr(candidate, "start_residual_us", None)
            residual_end = getattr(candidate, "end_residual_us", None)
            residual_parts = []
            if residual_start is not None:
                residual_parts.append(f"s{residual_start / 1000.0:+.1f}")
            if residual_end is not None:
                residual_parts.append(f"e{residual_end / 1000.0:+.1f}")
            values = (
                str(int(getattr(candidate, "start_frame_idx", 0))),
                str(int(getattr(candidate, "end_frame_idx", 0))),
                f"{getattr(candidate, 'factor_id', '')}={getattr(candidate, 'level_id', '')}",
                str(getattr(candidate, "start_marker_id", "")),
                str(getattr(candidate, "end_marker_id", "") or "—"),
                " ".join(residual_parts) or "—",
            )
            for column, value in enumerate(values):
                self._preview_table.setItem(row, column, QTableWidgetItem(value))
        errors = tuple(getattr(preview, "errors", ()) or ())
        warnings = tuple(getattr(preview, "warnings", ()) or [])
        diagnostic_parts = [f"⚠ {item.message}" for item in errors] + [f"ℹ {item.message}" for item in warnings[:4]]
        self._diagnostics_label.setText("\n".join(diagnostic_parts[:8]))
        submittable = bool(getattr(preview, "submittable", False)) and not self._draft_active_provider()
        self._commit_button.setEnabled(submittable)
        if not submittable and self._draft_active_provider():
            self._counts_label.setText("存在未保存的手工区间草稿；先保存或取消草稿")
        else:
            self._counts_label.setText(
                f"{len(candidates)} 个候选区间 · 已有 {int(getattr(preview, 'existing_section_count', 0))} 个区间 · "
                f"重叠 {int(getattr(preview, 'overlapping_existing_count', 0))}"
            )

    def set_error(self, error) -> None:
        message = str(getattr(error, "message", error))
        self._status_label.setText(message)
        if getattr(self._controller, "_shutting_down", False):
            return
        QMessageBox.warning(self, "标记操作失败", message)

    def set_saved(self, receipt) -> None:
        created = bool(getattr(receipt, "created_revision", False))
        if created:
            added = int(getattr(receipt, "added_section_count", 0))
            kept = int(getattr(receipt, "kept_section_count", 0))
            replaced = int(getattr(receipt, "replaced_section_count", 0))
            message = f"已生成 {added} 个区间（保留 {kept}，替换 {replaced}）"
        else:
            message = "相同输入此前已生成；未重复创建区间"
        self._status_label.setText(message)
        self._show_step(2)

    # ------------------------------------------------------------------
    # Internal actions
    # ------------------------------------------------------------------
    def _total_frames(self) -> int:
        return max(0, int(self._manual_frame_spin.maximum()))

    def _sync_rule_availability(self) -> None:
        has_rules = self._rules is not None and bool(tuple(getattr(self._rules, "rules", ()) or ()))
        marker_count = int(getattr(self._markers, "row_count", 0) or 0)
        if self._status_label is not None and self._markers is not None:
            availability = str(getattr(self._markers, "availability", "ABSENT"))
            if availability in {"READY", "PARTIAL"}:
                self._status_label.setText(
                    f"{marker_count} 个标记 / {'规则已配置' if has_rules else '未配置规则'}"
                )

    def _import_marker_file(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self, "选择实验标记文件", "", "Marker Files (*.csv *.json);;All Files (*)",
        )
        if not path:
            return
        self._controller.import_marker_file(path)

    def _add_manual_marker(self) -> None:
        code = self._code_edit.text().strip()
        if not code:
            self._status_label.setText("请输入标记 Code")
            return
        self._controller.add_manual_marker(code, int(self._manual_frame_spin.value()))

    def _selected_marker_row(self) -> Optional[int]:
        rows = self._marker_table.selectionModel().selectedRows() if self._marker_table.selectionModel() else []
        return rows[0].row() if rows else None

    def _update_selected_marker(self) -> None:
        row = self._selected_marker_row()
        if row is None or self._markers is None:
            return
        marker = self._live_markers()[row] if row < len(self._live_markers()) else None
        if marker is None:
            return
        frame = int(self._edit_frame_spin.value()) if self._edit_frame_spin.value() != int(
            getattr(marker, "frame_idx", 0) or 0
        ) else None
        code = self._edit_code_edit.text().strip() or None
        self._controller.update_manual_marker(
            str(getattr(marker, "marker_id", "")), marker_code=code, frame_idx=frame,
        )

    def _delete_selected_marker(self) -> None:
        row = self._selected_marker_row()
        if row is None:
            return
        markers = self._live_markers()
        if row >= len(markers):
            return
        self._controller.delete_manual_marker(str(getattr(markers[row], "marker_id", "")))

    def _live_markers(self) -> tuple:
        return tuple(
            marker
            for marker in tuple(getattr(self._markers, "markers", ()) or ())
            if not getattr(marker, "tombstone", False)
        )

    def _sync_factor_combo(self) -> None:
        self._rule_factor_combo.blockSignals(True)
        self._rule_factor_combo.clear()
        self._rule_level_combo.clear()
        if self._design is None:
            self._rule_factor_combo.blockSignals(False)
            return
        for factor in tuple(getattr(self._design, "factors", ()) or ()):
            if not getattr(factor, "active", True):
                continue
            self._rule_factor_combo.addItem(str(getattr(factor, "display_name", "")), str(getattr(factor, "factor_id", "")))
        self._rule_factor_combo.blockSignals(False)
        if self._rule_factor_combo.count():
            self._on_rule_factor_changed()

    def on_design_changed(self, design) -> None:
        self._design = design
        self._context_label.setText(self._context_text())
        self._sync_factor_combo()

    def _on_rule_factor_changed(self, *_args) -> None:
        factor_id = self._rule_factor_combo.currentData()
        self._rule_level_combo.clear()
        if self._design is None:
            return
        for factor in tuple(getattr(self._design, "factors", ()) or ()):
            if str(getattr(factor, "factor_id", "")) != str(factor_id):
                continue
            for level in tuple(getattr(factor, "levels", ()) or ()):
                if getattr(level, "active", True):
                    self._rule_level_combo.addItem(
                        str(getattr(level, "display_name", "")), str(getattr(level, "level_id", "")),
                    )
            break

    def _add_rule_row(self) -> None:
        start = self._rule_start_edit.text().strip()
        end = self._rule_end_edit.text().strip()
        factor_id = self._rule_factor_combo.currentData()
        level_id = self._rule_level_combo.currentData()
        if not start or not end or not factor_id or not level_id:
            self._status_label.setText("规则需要 START code、END code 和 Factor–Level")
            return
        row = self._rules_table.rowCount()
        self._rules_table.insertRow(row)
        for column, value in enumerate((start, end, str(factor_id), str(level_id))):
            self._rules_table.setItem(row, column, QTableWidgetItem(value))
        self._rule_start_edit.clear()
        self._rule_end_edit.clear()

    def _remove_selected_rule(self) -> None:
        rows = self._rules_table.selectionModel().selectedRows() if self._rules_table.selectionModel() else []
        if not rows:
            return
        self._rules_table.removeRow(rows[0].row())

    def _rule_rows(self) -> tuple[dict[str, str], ...]:
        rules = []
        for row in range(self._rules_table.rowCount()):
            def item(column: int, *, row_index: int = row) -> str:
                cell = self._rules_table.item(row_index, column)
                return cell.text() if cell else ""
            rules.append({
                "rule_id": f"rule_{row + 1}",
                "start_code": item(0),
                "end_code": item(1),
                "pair_group": "default",
                "factor_id": item(2),
                "level_id": item(3),
            })
        return tuple(rules)

    def _save_rules(self) -> None:
        design_id = self.design_revision_id()
        if not design_id:
            self._status_label.setText("先在实验设计中定义因子与水平")
            return
        rules = self._rule_rows()
        if not rules:
            self._status_label.setText("至少添加一条 START/END 规则")
            return
        ignore = tuple(code.strip() for code in self._ignore_edit.text().split(",") if code.strip())
        self._controller.save_marker_rules(design_id, rules, ignore)

    def _run_preview(self) -> None:
        design_id = self.design_revision_id()
        if not design_id:
            self._status_label.setText("先在实验设计中定义因子与水平")
            return
        rule_revision = str(getattr(self._rules, "rule_revision_id", "")) if self._rules else ""
        marker_revision = str(getattr(self._markers, "marker_revision_id", "")) if self._markers else ""
        self._controller.preview_segmentation(
            design_id,
            marker_revision_id=marker_revision or None,
            rule_revision_id=rule_revision or None,
            segmentation_mode=str(self._mode_combo.currentData() or "APPEND_NON_OVERLAPPING"),
        )

    def _commit(self) -> None:
        if self._preview is None:
            return
        design_id = self.design_revision_id()
        rule_revision = str(getattr(self._rules, "rule_revision_id", "")) if self._rules else ""
        marker_revision = str(getattr(self._markers, "marker_revision_id", "")) if self._markers else ""
        if len(self._target_recording_ids) > 1 and hasattr(self._controller, "commit_batch_segmentation"):
            confirm = QMessageBox.question(
                self,
                "批量保存生成区间",
                f"将为选中的 {len(self._target_recording_ids)} 条录制依次生成 Epoch 区间并创建草稿 revision。继续？",
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
            self._controller.commit_batch_segmentation(
                target_recording_ids=self._target_recording_ids,
                design_revision_id=design_id,
                rule_revision_id=rule_revision or None,
                segmentation_mode=str(self._mode_combo.currentData() or "APPEND_NON_OVERLAPPING"),
            )
            return

        confirm = QMessageBox.question(
            self,
            "保存生成区间",
            f"将按预览生成 {self._preview_table.rowCount()} 个区间并创建新的 Epoch 草稿 revision。继续？",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self._controller.commit_segmentation(
            design_id,
            str(getattr(self._preview, "signature_sha256", "")),
            preview_id=str(getattr(self._preview, "preview_id", "")),
            marker_revision_id=marker_revision or None,
            rule_revision_id=rule_revision or None,
            segmentation_mode=str(self._mode_combo.currentData() or "APPEND_NON_OVERLAPPING"),
        )
