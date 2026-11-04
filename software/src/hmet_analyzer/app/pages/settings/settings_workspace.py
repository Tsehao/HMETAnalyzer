"""Settings workspace: left category navigation + per-category setting cards.

Reconstruction plan steps 8-9.  Every visible control is bound to a real
consumer through :class:`~hmet_analyzer.app.controllers.settings_controller.SettingsController`
and the persisted application preferences; a control without a consumer
stays out of the UI (plan 搂1).  The workspace owns no persistence logic of
its own — the controller owns the CLEAN/DIRTY draft contract and the
``AppSettingsService`` owns validation + storage.

Removed with this rebuild: the right-side settings tab rail (the workspace
renders its own left navigation), the data-management placeholder page, and
the static device-adapter table.  Hardware information comes from the
read-only probing service; VRAM budget editing stays out of the UI until
its plan gate (real 4 GB validation) is passed.
"""

from __future__ import annotations

import threading
from pathlib import Path

from typing import Any
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.controllers.settings_controller import (
    _DISCOVERY_PROBE_TASK_ID,
    _HARDWARE_PROBE_TASK_ID,
    PREFERENCE_GROUPS,
    SettingsController,
)
from hmet_analyzer.app.i18n import LanguageManager, translate
from hmet_analyzer.application.dto.app_preferences import (
    SYNC_RANSAC_THRESHOLD_NORM_MAX,
    SYNC_RANSAC_THRESHOLD_NORM_MIN,
)
from hmet_analyzer.infrastructure.ffmpeg.video_decoder import (
    VideoDecodeMode,
    VideoDecodeStatusStore,
    VideoDecoderConfig,
)

_CATEGORIES = (
    # (page_index, group_key, English source title, English source subtitle)
    (0, "general", "Paths & Language", "Default locations and interface language"),
    (1, "video", "Video & Decoding", "Decoder preference and external-video discovery"),
    (2, "sync", "Sync Defaults", "Defaults applied to new sync runs"),
    (3, "aoi", "AOI Defaults", "Defaults applied to new AOI Mapping runs"),
    (4, "resources", "Resources & VRAM", "Automatic GPU memory policy (read-only)"),
    (5, "hardware", "Hardware & Runtime", "System hardware and application capability"),
    (6, "model_import", "Models & Weights", "Local model checkpoints: import, verify, and link"),
)

_GROUP_OF_PAGE = {page_index: group for page_index, group, _t, _s in _CATEGORIES}


class SettingsWorkspace(QWidget):
    """Left-navigated settings surface wired to the SettingsController."""

    def __init__(
        self,
        language_manager: LanguageManager,
        parent: QWidget | None = None,
        *,
        controller: SettingsController,
        video_decode_config: VideoDecoderConfig | None = None,
        video_decode_status: VideoDecodeStatusStore | None = None,
        video_decode_mode_changed=None,
        hardware_probe=None,
        open_path_callback=None,
        video_decode_backend_label: str = "",
        engine_storage_path: str = "",
        model_import_catalog_loader=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsWorkspace")
        self._language_manager = language_manager
        self.controller = controller
        self.engine_storage_path = engine_storage_path
        self._video_decode_config = video_decode_config
        self._video_decode_status = video_decode_status
        self._video_decode_mode_changed = video_decode_mode_changed
        self._hardware_probe = hardware_probe
        self._open_path_callback = open_path_callback
        self._video_decode_backend_label = video_decode_backend_label
        # Settings "model import" page: catalog loader injected by bootstrap
        # (V01 adapter); tests inject a fake catalog.  Loading must never
        # break the settings workspace when assets are not provisioned.
        self._model_import_catalog_loader = model_import_catalog_loader
        self._model_import_catalog: list = []
        self._model_import_seen_keys: set[str] = set()
        self.engine_storage_path = ""
        self._probing = False
        self._probing_dry_run = False
        self._hardware_snapshot = None
        self.back_btn = QPushButton(translate("Back", self._language_manager.language))
        self.back_btn.setObjectName("settingsBackButton")
        # Click wiring stays in bootstrap (router.return_from_settings),
        # preserving the documented "back to the previous route" contract.
        self._build_ui()
        self._connect_controller()
        self._load_from_controller()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # -- left category navigation -----------------------------------
        nav_host = QFrame()
        nav_host.setObjectName("settingsNavHost")
        nav_host.setFixedWidth(232)
        nav_layout = QVBoxLayout(nav_host)
        nav_layout.setContentsMargins(12, 14, 12, 14)
        nav_layout.setSpacing(8)
        # Click wiring stays in bootstrap (router.return_from_settings),
        # preserving the documented "back to the previous route" contract.
        nav_layout.addWidget(self.back_btn)
        self.nav_list = QListWidget()
        self.nav_list.setObjectName("settingsNavList")
        self.nav_list.setIconSize(self.nav_list.iconSize())
        self.nav_list.currentRowChanged.connect(self._on_nav_changed)
        nav_layout.addWidget(self.nav_list, 1)
        root.addWidget(nav_host)

        for _index, _group, title, _subtitle in _CATEGORIES:
            self.nav_list.addItem(translate(title, self._language_manager.language))
        # The initial row selection happens at the end of _build_ui, after
        # self.stack exists (currentRowChanged reads the stack).

        # -- right content column ---------------------------------------
        content = QWidget()
        content.setObjectName("settingsContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(24, 20, 24, 16)
        content_layout.setSpacing(12)

        self.page_title = QLabel()
        self.page_title.setObjectName("settingsPageTitle")
        self.page_subtitle = QLabel()
        self.page_subtitle.setObjectName("settingsPageSubtitle")
        content_layout.addWidget(self.page_title)
        content_layout.addWidget(self.page_subtitle)
        content_layout.addSpacing(4)

        self.stack = QStackedWidget()
        content_layout.addWidget(self.stack, 1)
        self._pages: dict[int, QWidget] = {}
        for page_index, _group, _title, _subtitle in _CATEGORIES:
            page = self._build_page(page_index)
            self._pages[page_index] = page
            self.stack.addWidget(page)

        # validation + action bar
        self.validation_label = QLabel()
        self.validation_label.setObjectName("settingsValidationLabel")
        self.validation_label.setWordWrap(True)
        self.validation_label.hide()
        content_layout.addWidget(self.validation_label)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.reset_group_btn = QPushButton(translate("Restore defaults", self._language_manager.language))
        self.reset_group_btn.setObjectName("settingsResetGroupButton")
        self.reset_group_btn.clicked.connect(self._on_reset_group)
        self.discard_btn = QPushButton(translate("Discard changes", self._language_manager.language))
        self.discard_btn.setObjectName("settingsDiscardButton")
        self.discard_btn.clicked.connect(self.controller.discard)
        self.apply_btn = QPushButton(translate("Apply settings", self._language_manager.language))
        self.apply_btn.setObjectName("settingsApplyButton")
        self.apply_btn.setDefault(True)
        self.apply_btn.clicked.connect(self._on_apply)
        actions.addWidget(self.reset_group_btn)
        actions.addStretch(1)
        actions.addWidget(self.discard_btn)
        actions.addWidget(self.apply_btn)
        content_layout.addLayout(actions)
        root.addWidget(content, 1)
        # Safe now: self.stack and the page titles exist.
        self.nav_list.setCurrentRow(0)

    # -- page builders ---------------------------------------------------
    def _card(self, title: str) -> tuple[QFrame, QGridLayout]:
        card = QFrame()
        card.setObjectName("settingsCard")
        layout = QGridLayout(card)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(8)
        header = QLabel(translate(title, self._language_manager.language))
        header.setObjectName("settingsCardTitle")
        layout.addWidget(header, 0, 0, 1, 3)
        return card, layout

    @staticmethod
    def _hint(layout: QGridLayout, row: int, text: str) -> None:
        hint = QLabel(text)
        hint.setObjectName("settingsHint")
        hint.setWordWrap(True)
        layout.addWidget(hint, row, 0, 1, 3)

    def _path_row(
        self,
        layout: QGridLayout,
        row: int,
        label: str,
        with_open: bool,
    ) -> QLineEdit:
        layout.addWidget(QLabel(translate(label, self._language_manager.language)), row, 0)
        edit = QLineEdit()
        edit.setObjectName("settingsPathInput")
        edit.setMinimumWidth(0)
        layout.addWidget(edit, row, 1)

        def browse() -> None:
            chosen = QFileDialog.getExistingDirectory(self, translate("Select directory", self._language_manager.language))
            if chosen:
                edit.setText(chosen)

        browse_btn = QPushButton(translate("Browse...", self._language_manager.language))
        browse_btn.setObjectName("settingsSecondaryButton")
        browse_btn.clicked.connect(browse)
        layout.addWidget(browse_btn, row, 2)
        next_row = row + 1
        open_btn = None
        if with_open:
            open_btn = QPushButton(translate("Open", self._language_manager.language))
            open_btn.setObjectName("settingsSecondaryButton")
            open_btn.clicked.connect(lambda: self._open_directory(edit))
            copy_btn = QPushButton(translate("Copy path", self._language_manager.language))
            copy_btn.setObjectName("settingsSecondaryButton")
            copy_btn.clicked.connect(lambda: self._copy_to_clipboard(edit))
            utility_row = QHBoxLayout()
            utility_row.setSpacing(8)
            utility_row.addWidget(open_btn)
            utility_row.addWidget(copy_btn)
            utility_row.addStretch(1)
            layout.addLayout(utility_row, next_row, 1, 1, 2)
            next_row += 1
        return edit

    def _build_page(self, page_index: int) -> QWidget:
        scroll = QScrollArea()
        scroll.setObjectName("settingsPageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        host.setObjectName("settingsPageHost")
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        builder = {
            0: self._build_general_page,
            1: self._build_video_page,
            2: self._build_sync_page,
            3: self._build_aoi_page,
            4: self._build_resources_page,
            5: self._build_hardware_page,
            6: self._build_models_page,
        }[page_index]
        builder(layout)
        layout.addStretch(1)
        scroll.setWidget(host)
        return scroll

    # -- general ---------------------------------------------------------
    def _build_general_page(self, layout: QVBoxLayout) -> None:
        card, grid = self._card("New-project default location")
        self.workspace_input = self._path_row(grid, 1, "Save new projects under", with_open=True)
        self._hint(grid, 3, "Prefilled the next time you create a project. The active project is never moved.")
        layout.addWidget(card)

        card, grid = self._card("Log location")
        self.log_input = self._path_row(grid, 1, "Write session logs under", with_open=True)
        self._hint(
            grid,
            3,
            "Takes effect on the next start. The HMET_LOG_DIR environment variable overrides this preference.",
        )
        layout.addWidget(card)

        card, grid = self._card("Default export location")
        self.export_input = self._path_row(grid, 1, "Offer exports under", with_open=True)
        self._hint(grid, 3, "Used as the initial directory for exports you have not placed manually. Explicit choices always win.")
        layout.addWidget(card)

        card, grid = self._card("GPS basemap library")
        self.basemap_input = self._path_row(grid, 1, "Store offline maps (.mbtiles) under", with_open=True)
        self._hint(
            grid,
            3,
            "Directory containing .mbtiles map files. When empty or when a covering map is missing, HMET falls back to the default map directory.",
        )
        layout.addWidget(card)

        card, grid = self._card("Interface language")
        language_row = QHBoxLayout()
        language_row.setSpacing(18)
        self.chinese_radio = QRadioButton("涓枃")
        self.english_radio = QRadioButton("English")
        for radio in (self.chinese_radio, self.english_radio):
            radio.setObjectName("settingsLanguageRadio")
            language_row.addWidget(radio)
        language_row.addStretch(1)
        grid.addLayout(language_row, 1, 0, 1, 3)
        self._hint(grid, 2, "Applied immediately after you apply the settings, and kept across restarts.")
        layout.addWidget(card)

        self.chinese_radio.toggled.connect(
            lambda checked: checked and self.controller.update_general(ui_language="zh_CN")
        )
        self.english_radio.toggled.connect(
            lambda checked: checked and self.controller.update_general(ui_language="en")
        )
        self.workspace_input.editingFinished.connect(self._on_workspace_edited)
        self.log_input.editingFinished.connect(self._on_log_edited)
        self.export_input.editingFinished.connect(self._on_export_edited)
        self.basemap_input.editingFinished.connect(self._on_basemap_edited)

    def _on_basemap_edited(self) -> None:
        self.controller.update_general(gps_basemap_root=self.basemap_input.text())

    def _on_workspace_edited(self) -> None:
        self.controller.update_general(default_workspace_root=self.workspace_input.text())

    def _on_log_edited(self) -> None:
        self.controller.update_general(log_root=self.log_input.text())

    def _on_export_edited(self) -> None:
        self.controller.update_general(export_root=self.export_input.text())

    # -- video -----------------------------------------------------------
    def _build_video_page(self, layout: QVBoxLayout) -> None:
        card, grid = self._card("Video decoding preference")
        grid.addWidget(QLabel(translate("Preferred decoding", self._language_manager.language)), 1, 0)
        self.decode_combo = QComboBox()
        self.decode_combo.setObjectName("settingsDecodeCombo")
        self.decode_combo.addItem(
            translate("Prefer hardware decoding (auto)", self._language_manager.language),
            VideoDecodeMode.AUTO.value,
        )
        self.decode_combo.addItem(
            translate("Software-only decoding", self._language_manager.language),
            VideoDecodeMode.SOFTWARE_ONLY.value,
        )
        grid.addWidget(self.decode_combo, 1, 1, 1, 2)
        backend = self._video_decode_backend_label or ""
        self._hint(
            grid,
            2,
            (
                "Takes effect on the next decode request; playback that is already running is not interrupted. "
                f"Current backend: {backend}" if backend else "Takes effect on the next decode request."
            ),
        )
        layout.addWidget(card)

        card, grid = self._card("External-video discovery")
        grid.addWidget(
            QLabel(translate("Search names (comma separated)", self._language_manager.language)),
            1, 0,
        )
        self.external_names_input = QLineEdit()
        self.external_names_input.setObjectName("settingsExternalNamesInput")
        self.external_names_input.setMinimumWidth(0)
        grid.addWidget(self.external_names_input, 1, 1, 1, 2)
        self._hint(
            grid,
            2,
            "Shared by every consumer (summary, sync, transfer, source publishing). Matching is case-insensitive; "
            "explicitly bound videos always win and are never replaced by these rules.",
        )
        grid.addWidget(
            QLabel(translate("External-video display label", self._language_manager.language)),
            3, 0,
        )
        self.external_label_input = QLineEdit()
        self.external_label_input.setObjectName("settingsExternalLabelInput")
        self.external_label_input.setMinimumWidth(0)
        grid.addWidget(self.external_label_input, 3, 1, 1, 2)
        self._hint(
            grid,
            4,
            "Title shown for the discovered external video. Display only — real file names, "
            "hashes and bound sources never change.",
        )
        layout.addWidget(card)

        # -- discovery dry run (plan 搂4.2, read-only) --------------------
        self.external_video_probe = None  # injected by bootstrap
        card, grid = self._card("Discovery dry run (read-only)")
        grid.addWidget(
            QLabel(translate("Recording or test directory", self._language_manager.language)),
            1, 0,
        )
        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.probe_dir_input = QLineEdit()
        self.probe_dir_input.setObjectName("settingsProbeDirInput")
        self.probe_dir_input.setMinimumWidth(0)
        dir_row.addWidget(self.probe_dir_input, 1)
        self.probe_browse_btn = QPushButton(
            translate("Browse...", self._language_manager.language)
        )
        self.probe_browse_btn.setObjectName("settingsProbeBrowseButton")
        dir_row.addWidget(self.probe_browse_btn)
        grid.addLayout(dir_row, 1, 1, 1, 2)
        self.probe_run_btn = QPushButton(
            translate("Run check", self._language_manager.language)
        )
        self.probe_run_btn.setObjectName("settingsProbeRunButton")
        grid.addWidget(self.probe_run_btn, 2, 0, 1, 1)
        self.probe_status_label = QLabel("")
        self.probe_status_label.setObjectName("settingsProbeStatusLabel")
        self.probe_status_label.setWordWrap(True)
        grid.addWidget(self.probe_status_label, 2, 1, 1, 2)
        self.probe_result_label = QLabel("")
        self.probe_result_label.setObjectName("settingsProbeResultLabel")
        self.probe_result_label.setWordWrap(True)
        self.probe_result_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.probe_result_label.hide()
        grid.addWidget(self.probe_result_label, 3, 0, 1, 3)
        self._hint(
            grid,
            4,
            "Previews the search names typed above against one directory. Read-only: nothing is "
            "bound, recomputed, or published; ambiguous results need an explicit binding.",
        )
        layout.addWidget(card)

        self.decode_combo.currentIndexChanged.connect(self._on_decode_mode_changed)
        self.external_names_input.editingFinished.connect(self._on_external_names_edited)
        self.external_label_input.editingFinished.connect(self._on_external_label_edited)
        self.probe_browse_btn.clicked.connect(self._on_probe_browse)
        self.probe_run_btn.clicked.connect(self._run_discovery_probe)

    def _on_probe_browse(self) -> None:
        start = self.probe_dir_input.text().strip()
        chosen = QFileDialog.getExistingDirectory(
            self,
            translate("Select a directory to check", self._language_manager.language),
            start,
        )
        # Cancelling the dialog is not an error and changes nothing.
        if chosen:
            self.probe_dir_input.setText(chosen)

    def _run_discovery_probe(self) -> None:
        """Read-only discovery dry run, executed off the GUI thread."""
        if self._probing_dry_run or self.external_video_probe is None:
            return
        directory = self.probe_dir_input.text()
        names = tuple(
            part.strip()
            for part in self.external_names_input.text().split(",")
            if part.strip()
        )
        self._probing_dry_run = True
        self.probe_run_btn.setEnabled(False)
        self.probe_status_label.setText(
            translate("Checking...", self._language_manager.language)
        )
        self.probe_result_label.hide()

        probe = self.external_video_probe

        def probe_once():
            try:
                return probe(directory, names)
            except Exception:  # pragma: no cover - probe never raises past this
                return None

        def fallback_worker() -> None:
            self._dryrun_finished_signal.emit(probe_once())

        if not self.controller.run_readonly_probe(
            probe_once,
            task_id=_DISCOVERY_PROBE_TASK_ID,
            on_result=self._render_discovery_probe,
        ):
            # Standalone construction without a TaskRunner: legacy path.
            threading.Thread(target=fallback_worker, daemon=True).start()

    def _render_discovery_probe(self, result) -> None:
        self._probing_dry_run = False
        self.probe_run_btn.setEnabled(True)
        if result is None:
            self.probe_status_label.setText(
                translate("Check failed — please retry.", self._language_manager.language)
            )
            return
        self.probe_status_label.setText(
            f"{result.status} 路 {result.message}"
        )
        if result.rows:
            self.probe_result_label.setText(
                "\n".join(
                    f"[{row.stem}] {row.location}: {row.path}" for row in result.rows
                )
            )
            self.probe_result_label.show()
        else:
            self.probe_result_label.hide()

    def _on_decode_mode_changed(self, _index: int) -> None:
        if self._video_decode_mode_changed is None:
            return
        value = str(self.decode_combo.currentData() or "")
        try:
            mode = VideoDecodeMode(value)
        except ValueError:
            return
        # Established immediate contract: the decoder config switches now and
        # the preference is persisted through the bootstrap callback.
        self._video_decode_mode_changed(mode)

    def _on_external_names_edited(self) -> None:
        names = tuple(
            part.strip() for part in self.external_names_input.text().split(",") if part.strip()
        )
        self.controller.update_video(external_video_names=names)

    def _on_external_label_edited(self) -> None:
        self.controller.update_video(external_video_label=self.external_label_input.text())

    # -- sync ------------------------------------------------------------
    def _build_sync_page(self, layout: QVBoxLayout) -> None:
        card, grid = self._card("New sync run defaults")
        grid.addWidget(QLabel(translate("Mapping phase", self._language_manager.language)), 1, 0)
        self.sync_phase_combo = QComboBox()
        self.sync_phase_combo.addItem("P0", "P0")
        self.sync_phase_combo.addItem(
            translate("P2 (advanced, requires manual review)", self._language_manager.language),
            "P2",
        )
        grid.addWidget(self.sync_phase_combo, 1, 1, 1, 2)

        grid.addWidget(QLabel(translate("Output profile", self._language_manager.language)), 2, 0)
        self.sync_profile_combo = QComboBox()
        self.sync_profile_combo.addItem("standard", "standard")
        self.sync_profile_combo.addItem("results_only", "results_only")
        self.sync_profile_combo.addItem("preview", "preview")
        grid.addWidget(self.sync_profile_combo, 2, 1, 1, 2)

        grid.addWidget(QLabel(translate("Spatial mapping mode", self._language_manager.language)), 3, 0)
        self.sync_mapping_mode_combo = QComboBox()
        self.sync_mapping_mode_combo.addItem("Sample-wise MASt3R (fixation-stage samples only)", "samplewise_mast3r")
        self.sync_mapping_mode_combo.addItem(
            "Keyframe MASt3R + local flow verification (recommended; post-fixation candidates)",
            "keyframe_mast3r",
        )
        self.sync_mapping_mode_combo.addItem(
            "Cross-fixation keyframe MASt3R (experimental, 1 s max age)",
            "cross_fixation_keyframe_mast3r",
        )
        self.sync_mapping_mode_combo.addItem(
            "Sample-wise MASt3R + visual-control CoTracker",
            "visual_control_cotracker",
        )
        self.sync_mapping_mode_combo.addItem("Legacy anchor tracking (compatibility)", "legacy_anchor_tracking")
        self.sync_mapping_mode_combo.setToolTip(
            "Sample-wise MASt3R maps fixation-stage samples only. Keyframe MASt3R preserves its existing fixation mapping, saves the already-computed paired-view controls, and uses a separate model-free poststage to add reviewable saccade/unknown candidates after the first fixation. Experimental cross-fixation mode may reuse recent paired-view controls for at most 1 second from their MASt3R seed, with a two-attempt paired-flow budget per fixation, and only while gaze remains inside the validated control hull; paired-flow, hull, or age checks trigger a fresh MASt3R match. Visual-control CoTracker tracks multiple image features in both views. Legacy mode reproduces the previous anchor-centered trajectory."
        )
        grid.addWidget(self.sync_mapping_mode_combo, 3, 1, 1, 2)

        grid.addWidget(
            QLabel(translate("P2 local homography RANSAC threshold", self._language_manager.language)),
            4, 0,
        )
        self.sync_ransac_spin = QDoubleSpinBox()
        self.sync_ransac_spin.setDecimals(3)
        self.sync_ransac_spin.setSingleStep(0.005)
        self.sync_ransac_spin.setRange(
            SYNC_RANSAC_THRESHOLD_NORM_MIN, SYNC_RANSAC_THRESHOLD_NORM_MAX
        )
        grid.addWidget(self.sync_ransac_spin, 4, 1, 1, 2)
        self._hint(
            grid,
            5,
            "Defaults only prefill new runs whose recording has no saved settings; saved recording settings and "
            "manual edits always win. The RANSAC threshold applies to P2 only (normalized scale).",
        )
        layout.addWidget(card)

        align_card, align_grid = self._card("时序对齐默认设置 (Temporal alignment defaults)")
        
        align_grid.addWidget(QLabel(translate("默认匹配范围", self._language_manager.language)), 1, 0)
        self.sync_initial_window_combo = QComboBox()
        self.sync_initial_window_combo.addItem(translate("前 30 秒 (推荐快速)", self._language_manager.language), 30.0)
        self.sync_initial_window_combo.addItem(translate("前 60 秒", self._language_manager.language), 60.0)
        self.sync_initial_window_combo.addItem(translate("前 120 秒", self._language_manager.language), 120.0)
        self.sync_initial_window_combo.addItem(translate("全视频", self._language_manager.language), -1.0)
        align_grid.addWidget(self.sync_initial_window_combo, 1, 1, 1, 2)
        
        self.sync_enable_checkpoints_check = QCheckBox(translate("默认长视频漂移补偿", self._language_manager.language))
        align_grid.addWidget(self.sync_enable_checkpoints_check, 2, 0, 1, 3)
        
        align_grid.addWidget(QLabel(translate("默认检查点抽样间隔", self._language_manager.language)), 3, 0)
        self.sync_checkpoint_interval_combo = QComboBox()
        self.sync_checkpoint_interval_combo.addItem(translate("5分钟", self._language_manager.language), 300.0)
        self.sync_checkpoint_interval_combo.addItem(translate("2分钟", self._language_manager.language), 120.0)
        self.sync_checkpoint_interval_combo.addItem(translate("10分钟", self._language_manager.language), 600.0)
        align_grid.addWidget(self.sync_checkpoint_interval_combo, 3, 1, 1, 2)
        
        align_grid.addWidget(QLabel(translate("默认静止灵敏度", self._language_manager.language)), 4, 0)
        self.sync_motion_sigma_combo = QComboBox()
        self.sync_motion_sigma_combo.addItem(translate("标准 2.0σ", self._language_manager.language), 2.0)
        self.sync_motion_sigma_combo.addItem(translate("敏感 1.5σ", self._language_manager.language), 1.5)
        self.sync_motion_sigma_combo.addItem(translate("宽松 2.5σ", self._language_manager.language), 2.5)
        align_grid.addWidget(self.sync_motion_sigma_combo, 4, 1, 1, 2)
        
        layout.addWidget(align_card)

        self.sync_phase_combo.currentIndexChanged.connect(
            lambda _i: self.controller.update_sync(
                mapping_phase=str(self.sync_phase_combo.currentData())
            )
        )
        self.sync_profile_combo.currentIndexChanged.connect(
            lambda _i: self.controller.update_sync(
                mapping_output_profile=str(self.sync_profile_combo.currentData())
            )
        )
        self.sync_mapping_mode_combo.currentIndexChanged.connect(
            lambda _index: self.controller.update_sync(
                mapping_mode=str(self.sync_mapping_mode_combo.currentData())
            )
        )
        self.sync_ransac_spin.valueChanged.connect(
            lambda value: self.controller.update_sync(
                local_homography_ransac_threshold_norm=float(value)
            )
        )
        self.sync_initial_window_combo.currentIndexChanged.connect(
            lambda _i: self.controller.update_sync(
                initial_window_sec=float(self.sync_initial_window_combo.currentData())
            )
        )
        self.sync_enable_checkpoints_check.toggled.connect(
            lambda checked: self.controller.update_sync(enable_checkpoints=checked)
        )
        self.sync_checkpoint_interval_combo.currentIndexChanged.connect(
            lambda _i: self.controller.update_sync(
                checkpoint_interval_sec=float(self.sync_checkpoint_interval_combo.currentData())
            )
        )
        self.sync_motion_sigma_combo.currentIndexChanged.connect(
            lambda _i: self.controller.update_sync(
                min_motion_sigma=float(self.sync_motion_sigma_combo.currentData())
            )
        )

    # -- aoi -------------------------------------------------------------
    def _build_aoi_page(self, layout: QVBoxLayout) -> None:
        card, grid = self._card("New AOI Mapping run defaults")
        grid.addWidget(QLabel(translate("Candidate frame coverage", self._language_manager.language)), 1, 0)
        self.aoi_coverage_combo = QComboBox()
        self.aoi_coverage_combo.addItem("25%", "slow")
        self.aoi_coverage_combo.addItem("50%", "medium")
        self.aoi_coverage_combo.addItem("100%", "fast")
        grid.addWidget(self.aoi_coverage_combo, 1, 1, 1, 2)

        grid.addWidget(
            QLabel(translate("Candidate cap per frame", self._language_manager.language)), 2, 0
        )
        self.aoi_shortlist_spin = QSpinBox()
        self.aoi_shortlist_spin.setRange(1, 64)
        grid.addWidget(self.aoi_shortlist_spin, 2, 1, 1, 2)

        grid.addWidget(QLabel(translate("Minimum match score", self._language_manager.language)), 3, 0)
        self.aoi_score_spin = QDoubleSpinBox()
        self.aoi_score_spin.setDecimals(2)
        self.aoi_score_spin.setSingleStep(0.05)
        self.aoi_score_spin.setRange(0.0, 1.0)
        grid.addWidget(self.aoi_score_spin, 3, 1, 1, 2)

        grid.addWidget(QLabel(translate("Required score margin", self._language_manager.language)), 4, 0)
        self.aoi_margin_spin = QDoubleSpinBox()
        self.aoi_margin_spin.setDecimals(2)
        self.aoi_margin_spin.setSingleStep(0.01)
        self.aoi_margin_spin.setRange(0.0, 1.0)
        grid.addWidget(self.aoi_margin_spin, 4, 1, 1, 2)
        self._hint(
            grid,
            5,
            "Prefills only fresh, unedited run forms on the AOI Mapping page. Existing manual settings, saved "
            "recording configurations and historical runs are never overwritten. Scores are not probabilities.",
        )
        layout.addWidget(card)

        self.aoi_coverage_combo.currentIndexChanged.connect(
            lambda _i: self.controller.update_aoi(
                coverage_mode=str(self.aoi_coverage_combo.currentData())
            )
        )
        self.aoi_shortlist_spin.valueChanged.connect(
            lambda value: self.controller.update_aoi(
                spatial_shortlist_max_per_frame=int(value)
            )
        )
        self.aoi_score_spin.valueChanged.connect(
            lambda value: self.controller.update_aoi(matched_score_minimum=float(value))
        )
        self.aoi_margin_spin.valueChanged.connect(
            lambda value: self.controller.update_aoi(matched_margin_minimum=float(value))
        )

    # -- resources -------------------------------------------------------
    def _build_resources_page(self, layout: QVBoxLayout) -> None:
        card, grid = self._card("Automatic GPU memory policy (read-only)")
        self.vram_free_label = QLabel("-")
        self.vram_free_label.setObjectName("settingsPolicyValue")
        grid.addWidget(QLabel(translate("Currently free VRAM", self._language_manager.language)), 1, 0)
        grid.addWidget(self.vram_free_label, 1, 1, 1, 2)
        self._hint(grid, 2, "Dynamic snapshot, refreshed when you open this page. Nothing is loaded onto the GPU for this check.")
        layout.addWidget(card)

        card, grid = self._card("Pipeline minimum requirements and tiers")
        policy_rows = self._policy_rows()
        for row, (label, value) in enumerate(policy_rows, start=1):
            grid.addWidget(QLabel(translate(label, self._language_manager.language)), row, 0)
            value_label = QLabel(value)
            value_label.setObjectName("settingsPolicyValue")
            grid.addWidget(value_label, row, 1, 1, 2)
        layout.addWidget(card)

        card, grid = self._card("About manual VRAM budgets")
        self._hint(
            grid,
            1,
            "An editable VRAM budget control is not offered yet: it becomes available only after the consumer "
            "integration and a real 4 GB validation are complete. Until then the automatic policy above is the "
            "single source of planning, and its tier thresholds are empirical values pending calibration.",
        )
        layout.addWidget(card)

    def _policy_rows(self) -> tuple[tuple[str, str], ...]:
        from headgaze_v01.application.cuda_memory_policy import (
            AOI_V3_HIGH_VRAM_FREE_BYTES,
            AOI_V3_REQUIRED_MIN_FREE_BYTES,
            AOI_V3_TIER1_FREE_BYTES,
            AOI_V3_TIER2_FREE_BYTES,
            SYNC_LOW_VRAM_FREE_BYTES,
            SYNC_REQUIRED_MIN_FREE_BYTES,
            SYNC_STANDARD_VRAM_FREE_BYTES,
        )

        def gib(value: int) -> str:
            return f"{value / (1024**3):.1f} GiB"

        return (
            ("Sync minimum free", gib(SYNC_REQUIRED_MIN_FREE_BYTES)),
            ("Sync low-VRAM tier", gib(SYNC_LOW_VRAM_FREE_BYTES)),
            ("Sync standard tier", gib(SYNC_STANDARD_VRAM_FREE_BYTES)),
            ("AOI V3 minimum free", gib(AOI_V3_REQUIRED_MIN_FREE_BYTES)),
            ("AOI V3 tier 1", gib(AOI_V3_TIER1_FREE_BYTES)),
            ("AOI V3 tier 2", gib(AOI_V3_TIER2_FREE_BYTES)),
            ("AOI V3 high tier", gib(AOI_V3_HIGH_VRAM_FREE_BYTES)),
        )

    # -- hardware --------------------------------------------------------
    def _build_hardware_page(self, layout: QVBoxLayout) -> None:
        card, grid = self._card("System hardware and application capability")
        self.hardware_grid = grid
        self._hardware_row_labels: tuple[str, ...] = (
            "cpu",
            "ram_total",
            "ram_free",
            "gpu",
            "gpu_driver",
            "gpu_memory",
            "torch",
            "cuda_runtime",
            "ffmpeg",
        )
        row_labels = {
            "cpu": "CPU",
            "ram_total": "System memory (total)",
            "ram_free": "System memory (free now)",
            "gpu": "GPU",
            "gpu_driver": "GPU driver",
            "gpu_memory": "VRAM (total / free now)",
            "torch": "PyTorch (this environment)",
            "cuda_runtime": "CUDA runtime (this environment)",
            "ffmpeg": "FFmpeg",
        }
        for row, attr in enumerate(self._hardware_row_labels, start=1):
            label = QLabel(translate(row_labels[attr], self._language_manager.language))
            grid.addWidget(label, row, 0)
            value = QLabel("-")
            value.setObjectName("settingsPolicyValue")
            value.setWordWrap(True)
            grid.addWidget(value, row, 1, 1, 2)
        hardware_row = QHBoxLayout()
        self.hardware_refresh_btn = QPushButton(translate("Refresh", self._language_manager.language))
        self.hardware_refresh_btn.setObjectName("settingsSecondaryButton")
        self.hardware_refresh_btn.clicked.connect(self._refresh_hardware)
        self.hardware_copy_btn = QPushButton(translate("Copy diagnostic summary", self._language_manager.language))
        self.hardware_copy_btn.setObjectName("settingsSecondaryButton")
        self.hardware_copy_btn.clicked.connect(self._copy_hardware_summary)
        hardware_row.addWidget(self.hardware_refresh_btn)
        hardware_row.addWidget(self.hardware_copy_btn)
        hardware_row.addStretch(1)
        grid.addLayout(hardware_row, 10, 0, 1, 3)
        self._hint(
            grid,
            11,
            "System hardware (what the machine has) and application capability (what this environment can run) are "
            "reported separately. The first launch probes automatically in the background and caches the result "
            "under runtime/ in the app folder; later launches show the cached values until you refresh. Free "
            "memory values are dynamic snapshots.",
        )
        self.hardware_status_label = QLabel(
            translate("Not probed yet — click Refresh.", self._language_manager.language)
        )
        self.hardware_status_label.setObjectName("settingsHint")
        grid.addWidget(self.hardware_status_label, 12, 0, 1, 3)
        layout.addWidget(card)

        card, grid = self._card("Latest decode results")
        self.decode_status_label = QLabel("-")
        self.decode_status_label.setObjectName("settingsPolicyValue")
        self.decode_status_label.setWordWrap(True)
        grid.addWidget(self.decode_status_label, 1, 0, 1, 3)
        decode_row = QHBoxLayout()
        decode_refresh = QPushButton(translate("Refresh decode status", self._language_manager.language))
        decode_refresh.setObjectName("settingsSecondaryButton")
        decode_refresh.clicked.connect(self._refresh_decode_status)
        decode_row.addWidget(decode_refresh)
        decode_row.addStretch(1)
        grid.addLayout(decode_row, 2, 0, 1, 3)
        self._hint(
            grid,
            3,
            "The most recent decode result of the shared decoder status store — not a promise about future capability.",
        )
        layout.addWidget(card)

        card, grid = self._card("Runtime environment & supported data formats")
        env_rows = self._runtime_environment_rows()
        for row, (label, value) in enumerate(env_rows, start=1):
            grid.addWidget(QLabel(translate(label, self._language_manager.language)), row, 0)
            value_label = QLabel(value)
            value_label.setObjectName("settingsPolicyValue")
            value_label.setWordWrap(True)
            grid.addWidget(value_label, row, 1, 1, 2)
        layout.addWidget(card)
        # Hardware probing is strictly on-demand (Refresh button): probing
        # imports torch inside a worker thread, which must never happen as a
        # side effect of page construction (settings batch C).
        self._refresh_decode_status()

    def _runtime_environment_rows(self) -> tuple[tuple[str, str], ...]:
        import sys as _sys

        from headgaze_v01 import PACKAGE_VERSION as v01_version
        from hmet_analyzer.infrastructure.db.schema import CURRENT_SCHEMA_VERSION

        return (
            ("V01 engine version", str(v01_version)),
            ("Python version", _sys.version.split()[0]),
            ("Database schema", str(CURRENT_SCHEMA_VERSION)),
            ("Storage path", str(self.engine_storage_path or "-")),
            ("Registered data formats", "Sol Glasses (native) 路 AIS Class 4 (imported)"),
        )

    def _refresh_decode_status(self) -> None:
        store = self._video_decode_status
        if store is None:
            self.decode_status_label.setText("-")
            return
        try:
            statuses = store.snapshot()
        except Exception:
            statuses = ()
        if not statuses:
            self.decode_status_label.setText(
                translate("No video has been decoded in this session yet.", self._language_manager.language)
            )
            return
        lines = []
        for status in statuses:
            label = str(getattr(status, "decoder_label", "") or getattr(status, "decoder_id", ""))
            backend = str(getattr(status, "backend", "?") or "?")
            reason = str(getattr(status, "fallback_reason", "") or "")
            line = f"{label}: {backend}"
            if reason:
                line += f" ({reason})"
            lines.append(line)
        self.decode_status_label.setText("\n".join(lines))

    # -- models & weights (settings plan §6) ------------------------------
    _MODELS_TABLE_COLUMNS = (
        "Component",
        "Size",
        "License",
        "Status",
        "Download",
        "Linked file",
        "Actions",
    )

    def _load_model_import_catalog(self) -> None:
        if self._model_import_catalog:
            return
        loader = self._model_import_catalog_loader
        if loader is None:
            return
        try:
            self._model_import_catalog = list(loader() or ())
        except Exception:
            # An unreadable catalog must not break the settings workspace.
            self._model_import_catalog = []

    def _build_models_page(self, layout: QVBoxLayout) -> None:
        self._load_model_import_catalog()
        language = self._language_manager.language

        card, grid = self._card("Model checkpoints are not part of the repository")
        self._hint(
            grid,
            1,
            "This repository ships source code only — model weights are downloaded by you. Some licenses "
            "forbid redistribution, so HMET offers no downloader: follow the official download links below, "
            "put the files into any folder, and scan it. Matching is by SHA-256, so file names and folder "
            "layout do not matter. Links take effect after you apply the settings and restart the app.",
        )
        layout.addWidget(card)

        card, grid = self._card("Scan a downloaded folder")
        self.models_folder_input = self._path_row(
            grid, 1, "Folder containing downloaded checkpoints", with_open=False
        )
        scan_row = QHBoxLayout()
        scan_row.setSpacing(8)
        self.models_scan_btn = QPushButton(translate("Scan and link", language))
        self.models_scan_btn.setObjectName("settingsSecondaryButton")
        self.models_scan_btn.clicked.connect(self._on_scan_models_clicked)
        scan_row.addWidget(self.models_scan_btn)
        scan_row.addStretch(1)
        grid.addLayout(scan_row, 2, 1, 1, 2)
        self.models_status_label = QLabel("")
        self.models_status_label.setObjectName("settingsModelsStatusLabel")
        self.models_status_label.setWordWrap(True)
        grid.addWidget(self.models_status_label, 3, 0, 1, 3)
        layout.addWidget(card)

        card, grid = self._card("Assets and status")
        self.models_table = QTableWidget(0, len(self._MODELS_TABLE_COLUMNS))
        self.models_table.setObjectName("settingsModelsTable")
        self.models_table.setHorizontalHeaderLabels(
            [translate(label, language) for label in self._MODELS_TABLE_COLUMNS]
        )
        self.models_table.verticalHeader().setVisible(False)
        self.models_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.models_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.models_table.setWordWrap(True)
        header = self.models_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.resizeSection(0, 220)
        header.resizeSection(1, 90)
        header.resizeSection(2, 200)
        header.resizeSection(3, 130)
        header.resizeSection(4, 110)
        header.resizeSection(5, 220)
        header.setSectionResizeMode(6, header.ResizeMode.Fixed)
        self.models_table.setColumnWidth(6, 170)
        self.models_table.setMinimumHeight(380)
        grid.addWidget(self.models_table, 1, 0, 1, 3)
        self._hint(
            grid,
            2,
            "Status: bundled (checkpoint already inside the app's assets) / missing / imported & verified / "
            "link broken (re-scan or pick the file again). XMem is registered but not runnable: its Python "
            "inference source is not part of this repository.",
        )
        layout.addWidget(card)

        card, grid = self._card("License notice")
        self.models_license_summary = QLabel("")
        self.models_license_summary.setObjectName("settingsModelsLicenseSummary")
        self.models_license_summary.setWordWrap(True)
        self.models_license_summary.setTextFormat(Qt.TextFormat.RichText)
        self.models_license_summary.hide()
        grid.addWidget(self.models_license_summary, 1, 0, 1, 3)
        self._hint(
            grid,
            2,
            "Non-commercial, no redistribution: SuperPoint (superpoint_v1.pth) must be downloaded by you "
            "from the official Magic Leap repository. HMET never distributes or re-hosts it.",
        )
        layout.addWidget(card)

        # Links that already exist when the page opens are not "newly
        # imported"; only keys added during this session get the summary.
        self._model_import_seen_keys = set(self.controller.draft.model_import.links or ())
        self._refresh_models_table()

    def _on_scan_models_clicked(self) -> None:
        # The controller ignores the request while a scan/verify is running,
        # so the button only needs to avoid double-submitting here.
        if self.controller.is_model_import_busy():
            return
        self.controller.scan_model_folder(self.models_folder_input.text())

    def _on_model_import_busy(self, busy: bool) -> None:
        self.models_scan_btn.setEnabled(not busy)
        self.models_scan_btn.setText(
            translate("Scanning…" if busy else "Scan and link", self._language_manager.language)
        )

    def _on_model_import_status(self, message: str) -> None:
        self.models_status_label.setText(message)

    def _on_model_import_changed(self) -> None:
        self._refresh_models_table()

    def _refresh_models_table(self) -> None:
        entries = self._model_import_catalog
        links = dict(self.controller.draft.model_import.links or {})
        language = self._language_manager.language
        self.models_table.setRowCount(0)
        for row, entry in enumerate(entries):
            self.models_table.insertRow(row)
            self.models_table.setItem(row, 0, self._models_component_item(entry))
            self.models_table.setItem(row, 1, self._models_text_item(self._format_asset_size(entry.size_bytes)))
            self.models_table.setItem(row, 2, self._models_license_item(entry))
            self.models_table.setItem(row, 3, self._models_text_item(self._models_status_text(entry, links)))
            self.models_table.setCellWidget(row, 4, self._models_download_label(entry))
            self.models_table.setItem(row, 5, self._models_text_item(self._models_linked_path(entry, links)))
            self.models_table.setCellWidget(
                row, 6, self._models_actions_widget(entry, links, language)
            )
        self.models_table.resizeRowsToContents()
        self._update_models_seen_keys(links)

    def _update_models_seen_keys(self, links: dict) -> None:
        newly_linked = sorted(set(links) - self._model_import_seen_keys)
        self._model_import_seen_keys |= set(links)
        if not newly_linked:
            return
        entries_by_key = {entry.asset_key: entry for entry in self._model_import_catalog}
        lines = [translate("License summary of newly linked checkpoints", self._language_manager.language)]
        for key in newly_linked:
            entry = entries_by_key.get(key)
            component = getattr(entry, "component", key) if entry is not None else key
            license_text = getattr(entry, "license", "") if entry is not None else ""
            lines.append(f"• {component} — {license_text}")
            note = str(getattr(entry, "note", "") or "") if entry is not None else ""
            if "Non-commercial" in note:
                lines.append(
                    "<b>"
                    + translate(
                        "SuperPoint is non-commercial and forbids redistribution; you must download it "
                        "yourself from the official Magic Leap repository.",
                        self._language_manager.language,
                    )
                    + "</b>"
                )
        self.models_license_summary.setText("<br/>".join(lines))
        self.models_license_summary.show()

    def _models_component_item(self, entry) -> QTableWidgetItem:
        text = str(getattr(entry, "component", "") or entry.asset_key)
        note = str(getattr(entry, "note", "") or "")
        if "not runnable" in note:
            # Plan §2.1: XMem is listed for completeness only.
            text += "\n" + translate("(registered, not runnable)", self._language_manager.language)
        item = QTableWidgetItem(text)
        if note:
            item.setToolTip(note)
        return item

    def _models_license_item(self, entry) -> QTableWidgetItem:
        text = str(getattr(entry, "license", "") or "")
        note = str(getattr(entry, "note", "") or "")
        if "Non-commercial" in note:
            # Plan §6.4: the forced per-row warning for SuperPoint.
            text += "\n⚠ " + translate(
                "Non-commercial, no redistribution — download yourself",
                self._language_manager.language,
            )
        return QTableWidgetItem(text)

    def _models_download_label(self, entry) -> QLabel:
        url = str(getattr(entry, "download_url", "") or "").strip()
        label = QLabel()
        if url:
            label.setText(f'<a href="{url}">{translate("Official page", self._language_manager.language)}</a>')
            label.setTextFormat(Qt.TextFormat.RichText)
            # QLabel openExternalLinks routes through QDesktopServices.openUrl.
            label.setOpenExternalLinks(True)
            label.setToolTip(url)
        else:
            label.setText(translate("This repository's Release/Zenodo", self._language_manager.language))
        return label

    def _models_actions_widget(self, entry, links: dict, language) -> QWidget:
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(6)
        pick_btn = QPushButton(translate("Pick file…", language))
        pick_btn.setObjectName("settingsSecondaryButton")
        pick_btn.clicked.connect(lambda _checked=False, e=entry: self._on_pick_model_file(e))
        row.addWidget(pick_btn)
        clear_btn = QPushButton(translate("Clear", language))
        clear_btn.setObjectName("settingsSecondaryButton")
        clear_btn.setEnabled(entry.asset_key in links)
        clear_btn.clicked.connect(lambda _checked=False, e=entry: self.controller.clear_model_link(e.asset_key))
        row.addWidget(clear_btn)
        row.addStretch(1)
        return host

    def _on_pick_model_file(self, entry) -> None:
        chosen, _filter = QFileDialog.getOpenFileName(
            self,
            translate("Select the downloaded checkpoint file", self._language_manager.language),
            self.models_folder_input.text().strip(),
        )
        # Cancelling the dialog is not an error and changes nothing.
        if chosen:
            self.controller.verify_model_asset(entry, chosen)

    def _models_status_text(self, entry, links: dict) -> str:
        language = self._language_manager.language
        link = links.get(entry.asset_key)
        if link is not None and bool(getattr(link, "sha256_verified", False)):
            path = str(getattr(link, "path", "") or "").strip()
            if path and Path(path).is_file():
                return translate("Imported & verified", language)
            return translate("Link broken — re-scan", language)
        if entry.default_path.is_file():
            return translate("Bundled", language)
        return translate("Missing", language)

    def _models_linked_path(self, entry, links: dict) -> str:
        link = links.get(entry.asset_key)
        if link is None:
            return ""
        return str(getattr(link, "path", "") or "")

    @staticmethod
    def _models_text_item(text: str) -> QTableWidgetItem:
        return QTableWidgetItem(text)

    @staticmethod
    def _format_asset_size(size_bytes: int) -> str:
        value = float(size_bytes)
        if value >= 1024 * 1024 * 1024:
            return f"{value / (1024 * 1024 * 1024):.2f} GB"
        if value >= 1024 * 1024:
            return f"{value / (1024 * 1024):.1f} MB"
        return f"{value / 1024:.1f} KB"

    def _refresh_hardware(self) -> None:
        if self._probing or self._hardware_probe is None:
            return
        self._probing = True
        self.hardware_refresh_btn.setEnabled(False)
        self.hardware_status_label.setText(
            translate("Probing... (first run may take a moment)", self._language_manager.language)
        )

        def probe_once():
            try:
                return self._hardware_probe()
            except Exception as error:  # pragma: no cover - probe never raises
                self._probe_error = str(error)
                return None

        def fallback_worker() -> None:
            self._probe_finished_signal.emit(probe_once())

        if not self.controller.run_readonly_probe(
            probe_once,
            task_id=_HARDWARE_PROBE_TASK_ID,
            on_result=self._probe_finished_signal.emit,
        ):
            # Standalone construction without a TaskRunner: legacy path.
            threading.Thread(target=fallback_worker, daemon=True).start()

    def auto_refresh_hardware_when_unprobed(self) -> None:
        """Background-probe once at startup when nothing is displayed yet.

        Called by bootstrap right after construction (first launch, no
        runtime cache): the probe runs off the GUI thread and never blocks
        the foreground loading.  With a cached snapshot already rendered
        this is a no-op — the user decides when to re-probe.
        """
        if self._probing or self._hardware_snapshot is not None:
            return
        self._refresh_hardware()

    def show_cached_hardware(self, snapshot) -> None:
        """Render a previously persisted snapshot, labelled as cached."""
        if self._probing or snapshot is None:
            return
        self._render_hardware(snapshot, cached=True)

    def _render_hardware(self, snapshot, *, cached: bool = False) -> None:
        self._probing = False
        self.hardware_refresh_btn.setEnabled(True)
        if snapshot is None:
            self.hardware_status_label.setText(
                translate("Probing failed — please retry.", self._language_manager.language)
            )
            return
        for row, attr in enumerate(self._hardware_row_labels, start=1):
            item = getattr(snapshot, attr)
            value_label = self.hardware_grid.itemAtPosition(row, 1)
            if value_label is not None and value_label.widget() is not None:
                text = str(item.value)
                if item.detail:
                    text += f"  路  {item.detail}"
                value_label.widget().setText(text)
        self._hardware_snapshot = snapshot
        if cached:
            self.hardware_status_label.setText(
                "{cached} 路 {time} 路 {refresh}".format(
                    cached=translate(
                        "Cached probe", self._language_manager.language
                    ),
                    time=snapshot.probed_at_utc,
                    refresh=translate(
                        "click Refresh for a fresh snapshot",
                        self._language_manager.language,
                    ),
                )
            )
        else:
            self.hardware_status_label.setText(
                translate(
                    "Probed just now (dynamic values change over time).",
                    self._language_manager.language,
                )
            )

    def _copy_hardware_summary(self) -> None:
        snapshot = getattr(self, "_hardware_snapshot", None)
        if snapshot is None:
            # Visible feedback instead of a silent no-op (the first probe
            # may still be running when the button is clicked).
            self.hardware_status_label.setText(
                translate(
                    "No hardware snapshot yet — the first probe may still be running.",
                    self._language_manager.language,
                )
            )
            return
        self._copy_to_clipboard_text("\n".join(snapshot.summary_lines()))

    # -- utilities -------------------------------------------------------
    def _copy_to_clipboard(self, edit: QLineEdit) -> None:
        self._copy_to_clipboard_text(edit.text())

    def _copy_to_clipboard_text(self, text: str) -> None:
        from PySide6.QtWidgets import QApplication

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)

    def _open_directory(self, edit: QLineEdit) -> None:
        path = Path(edit.text().strip()).expanduser()
        if self._open_path_callback is not None:
            ok = bool(self._open_path_callback(path))
        else:
            ok = path.is_dir() and self._open_with_explorer(path)
        if not ok:
            # Non-blocking inline status: native modal boxes would also hang
            # automated offscreen runs.
            self.validation_label.setText(
                translate(
                    "This directory does not exist yet. It is created when first used.",
                    self._language_manager.language,
                )
            )
            self.validation_label.show()

    @staticmethod
    def _open_with_explorer(path: Path) -> bool:
        import os
        import subprocess

        try:
            if hasattr(os, "startfile"):
                os.startfile(str(path))  # noqa: S606
                return True
            subprocess.Popen(["xdg-open", str(path)])  # noqa: S603
            return True
        except Exception:
            try:
                subprocess.Popen(["explorer", str(path)])  # noqa: S603
                return True
            except Exception:
                return False

    # ------------------------------------------------------------------
    # Controller binding
    # ------------------------------------------------------------------
    _probe_finished_signal = Signal(object)
    _dryrun_finished_signal = Signal(object)

    def _connect_controller(self) -> None:
        self.controller.draft_changed.connect(self._on_draft_changed)
        self.controller.state_changed.connect(self._on_state_changed)
        self.controller.save_failed.connect(self._on_save_failed)
        # The hardware probe thread delivers through this signal; without
        # this connection the snapshot was emitted into the void and the
        # card stayed on "Probing..." forever (2026-10-03 defect).
        self._probe_finished_signal.connect(self._render_hardware)
        self._dryrun_finished_signal.connect(self._render_discovery_probe)
        # Model-import page: table/status track the controller's background
        # scan and verify tasks (settings plan §6).
        self.controller.model_import_changed.connect(self._on_model_import_changed)
        self.controller.model_import_status.connect(self._on_model_import_status)
        self.controller.model_import_busy_changed.connect(self._on_model_import_busy)

    def _load_from_controller(self) -> None:
        draft = self.controller.draft
        self.workspace_input.setText(draft.general.default_workspace_root)
        self.log_input.setText(draft.general.log_root)
        self.export_input.setText(draft.general.export_root)
        self.basemap_input.setText(draft.general.gps_basemap_root)
        (self.english_radio if draft.general.ui_language == "en" else self.chinese_radio).setChecked(True)
        decode_index = self.decode_combo.findData(draft.video.decode_mode)
        if decode_index >= 0:
            self.decode_combo.setCurrentIndex(decode_index)
        self.external_names_input.setText(", ".join(draft.video.external_video_names))
        self.external_label_input.setText(draft.video.external_video_label)
        self._select_combo(self.sync_phase_combo, draft.sync.mapping_phase)
        self._select_combo(self.sync_mapping_mode_combo, draft.sync.mapping_mode)
        self._select_combo(self.sync_profile_combo, draft.sync.mapping_output_profile)
        self.sync_ransac_spin.setValue(draft.sync.local_homography_ransac_threshold_norm)
        self._select_combo(self.sync_initial_window_combo, draft.sync.initial_window_sec)
        self.sync_enable_checkpoints_check.setChecked(draft.sync.enable_checkpoints)
        self._select_combo(self.sync_checkpoint_interval_combo, draft.sync.checkpoint_interval_sec)
        self._select_combo(self.sync_motion_sigma_combo, draft.sync.min_motion_sigma)
        self._select_combo(self.aoi_coverage_combo, draft.aoi.coverage_mode)
        self.aoi_shortlist_spin.setValue(draft.aoi.spatial_shortlist_max_per_frame)
        self.aoi_score_spin.setValue(draft.aoi.matched_score_minimum)
        self.aoi_margin_spin.setValue(draft.aoi.matched_margin_minimum)

    @staticmethod
    def _select_combo(combo: QComboBox, value: Any) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _on_draft_changed(self, _draft) -> None:
        # Field widgets are the source of edits; only validation state needs
        # refreshing here (re-setting widget values would fight the cursor).
        pass

    def _on_state_changed(self, dirty: bool, valid: bool) -> None:
        self.apply_btn.setEnabled(dirty and valid and not self.controller._saving)
        self.discard_btn.setEnabled(dirty)
        self.reset_group_btn.setEnabled(True)
        if self.controller._saving:
            return
        issues = self.controller.validation_messages if dirty and not valid else ()
        if issues:
            self.validation_label.setText(" 路 ".join(issues))
            self.validation_label.show()
        else:
            self.validation_label.hide()

    def _on_save_failed(self, message: str) -> None:
        # Non-blocking inline error (native modal boxes hang offscreen runs).
        text = message or translate(
            "The settings could not be saved. Your changes are kept as a draft — please try again.",
            self._language_manager.language,
        )
        self.validation_label.setText(
            translate("Saving failed", self._language_manager.language) + f": {text}"
        )
        self.validation_label.show()

    def _on_apply(self) -> None:
        if self.controller.apply():
            # Non-blocking inline confirmation.
            self.validation_label.setText(
                translate(
                    "Saved. Path and processing defaults take effect as described on each card; the language is "
                    "applied immediately.",
                    self._language_manager.language,
                )
            )
            self.validation_label.show()

    def _on_reset_group(self) -> None:
        group = _GROUP_OF_PAGE.get(self.stack.currentIndex())
        if group in PREFERENCE_GROUPS:
            self.controller.reset_group_to_defaults(group)

    def _on_nav_changed(self, row: int) -> None:
        if not 0 <= row < len(_CATEGORIES):
            return
        page_index, _group, title, subtitle = _CATEGORIES[row]
        self.stack.setCurrentIndex(page_index)
        self.page_title.setText(translate(title, self._language_manager.language))
        self.page_subtitle.setText(translate(subtitle, self._language_manager.language))

    # ------------------------------------------------------------------
    # Legacy API surface
    # ------------------------------------------------------------------
    def get_secondary_tabs_config(self) -> list[tuple[str, str]]:
        """The settings tab rail was removed; kept for caller compatibility."""
        return []

    def switch_sub_page(self, index: int) -> None:
        if 0 <= index < len(_CATEGORIES):
            self.nav_list.setCurrentRow(index)
