"""Pure UI Standalone Sandbox Entrypoint for HMET Analyzer.

Launches the full QML shell (Sidebar, TopBar, TaskCentrePanel) and every QML
page/ViewModel in under a second without instantiating ``HeadGazeEngine``,
probing real project directories, or launching ``FFmpegVideoDecoder``.

All navigation routes (Welcome, Overview, Recordings, Import, Events, Sync,
AOI Define, AOI Review, Epoch Labels, GPS Epoch, Run Monitor, Statistics,
Export, Settings) are unlocked by default and populated with interactive
demo/mock state so layout, page switching, and button interactions can be
tested independently.

Usage:
    python -m hmet_analyzer.app.ui_sandbox
    python -m hmet_analyzer.app.ui_sandbox --page settings --section about
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import math
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PySide6.QtCore import QObject, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.application_icon import application_icon, install_application_icon
from hmet_analyzer.app.controllers.download_queue_controller import DownloadQueueController
from hmet_analyzer.app.i18n import AppLanguage, LanguageManager, normalize_language
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.navigation.router import Router
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from hmet_analyzer.app.pages.analysis.analysis_workspace import AnalysisWorkspace
from hmet_analyzer.app.pages.project.project_workspace import ProjectWorkspace
from hmet_analyzer.app.qml.page_host import QML_PAGES_DIR, QmlPageHost
from hmet_analyzer.app.shell import ShellController, ShellView
from hmet_analyzer.app.shell.guide_controller import GuideController
from hmet_analyzer.infrastructure.qsettings_onboarding_store import QSettingsOnboardingStore
from hmet_analyzer.app.shell.shell_controller import AUTO_COLLAPSE_BELOW_WIDTH, register_page_motion
from hmet_analyzer.app.shell.shell_view import TOPBAR_HEIGHT
from hmet_analyzer.app.state.app_state import AppSessionState
from hmet_analyzer.app.theme.fonts import (
    configure_qt_font_engine,
    install_application_fonts,
    install_font_substitutions,
    make_ui_font,
    register_bundled_fonts,
)
from hmet_analyzer.app.theme.qss import apply_tokens
from hmet_analyzer.agent.assist import AiAssistServices
from hmet_analyzer.agent.assistant import AssistantChatBackend
from hmet_analyzer.agent.chat import EchoChatBackend
from hmet_analyzer.app.controllers.ai_assist_controller import AiAssistController
from hmet_analyzer.app.viewmodels.custom_import_vm import CustomImportViewModel
from hmet_analyzer.app.viewmodels.settings_vm import SettingsViewModel
from hmet_analyzer.app.ui_sandbox_custom_import import SandboxCustomImportFlow, sandbox_frame_grabber
from hmet_analyzer.app.ui_sandbox_stream_binding import SandboxStreamBindingPort
from hmet_analyzer.app.viewmodels.stream_binding_vm import StreamBindingViewModel
from hmet_analyzer.app.viewmodels.statistics_vm import StatisticsViewModel
from hmet_analyzer.app.viewmodels.welcome_vm import WelcomeViewModel
from hmet_analyzer.app.widgets.workspace_activity_bar import WorkspaceActivityBar
from hmet_analyzer.application.dto.analysis import PreprocessingConfigView, StepState
from hmet_analyzer.application.dto.common import ProgressView, TaskState
from hmet_analyzer.application.dto.sync_preview import PlaybackState
from hmet_analyzer.application.dto.summary_recording import (
    AnalysisSourceArtifactInventoryView,
    AnalysisSourceArtifactView,
    AnalysisSourceDeletionItemView,
    RecordingDeletionPreviewView,
    RecordingDeletionReceiptView,
)
from hmet_analyzer.application.ports.project_port import ProjectView
from hmet_analyzer.application.services.hardware_profile_service import (
    build_adaptive_capability_profile,
)


_DEMO_TOTAL_FRAMES = 450
_DEMO_FPS = 30.0
_DEMO_DURATION_US = int(_DEMO_TOTAL_FRAMES * 1_000_000 / _DEMO_FPS)
_DEMO_WIDTH = 960
_DEMO_HEIGHT = 540


def _make_demo_frame_dto(
    frame_index: int,
    *,
    variant: str = "scene",
    label: str = "Scene Camera",
) -> SimpleNamespace:
    """Render a synthetic 960x540 ARGB32 demo frame for VideoFrameItem."""
    image = QImage(_DEMO_WIDTH, _DEMO_HEIGHT, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # Background sky/road gradient
    grad = QLinearGradient(0, 0, 0, _DEMO_HEIGHT)
    if variant == "external":
        grad.setColorAt(0.0, QColor("#121A26"))
        grad.setColorAt(0.48, QColor("#1D2D3D"))
        grad.setColorAt(0.50, QColor("#161B22"))
        grad.setColorAt(1.0, QColor("#0B0F14"))
    else:
        grad.setColorAt(0.0, QColor("#162336"))
        grad.setColorAt(0.46, QColor("#253952"))
        grad.setColorAt(0.48, QColor("#1E242D"))
        grad.setColorAt(1.0, QColor("#0E131A"))
    painter.fillRect(0, 0, _DEMO_WIDTH, _DEMO_HEIGHT, grad)

    # Perspective road lanes
    t = (frame_index % 60) / 60.0
    painter.setPen(QPen(QColor("#3B4758"), 2))
    painter.drawLine(480, 260, 120, _DEMO_HEIGHT)
    painter.drawLine(480, 260, 840, _DEMO_HEIGHT)

    painter.setPen(QPen(QColor("#FBBF24"), 3, Qt.PenStyle.DashLine))
    painter.drawLine(480, 265 + int(t * 24), 480, _DEMO_HEIGHT)

    # Simulated moving lead vehicle + traffic sign AOI boxes
    sway = int(math.sin(frame_index * 0.06) * 28)
    car_x = 420 + sway
    car_y = 265
    car_w = 120
    car_h = 74

    painter.setPen(QPen(QColor("#38BDF8"), 2))
    painter.setBrush(QColor(56, 189, 248, 42))
    painter.drawRoundedRect(QRectF(car_x, car_y, car_w, car_h), 6, 6)
    painter.setPen(QColor("#E0F2FE"))
    painter.setFont(make_ui_font(point_size=11, weight=QFont.Weight.DemiBold))
    painter.drawText(car_x + 6, car_y - 8, "Lead Vehicle [YOLO26s]")

    sign_x = 710 + int(math.cos(frame_index * 0.04) * 14)
    sign_y = 175
    painter.setPen(QPen(QColor("#F97316"), 2))
    painter.setBrush(QColor(249, 115, 22, 42))
    painter.drawRoundedRect(QRectF(sign_x, sign_y, 76, 76), 6, 6)
    painter.setPen(QColor("#FFEDD5"))
    painter.drawText(sign_x - 8, sign_y - 8, "Traffic Sign")

    # Dashboard silhouette at bottom
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(15, 23, 42, 210))
    painter.drawRoundedRect(QRectF(170, 415, 620, 115), 14, 14)
    painter.setPen(QPen(QColor("#10B981"), 2))
    painter.setBrush(QColor(16, 185, 129, 32))
    painter.drawRoundedRect(QRectF(330, 430, 300, 82), 8, 8)
    painter.setPen(QColor("#A7F3D0"))
    painter.drawText(344, 452, "Dashboard Cluster (AOI)")

    # HUD bar top-left
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(11, 15, 20, 185))
    painter.drawRoundedRect(QRectF(18, 18, 330, 46), 8, 8)
    painter.setPen(QColor("#F8FAFC"))
    painter.setFont(make_ui_font(point_size=11, weight=QFont.Weight.DemiBold, mono=True))
    sec = frame_index / _DEMO_FPS
    painter.drawText(30, 46, f"{label} · Frame {frame_index:04d}/{_DEMO_TOTAL_FRAMES} · {sec:05.2f}s")

    painter.end()
    ptr = image.constBits()
    raw = bytes(ptr[: image.sizeInBytes()]) if hasattr(ptr, "__getitem__") else image.bits().tobytes()
    return SimpleNamespace(
        bgra_bytes=raw,
        width_px=_DEMO_WIDTH,
        height_px=_DEMO_HEIGHT,
        bytes_per_line=image.bytesPerLine(),
        frame_index=frame_index,
        source_width_px=_DEMO_WIDTH,
        source_height_px=_DEMO_HEIGHT,
    )


def _demo_gaze_point(frame_index: int) -> tuple[float, float, bool]:
    gx = 480.0 + math.sin(frame_index * 0.08) * 140.0
    gy = 290.0 + math.cos(frame_index * 0.05) * 70.0
    return (gx, gy, True)


def _demo_presentation(
    frame_index: int,
    *,
    variant: str = "scene",
    label: str = "Scene Camera",
) -> SimpleNamespace:
    frame = _make_demo_frame_dto(frame_index, variant=variant, label=label)
    gaze = _demo_gaze_point(frame_index)
    trail = [_demo_gaze_point(max(0, frame_index - i * 2)) for i in range(6, 0, -1)]
    return SimpleNamespace(
        frame=frame,
        frame_time_us=int(frame_index * 1_000_000 / _DEMO_FPS),
        gaze=gaze,
        gaze_trail=trail,
    )


class _SandboxAnalysisControllerStub(QObject):
    """Minimal signal host matching ShellController's expectations."""

    step_states_updated = Signal(dict)


class _SandboxVideoPlaybackDriver(QObject):
    """Lightweight synthetic frame loop for video-bearing QML ViewModels."""

    def __init__(
        self,
        *,
        on_frame: Any,
        on_state: Any,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_frame = on_frame
        self._on_state = on_state
        self._frame = 24
        self._playing = False
        self._timer = QTimer(self)
        self._timer.setInterval(66)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        self._frame = (self._frame + 2) % _DEMO_TOTAL_FRAMES
        self._on_frame(self._frame)

    def play(self) -> None:
        if not self._playing:
            self._playing = True
            self._on_state(PlaybackState.PLAYING)
            self._timer.start()

    def pause(self) -> None:
        if self._playing:
            self._playing = False
            self._timer.stop()
            self._on_state(PlaybackState.PAUSED)

    def seek(self, frame: int) -> None:
        self._frame = max(0, min(_DEMO_TOTAL_FRAMES - 1, int(frame)))
        self._on_frame(self._frame)

    def step(self, delta: int) -> None:
        self.pause()
        self.seek(self._frame + int(delta))


class SandboxShellAdapter:
    """Routes all shell keys directly without project-locked route guards."""

    def __init__(self, window: "UiSandboxWindow") -> None:
        self._window = window

    @property
    def _bootstrap(self) -> "SandboxBootstrap":
        return self._window.bootstrap

    def open_welcome(self) -> None:
        self._window.router.navigate(PrimaryRoute.WELCOME, force=True)

    def open_project_page(self, index: int) -> None:
        self._window.router.navigate(PrimaryRoute.PROJECT, force=True)
        self._bootstrap.project_workspace.switch_sub_page(index)

    def open_analysis_page(self, index: int) -> None:
        self._window.router.navigate(PrimaryRoute.ANALYSIS, force=True)
        self._bootstrap.analysis_workspace.switch_sub_page(index, force=True)

    def open_statistics(self) -> None:
        self._window.router.navigate(PrimaryRoute.RESULTS, force=True)
        self._bootstrap.results_workspace.switch_sub_page(0)

    def open_export(self) -> None:
        self._window.router.navigate(PrimaryRoute.RESULTS, force=True)
        self._bootstrap.results_workspace.switch_sub_page(3)

    def open_settings(self) -> None:
        self._window.router.navigate(PrimaryRoute.SETTINGS, force=True)

    def open_project_switcher(self) -> None:
        self._window.router.navigate(PrimaryRoute.PROJECT, force=True)
        self._bootstrap.project_workspace.switch_sub_page(3)

    def project_name(self) -> str:
        if self._window.router.current_route == PrimaryRoute.WELCOME:
            return ""
        return self._window.active_project_name

    def project_path(self) -> str:
        if self._window.router.current_route == PrimaryRoute.WELCOME:
            return ""
        return self._window.active_project_path


_SANDBOX_PROJECT_ID = "proj_urban_01"
_DATA_READ_DELAY_MS = 120
_DATA_WRITE_DELAY_MS = 260


def _bytes_from_mb(size_mb: float) -> int:
    return int(round(size_mb * 1024 * 1024))


def _demo_artifact(
    artifact_id: str,
    kind: str,
    name: str,
    size_mb: float,
    files: int,
    created: str,
    *,
    deletable: bool,
    protected: tuple[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "id": artifact_id,
        "kind": kind,
        "name": name,
        "size_mb": size_mb,
        "files": files,
        "created": created,
        "deletable": deletable,
        "protected": protected,
    }


class _SandboxDataManager(QObject):
    """Overview data panel: an in-memory stand-in for the analysis-source Core.

    The panel's reads and deletes arrive as signals. This answers them with the
    real DTOs, built from a small demo state; a delete only edits that state.
    Nothing is read from or written to disk.
    """

    def __init__(self, vm: QObject, recordings: Any, language_manager: Any) -> None:
        super().__init__(vm)
        self._vm = vm
        self._recordings = recordings
        self._language_manager = language_manager
        self._serial = 0
        self._sources: dict[str, list[dict[str, Any]]] = {}
        self._artifacts: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._tokens: dict[tuple[str, str], str] = {}
        for recording in recordings:
            self._seed(str(recording.recording_id))
        vm.recording_delete_menu_requested.connect(self._on_preview_requested)
        vm.source_artifact_inventory_requested.connect(self._on_inventory_requested)
        vm.delete_artifacts_requested.connect(self._on_delete_artifacts)
        vm.delete_sources_requested.connect(self._on_delete_sources)
        vm.delete_recording_requested.connect(self._on_delete_recording)

    def _t(self, english: str, chinese: str) -> str:
        return chinese if str(self._language_manager.language.value).startswith("zh") else english

    def _seed(self, recording_id: str) -> None:
        scene = "original_scene"
        external = f"{recording_id}_external"
        self._sources[recording_id] = [
            {
                "id": scene,
                "name": "Scene camera",
                "kind": "original_scene",
                "status": "ready",
                "core_mb": 412.0,
                "deletable": False,
                "blocked": ("Original scene analysis. Raw video stays protected.", "原始场景受保护，不会删除磁盘原文件。"),
            },
            {
                "id": external,
                "name": "Synced camera #1",
                "kind": "synced_external",
                "status": "ready",
                "core_mb": 96.0,
                "deletable": True,
                "blocked": None,
            },
        ]
        self._artifacts[(recording_id, scene)] = [
            _demo_artifact(
                "vendor_event:original_mk", "vendor_event", "Vendor native markers", 0.1, 1,
                "2026-11-18T09:00:00Z", deletable=False,
                protected=("Vendor native events are protected.", "厂商原生事件受保护。"),
            ),
            _demo_artifact(
                f"{scene}:run_default", "event_run", "I-VT Event detection", 6.1, 3,
                "2026-11-18T09:15:00Z", deletable=True,
            ),
        ]
        self._artifacts[(recording_id, external)] = [
            _demo_artifact(
                f"vendor_event:{external}", "vendor_event", "Vendor native events (projected)", 0.0, 0,
                "2026-11-18T14:00:00Z", deletable=False,
                protected=("Vendor native events belong to the synced source.", "厂商原生事件随同步包受保护。"),
            ),
            _demo_artifact(
                f"{external}:cmp_v3", "aoi_composite_run", "AOI V3 mapping (906/2962)", 64.9, 12,
                "2026-11-19T08:40:00Z", deletable=True,
            ),
            _demo_artifact(
                f"{external}:map_v1", "mapping_version", "AOI review · main v1", 4.2, 2,
                "2026-11-20T10:05:00Z", deletable=True,
            ),
            _demo_artifact(
                f"{external}:epoch_gps", "epoch_v2_revision", "GPS epoch · Highway", 0.8, 3,
                "2026-11-20T11:30:00Z", deletable=True,
            ),
            _demo_artifact(
                f"{external}:stat_1", "statistics_dataset", "Dataset #1", 2.2, 6,
                "2026-11-20T12:15:00Z", deletable=True,
            ),
        ]

    def _source_item(self, recording_id: str, source_id: str) -> dict[str, Any] | None:
        return next((item for item in self._sources.get(recording_id, []) if item["id"] == source_id), None)

    def _bump(self) -> None:
        # Like Core, a change invalidates the confirmation tokens issued before it.
        self._serial += 1
        self._tokens.clear()

    def _preview(self, recording_id: str) -> RecordingDeletionPreviewView:
        sources = tuple(self._source_dto(recording_id, item) for item in self._sources[recording_id])
        return RecordingDeletionPreviewView(
            project_id=_SANDBOX_PROJECT_ID,
            recording_id=recording_id,
            sources=sources,
            can_delete_sources=any(source.deletable for source in sources),
            can_delete_recording=True,
            confirmation_token=f"preview-{self._serial}",
        )

    def _source_dto(self, recording_id: str, item: dict[str, Any]) -> AnalysisSourceDeletionItemView:
        artifacts = self._artifacts.get((recording_id, item["id"]), [])
        owned = sum(artifact["size_mb"] for artifact in artifacts)
        reclaim = sum(artifact["size_mb"] for artifact in artifacts if artifact["deletable"]) if item["deletable"] else 0.0
        return AnalysisSourceDeletionItemView(
            source_id=item["id"],
            display_name=item["name"],
            kind=item["kind"],
            status=item["status"],
            created_at_utc="2026-11-17T09:12:00Z",
            available=True,
            deletable=item["deletable"],
            size_bytes=_bytes_from_mb(item["core_mb"] + owned),
            core_size_bytes=_bytes_from_mb(item["core_mb"]),
            owned_artifact_size_bytes=_bytes_from_mb(owned),
            reclaimable_size_bytes=_bytes_from_mb(reclaim),
            blocked_reasons=(self._t(*item["blocked"]),) if item["blocked"] else (),
        )

    def _inventory(self, recording_id: str, source_id: str) -> AnalysisSourceArtifactInventoryView | None:
        item = self._source_item(recording_id, source_id)
        if item is None:
            return None
        artifacts = self._artifacts.get((recording_id, source_id), [])
        owned = sum(artifact["size_mb"] for artifact in artifacts)
        reclaim = sum(artifact["size_mb"] for artifact in artifacts if artifact["deletable"]) if item["deletable"] else 0.0
        token = None
        if any(artifact["deletable"] for artifact in artifacts):
            token = f"inventory-{self._serial}-{source_id}"
            self._tokens[(recording_id, source_id)] = token
        return AnalysisSourceArtifactInventoryView(
            project_id=_SANDBOX_PROJECT_ID,
            recording_id=recording_id,
            analysis_source_id=source_id,
            source_display_name=item["name"],
            source_kind=item["kind"],
            source_status=item["status"],
            source_created_at_utc="2026-11-17T09:12:00Z",
            source_size_bytes=_bytes_from_mb(item["core_mb"] + owned),
            source_core_size_bytes=_bytes_from_mb(item["core_mb"]),
            source_owned_artifact_size_bytes=_bytes_from_mb(owned),
            reclaimable_size_bytes=_bytes_from_mb(reclaim),
            artifacts=tuple(self._artifact_dto(recording_id, source_id, artifact) for artifact in artifacts),
            blocked_reasons=(self._t(*item["blocked"]),) if item["blocked"] else (),
            can_delete_artifacts=token is not None,
            confirmation_token=token,
        )

    def _artifact_dto(self, recording_id: str, source_id: str, artifact: dict[str, Any]) -> AnalysisSourceArtifactView:
        protected = artifact["protected"]
        return AnalysisSourceArtifactView(
            artifact_id=artifact["id"],
            project_id=_SANDBOX_PROJECT_ID,
            recording_id=recording_id,
            analysis_source_id=source_id,
            kind=artifact["kind"],
            display_name=artifact["name"],
            root_relative_path=f"derived/{artifact['kind']}",
            created_at_utc=artifact["created"],
            file_count=artifact["files"],
            size_bytes=_bytes_from_mb(artifact["size_mb"]),
            deletable=artifact["deletable"],
            protected_reason=self._t(*protected) if protected else None,
        )

    def _on_preview_requested(self, recording_id: str) -> None:
        recording_id = str(recording_id)
        if recording_id not in self._sources:
            return
        QTimer.singleShot(
            _DATA_READ_DELAY_MS,
            lambda: self._vm.show_deletion_preview(recording_id, self._preview(recording_id)),
        )

    def _on_inventory_requested(self, recording_id: str, source_id: str) -> None:
        recording_id, source_id = str(recording_id), str(source_id)
        if self._source_item(recording_id, source_id) is None:
            return
        QTimer.singleShot(_DATA_READ_DELAY_MS, lambda: self._deliver_inventory(recording_id, source_id))

    def _deliver_inventory(self, recording_id: str, source_id: str) -> None:
        inventory = self._inventory(recording_id, source_id)
        if inventory is not None:
            self._vm.show_source_artifact_inventory(recording_id, source_id, inventory)

    def _on_delete_artifacts(self, recording_id: str, source_id: str, artifact_ids: Any, token: str) -> None:
        recording_id, source_id = str(recording_id), str(source_id)
        ids = {str(value) for value in artifact_ids}
        task_id = f"summary_delete_artifacts_{recording_id}_{source_id}"
        self._vm.set_management_operation_started(task_id, "delete_source_artifacts")
        QTimer.singleShot(
            _DATA_WRITE_DELAY_MS,
            lambda: self._finish_delete_artifacts(task_id, recording_id, source_id, ids, token),
        )

    def _finish_delete_artifacts(
        self, task_id: str, recording_id: str, source_id: str, ids: set[str], token: str
    ) -> None:
        key = (recording_id, source_id)
        if not token or token != self._tokens.get(key):
            message = self._t("The history changed. Select the source again.", "历史已变化，请重新选择数据源。")
            self._vm.set_management_operation_failed(task_id, SimpleNamespace(message=message))
            return
        current = self._artifacts.get(key, [])
        removed = [artifact for artifact in current if artifact["id"] in ids and artifact["deletable"]]
        self._artifacts[key] = [artifact for artifact in current if artifact not in removed]
        self._bump()
        receipt = RecordingDeletionReceiptView(
            operation_id=task_id,
            project_id=_SANDBOX_PROJECT_ID,
            recording_id=recording_id,
            status="deleted",
            deleted_artifact_ids=tuple(artifact["id"] for artifact in removed),
            deleted_artifact_count=len(removed),
            reclaimed_bytes=_bytes_from_mb(sum(artifact["size_mb"] for artifact in removed)),
        )
        self._vm.set_management_operation_succeeded(task_id, receipt)
        # Same order as SummaryRecordingController: it re-reads the source at once and
        # reloads the summary in the background; the panel follows that reload.
        QTimer.singleShot(_DATA_READ_DELAY_MS // 2, lambda: self._deliver_inventory(recording_id, source_id))
        QTimer.singleShot(_DATA_READ_DELAY_MS * 2, lambda: self._vm.set_summary_recordings(self._recordings))

    def _on_delete_sources(self, recording_id: str, source_ids: Any, _cascade: bool) -> None:
        recording_id = str(recording_id)
        ids = {str(value) for value in source_ids}
        task_id = f"summary_delete_sources_{recording_id}"
        self._vm.set_management_operation_started(task_id, "delete_sources")
        QTimer.singleShot(_DATA_WRITE_DELAY_MS, lambda: self._finish_delete_sources(task_id, recording_id, ids))

    def _finish_delete_sources(self, task_id: str, recording_id: str, ids: set[str]) -> None:
        items = self._sources.get(recording_id, [])
        removed = [item for item in items if item["id"] in ids and item["deletable"]]
        if not removed:
            message = self._t("This source can't be deleted.", "无法删除此数据源。")
            self._vm.set_management_operation_failed(task_id, SimpleNamespace(message=message))
            return
        self._sources[recording_id] = [item for item in items if item not in removed]
        for item in removed:
            self._artifacts.pop((recording_id, item["id"]), None)
        self._bump()
        receipt = RecordingDeletionReceiptView(
            operation_id=task_id,
            project_id=_SANDBOX_PROJECT_ID,
            recording_id=recording_id,
            status="deleted",
            deleted_source_ids=tuple(item["id"] for item in removed),
            reclaimed_bytes=_bytes_from_mb(sum(item["core_mb"] for item in removed)),
        )
        self._vm.set_management_operation_succeeded(task_id, receipt)
        self._vm.set_summary_recordings(self._recordings)

    def _on_delete_recording(self, recording_id: str, token: str) -> None:
        recording_id = str(recording_id)
        task_id = f"summary_delete_recording_{recording_id}"
        self._vm.set_management_operation_started(task_id, "delete_recording")
        QTimer.singleShot(_DATA_WRITE_DELAY_MS, lambda: self._finish_delete_recording(task_id, recording_id, token))

    def _finish_delete_recording(self, task_id: str, recording_id: str, token: str) -> None:
        if not token:
            return
        self._recordings = [r for r in self._recordings if str(r.recording_id) != recording_id]
        self._sources.pop(recording_id, None)
        self._bump()
        receipt = RecordingDeletionReceiptView(
            operation_id=task_id,
            project_id=_SANDBOX_PROJECT_ID,
            recording_id=recording_id,
            status="trashed",
        )
        self._vm.set_management_operation_succeeded(task_id, receipt)
        self._vm.set_summary_recordings(self._recordings)


class _SandboxModelError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _SandboxLocalModelManager:
    """Fake local model manager: no process, a demo answer after about 1.5 s (sandbox only)."""

    def __init__(self) -> None:
        self.stopped: list[str] = []
        # After a Settings test or Start the fake model counts as running, so switching AI
        # assist off shows the confirmation (as with a real llama-server).
        self._running = False
        self._embed_running = False
        self.keep_loaded = False
        self.chat_ctx_tokens = 8192
        # HMET_SANDBOX_MODEL_FAIL=1 makes Start fail, to see the failed state.
        self._fail = os.environ.get("HMET_SANDBOX_MODEL_FAIL", "").strip() == "1"

    def set_chat_ctx_tokens(self, ctx_tokens: int) -> None:
        self.chat_ctx_tokens = int(ctx_tokens)

    def set_keep_loaded(self, keep: bool) -> None:
        self.keep_loaded = bool(keep)

    def ensure_chat(self, model_path, cap_mib: int, *, ctx_tokens=None) -> SimpleNamespace:
        time.sleep(1.5)
        if self._fail:
            raise _SandboxModelError("timeout")
        self._running = True
        return SimpleNamespace(
            base_url="", api_key="", n_gpu_layers=29, offload_all=False, layer_count=36,
            est_vram_mib=2290, measured_vram_mib=2301, restarted_for_cap=False,
        )

    def ensure_embedding(self, model_path, cap_mib: int) -> SimpleNamespace:
        time.sleep(0.4)
        self._embed_running = True
        return SimpleNamespace(n_gpu_layers=0, est_vram_mib=0, measured_vram_mib=None)

    def chat(self, messages, **kwargs) -> dict:
        time.sleep(0.9)
        question = str(messages[-1].get("content", "")) if messages else ""
        if question == "What does an eye tracker measure?":
            content = "An eye tracker measures where a person looks and for how long."
        else:
            content = f"(Sandbox model) A real local model answers “{question}” here."
        return {
            "content": content,
            "finish_reason": "stop",
            "usage": {},
            "timings": {"predicted_per_second": 18.4},
        }

    def stop(self, reason: str) -> None:
        self.stopped.append(reason)
        self._running = False
        self._embed_running = False

    def status(self) -> dict:
        return {"running": self._running, "embedding": {"running": self._embed_running}}

    def try_status(self) -> dict:
        return self.status()

    def install_gpu_hook(self) -> None:
        return None

    def shutdown(self) -> None:
        self._running = False
        self._embed_running = False


class _SandboxDownloader(QObject):
    """Simulated batch downloader: timers only, no network and no files.

    Each item takes 1-4 s; an unknown size (0) reports a total of 0 while the
    bytes still climb, then 600 ms of verifying and extracting.  With
    ``HMET_SANDBOX_FAIL_ONCE=1`` the first item fails with ``network_error``
    halfway, so retry can be tried.
    """

    bytes_changed = Signal(str, str, object, object)
    result = Signal(str, bool, str, str)

    _TICK_MS = 100
    _UNKNOWN_SIZE_TARGET_BYTES = 60 * 1024 * 1024

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fail_once = os.environ.get("HMET_SANDBOX_FAIL_ONCE", "").strip() == "1"
        self._failed_once = False
        self._key = ""
        self._total = 0
        self._target = 0
        self._phase = ""
        self._elapsed_ms = 0
        self._download_ms = 1000
        self._cancel = False
        self._fail_now = False
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._tick)

    def start(self, item: Any) -> bool:
        if self._key:
            return False
        size = int(getattr(item, "size_bytes", 0) or 0)
        self._key = str(item.key)
        self._total = size
        self._target = size if size > 0 else self._UNKNOWN_SIZE_TARGET_BYTES
        self._phase = "downloading"
        self._elapsed_ms = 0
        self._cancel = False
        # Fixed per key, so repeated runs look the same.
        self._download_ms = 1000 + (sum(ord(ch) for ch in self._key) * 37) % 3000
        self._fail_now = self._fail_once and not self._failed_once
        if self._fail_now:
            self._failed_once = True
        self._timer.start()
        self.bytes_changed.emit(self._key, "downloading", 0, self._total)
        return True

    def cancel(self) -> bool:
        if not self._key:
            return False
        self._cancel = True
        return True

    def _tick(self) -> None:
        self._elapsed_ms += self._TICK_MS
        if self._cancel:
            self._finish(False, "cancelled", "Download cancelled by user.")
            return
        if self._phase == "downloading":
            fraction = min(1.0, self._elapsed_ms / float(self._download_ms))
            if self._fail_now and fraction >= 0.5:
                self._finish(False, "network_error", "Simulated network interruption (sandbox).")
                return
            self.bytes_changed.emit(self._key, "downloading", int(self._target * fraction), self._total)
            if fraction >= 1.0:
                self._phase = "verifying"
                self._elapsed_ms = 0
            return
        if self._phase == "verifying" and self._elapsed_ms >= 300:
            self._phase = "extracting"
            self._elapsed_ms = 0
        if self._phase == "verifying":
            self.bytes_changed.emit(self._key, "verifying", self._target, self._total)
            return
        self.bytes_changed.emit(self._key, "extracting", self._target, self._total)
        if self._elapsed_ms >= 300:
            self._finish(True, "ok", "Downloaded and verified (sandbox).")

    def _finish(self, ok: bool, reason: str, message: str) -> None:
        key = self._key
        self._timer.stop()
        self._key = ""
        self._phase = ""
        self.result.emit(key, ok, reason, message)


class SandboxBootstrap(QObject):
    """Pure-UI workspace assembly without Core engine or disk I/O."""

    def _build_sandbox_ai_services(self) -> AiAssistServices:
        manager = _SandboxLocalModelManager()
        return AiAssistServices(
            local_models=manager,
            knowledge=None,
            custom_import=SandboxCustomImportFlow(),
            chat=AssistantChatBackend(manager, fallback=EchoChatBackend()),
        )

    def _sandbox_local_models(self) -> Any:
        services = self.ai_assist.services
        return services.local_models if services is not None else None

    def _on_ai_assist_changed(self, enabled: bool) -> None:
        """Same wiring as the app's bootstrap: the wizard exists only while AI assist is on."""
        import tempfile

        services = self.ai_assist.services
        new_project_vm = self.project_workspace.overview_page.vm
        if services is None:
            new_project_vm.set_custom_import(None)
            old_vm, self.custom_import_vm = self.custom_import_vm, None
            if old_vm is not None:
                old_vm.cancel()
                old_vm.deleteLater()
        elif self.custom_import_vm is None:
            # Spot-check pictures go to the process temp folder.
            self.custom_import_vm = CustomImportViewModel(
                services.custom_import,
                frame_grabber=sandbox_frame_grabber,
                work_dir=Path(tempfile.gettempdir()) / "hmet_sandbox_custom_import",
                folder_picker=lambda _current: "F:/HMET_Demo/Neon_Pilot/2026-12-01_P01",
                parent=self,
            )
            new_project_vm.set_custom_import(self.custom_import_vm)
        settings_vm = getattr(self, "settings_vm", None)
        if settings_vm is not None:
            settings_vm.set_ai_assist_state(bool(enabled))
        external_mcp = getattr(self, "external_mcp", None)
        if external_mcp is not None:
            external_mcp.set_ai_enabled(bool(enabled))

    def _refresh_sandbox_streams(self) -> None:
        """Copy the fake port's stream states onto the demo rows and redraw the overview."""
        for item in self.summary_recordings:
            for key, value in self.stream_binding_port.summary_fields(item.recording_id).items():
                setattr(item, key, value)
        self.project_workspace.summary_overview_page.vm.set_summary_recordings(self.summary_recordings)

    def __init__(self, initial_lang: str = "en", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.language_manager = LanguageManager()
        if initial_lang.lower().startswith("zh"):
            self.language_manager.set_language(AppLanguage.CHINESE)
        else:
            self.language_manager.set_language(AppLanguage.ENGLISH)

        self.state = AppSessionState()
        self.analysis_controller = _SandboxAnalysisControllerStub(self)
        self.stack = QStackedWidget()
        self.router = Router(self.stack)
        self.router.set_project_active(True)

        sandbox_qsettings = QSettings("HMET_Sandbox", "UI_Sandbox")
        self.welcome_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "WelcomePage.qml",
            WelcomeViewModel(settings=sandbox_qsettings),
        )
        self.project_workspace = ProjectWorkspace()
        self.analysis_workspace = AnalysisWorkspace(
            language_manager=self.language_manager,
            summary_view_model=self.project_workspace.summary_overview_page.vm,
        )

        self.results_workspace = QmlPageHost(
            None,
            QML_PAGES_DIR / "StatisticsPage.qml",
            StatisticsViewModel(),
        )

        self.sandbox_downloader = _SandboxDownloader(self)
        self.download_queue = DownloadQueueController(
            start=self.sandbox_downloader.start,
            cancel=self.sandbox_downloader.cancel,
            parent=self,
        )
        self.sandbox_downloader.bytes_changed.connect(self.download_queue.on_bytes)
        # Connected before the queue, so the link exists when the queue reports the state change.
        self.sandbox_downloader.result.connect(self._on_sandbox_download_result)
        self.sandbox_downloader.result.connect(self.download_queue.on_result)

        # AI assist switch on fakes: no process, echo chat, fake custom import flow. Starts on.
        self.custom_import_vm: CustomImportViewModel | None = None
        self.ai_assist = AiAssistController(self._build_sandbox_ai_services, parent=self)
        self.ai_assist.enabledChanged.connect(self._on_ai_assist_changed)
        settings_vm = SettingsViewModel(
            self.language_manager,
            engine_storage_path="F:/HMET_Demo_Workspace/projects",
            download_queue=self.download_queue,
            consent_recorder=lambda record: None,
            local_model_manager_provider=self._sandbox_local_models,
            ai_assist_switch=self.ai_assist.set_enabled,
            ai_assist_running_work=self.ai_assist.running_work,
        )
        self.settings_vm = settings_vm
        # External connection card with a stand-in that opens no port.
        from hmet_analyzer.app.ui_sandbox_external_mcp import SandboxExternalMcp
        from hmet_analyzer.app.viewmodels.external_mcp_vm import ExternalMcpViewModel

        self.external_mcp = SandboxExternalMcp(self)
        self.external_mcp.set_ai_enabled(self.ai_assist.enabled)
        settings_vm.set_external_mcp(ExternalMcpViewModel(self.external_mcp, settings_vm))
        settings_vm.language = self.language_manager.language.value
        settings_vm._dirty = False
        settings_vm.set_demo_hardware_snapshot()
        # Runtime and two models count as downloaded, so Start can be tried in the sandbox.
        settings_vm.set_demo_assistant_state(
            installed_llm_keys=("qwen35_4b_q4_k_m", "embeddinggemma2_q8_0"), runtime_installed=True
        )
        self.hardware_snapshot = SimpleNamespace(
            cpu=SimpleNamespace(label="CPU", value="12th Gen Intel Core i7-12700K", status="ok", detail=""),
            ram_total=SimpleNamespace(label="System RAM", value="64.00 GiB", status="ok", detail=""),
            gpu=SimpleNamespace(label="GPU", value="NVIDIA GeForce RTX 4090", status="ok", detail=""),
            gpu_memory=SimpleNamespace(label="VRAM", value="24564 MiB / 21840 MiB", status="ok", detail=""),
            torch=SimpleNamespace(label="PyTorch", value="2.5.1+cu121", status="ok", detail=""),
            cuda_runtime=SimpleNamespace(label="CUDA runtime", value="Available (cuda:0)", status="ok", detail=""),
            ffmpeg=SimpleNamespace(label="FFmpeg", value="ffmpeg 7.0.2 (PATH)", status="ok", detail=""),
            probed_at_utc="2026-11-18 10:15:00 UTC (Sandbox Demo)",
            cpu_logical_cores=20,
            ram_total_gib=64.0,
            gpu_vram_total_mib=24564,
            cuda_available=True,
            cuda_compute_capability=(8, 9),
        )
        self.adaptive_profile = build_adaptive_capability_profile(self.hardware_snapshot)
        self.analysis_workspace.aoi_page.vm.set_adaptive_capability_profile(self.adaptive_profile)
        self.analysis_workspace.sync_preview_page.vm.set_adaptive_capability_profile(self.adaptive_profile)
        self.settings_workspace = QmlPageHost(
            None,
            QML_PAGES_DIR / "SettingsPage.qml",
            settings_vm,
        )
        settings_vm.bind_engine(self.settings_workspace.engine())

        for route, page in (
            (PrimaryRoute.WELCOME, self.welcome_page),
            (PrimaryRoute.PROJECT, self.project_workspace),
            (PrimaryRoute.ANALYSIS, self.analysis_workspace),
            (PrimaryRoute.RESULTS, self.results_workspace),
            (PrimaryRoute.SETTINGS, self.settings_workspace),
        ):
            self.router.register_route(route, self.stack.addWidget(page))

        self._populate_demo_state()

    def _on_sandbox_download_result(self, key: str, ok: bool, _reason: str, _message: str) -> None:
        """A simulated success leaves a fake link, so the row shows as ready."""
        if not ok:
            return
        vm = self.settings_vm
        if key.startswith("third_party:"):
            component_id = key.split(":", 1)[1]
            vm._third_party_links[component_id] = SimpleNamespace(
                path=f"F:/HMET_Demo_Workspace/libraries/{component_id}",
                revision="",
                installed_at_utc="",
            )
            return
        vm._model_links[key] = SimpleNamespace(
            path=f"F:/HMET_Demo_Workspace/assets/{key.split(':', 1)[-1]}",
            sha256_verified=True,
            linked_at_utc="",
        )

    def _populate_demo_state(self) -> None:
        now = datetime(2026, 11, 18, 9, 30, tzinfo=timezone.utc)
        demo_projects = [
            ProjectView(
                project_id="proj_urban_01",
                name="Urban_Driving_Demo_v01",
                description="Simulated urban intersection & highway gaze study",
                created_at_utc=now,
                recording_count=4,
                project_path="F:/HMET_Demo_Workspace/projects/Urban_Driving_Demo_v01",
            ),
            ProjectView(
                project_id="proj_indoor_02",
                name="Indoor_Navigation_AIS",
                description="Indoor wayfinding with AIS Class 4 glasses",
                created_at_utc=now,
                recording_count=6,
                project_path="F:/HMET_Demo_Workspace/projects/Indoor_Navigation_AIS",
            ),
            ProjectView(
                project_id="proj_highway_03",
                name="Highway_Assist_SolGlasses",
                description="Dual-camera ADAS monitoring dataset",
                created_at_utc=now,
                recording_count=3,
                project_path="F:/HMET_Demo_Workspace/projects/Highway_Assist_SolGlasses",
            ),
        ]

        # 1. Welcome page
        self.welcome_page.vm.set_demo_recent_projects(
            [
                {
                    "index": str(i),
                    "name": p.name,
                    "initials": p.name[:2].upper(),
                    "path": p.project_path or "",
                    "date": "Nov 18",
                }
                for i, p in enumerate(demo_projects)
            ]
        )

        # 2. Project selection & overview & recordings
        self.project_workspace.project_selection_page.set_projects(
            demo_projects,
            active_project_id="proj_urban_01",
        )
        self.project_workspace.overview_page.set_default_workspace_root(
            "F:/HMET_Demo_Workspace/projects"
        )
        # AI assist on: creates the custom device wizard (X1) on a fake flow, the echo chat and
        # the fake model manager. Settings can switch it off and on again.
        self.ai_assist.set_enabled(True)

        demo_recordings = [
            SimpleNamespace(
                recording_id="rec_01",
                display_name="REC-01_Day_Highway",
                subject_id="S01",
                duration_text="00:15.0",
                status="ready",
                adapter_id="ais_class4",
                created_at_utc="2026-11-18T09:12:00Z",
                gaze_rows_total=9_420,
                scene_frames_total=_DEMO_TOTAL_FRAMES,
                event_status="completed",
                event_summary="342 fixations · I-VT",
                sync_status="completed",
                sync_summary="offset +0.125s · 94%",
                mapping_status="published",
                mapping_summary="4 AOIs · 91% mapped",
                epoch_status="finalized",
                epoch_summary="4 intervals · finalized",
                gaze_valid_pct=94.2,
            ),
            SimpleNamespace(
                recording_id="rec_02",
                display_name="REC-02_City_Intersection",
                subject_id="S02",
                duration_text="00:15.0",
                status="ready",
                adapter_id="ais_class4",
                created_at_utc="2026-11-18T09:18:00Z",
                gaze_rows_total=8_910,
                scene_frames_total=_DEMO_TOTAL_FRAMES,
                event_status="completed",
                event_summary="298 fixations · I-VT",
                sync_status="completed",
                sync_summary="offset -0.040s · 91%",
                mapping_status="attention",
                mapping_summary="3 low-score fixations",
                epoch_status="done",
                epoch_summary="3 intervals · draft",
                gaze_valid_pct=89.5,
            ),
            SimpleNamespace(
                recording_id="rec_03",
                display_name="REC-03_Night_Arterial",
                subject_id="S03",
                duration_text="00:15.0",
                status="ready",
                adapter_id="sol_glasses",
                created_at_utc="2026-11-18T09:24:00Z",
                gaze_rows_total=9_180,
                scene_frames_total=_DEMO_TOTAL_FRAMES,
                event_status="completed",
                event_summary="315 fixations · I-VT",
                sync_status="ready",
                sync_summary="pending MASt3R",
                mapping_status="completed",
                mapping_summary="4 AOIs · 88% mapped",
                epoch_status="pending",
                epoch_summary="unlabelled",
                gaze_valid_pct=92.1,
            ),
            SimpleNamespace(
                recording_id="rec_04",
                display_name="REC-04_Parking_Lot",
                subject_id="S04",
                duration_text="00:15.0",
                status="imported",
                adapter_id="sol_glasses",
                created_at_utc="2026-11-18T09:29:00Z",
                gaze_rows_total=7_640,
                scene_frames_total=_DEMO_TOTAL_FRAMES,
                event_status="ready",
                event_summary="ready for detection",
                sync_status="none",
                sync_summary="no external video",
                mapping_status="none",
                mapping_summary="not mapped",
                epoch_status="pending",
                epoch_summary="unlabelled",
                gaze_valid_pct=84.0,
            ),
        ]

        overview_vm = self.project_workspace.summary_overview_page.vm
        overview_vm.set_project(
            {
                "name": "Urban_Driving_Demo_v01",
                "adapter_id": "ais_class4",
                "source_parent": "F:/HMET_Demo_Workspace/raw_recordings",
                "analysis_root": "F:/HMET_Demo_Workspace/projects/Urban_Driving_Demo_v01",
                "description": "UI Sandbox demo project (zero Core engine loaded)",
            }
        )
        # Stream binding (U2) on a fake port: the same states as the demo's layout A.
        self.stream_binding_port = SandboxStreamBindingPort(
            {item.recording_id: item.subject_id.replace("S", "P") for item in demo_recordings}
        )
        for rid, role, status, file_name, stale in (
            ("rec_01", "gps", "native", "gps.csv", ()),
            ("rec_01", "imu", "native", "imu.csv", ()),
            ("rec_01", "markers", "bound", "events_P01.csv", ()),
            ("rec_01", "external_video", "bound", "GoPro_0412.MP4", ()),
            ("rec_02", "gps", "bound", "gps_old.csv", ("gps_epochs",)),
            ("rec_02", "imu", "native", "imu.csv", ()),
            ("rec_02", "external_video", "bound", "GoPro_0413.MP4", ()),
            ("rec_03", "imu", "native", "imu.csv", ()),
            ("rec_04", "gps", "broken", "Loc_P04.csv", ()),
            ("rec_04", "markers", "detached", "", ()),
        ):
            self.stream_binding_port.seed(rid, role, status, file_name, stale)
        self.stream_binding_vm = StreamBindingViewModel(
            self.stream_binding_port,
            file_picker=lambda _caption, _filter: "F:/HMET_Demo/External/GoPro_0415.MP4",
            parent=self,
        )
        self.summary_recordings = demo_recordings
        self._refresh_sandbox_streams()
        overview_vm.set_stream_binding(self.stream_binding_vm)
        self.stream_binding_vm.streamsChanged.connect(lambda _rid: self._refresh_sandbox_streams())
        overview_vm._recent_activity = [
            {"title": "AOI Mapping V3 finished on REC-01", "detail": "2m ago", "status": "done"},
            {"title": "I-VT Event Detection finished (3 runs)", "detail": "8m ago", "status": "done"},
            {"title": "REC-02 has 3 low-score fixations for review", "detail": "Review", "status": "attention"},
        ]
        overview_vm.activityChanged.emit()

        self.project_workspace.recordings_page.vm.set_recordings(demo_recordings)

        # 3. Import page
        import_vm = self.project_workspace.import_page.vm
        import_vm._adapters = [
            {"text": "Sol Glasses (sol_glasses)", "value": "sol_glasses"},
            {"text": "AIS Glasses (ais_class4)", "value": "ais_class4"},
            {"text": "MindLink (mindlink)", "value": "mindlink"},
            {"text": "Auto-detect (auto)", "value": "auto"},
        ]
        import_vm.sourcePath = "F:/HMET_Demo_Workspace/raw_recordings/REC-05_Sample"
        import_vm.set_inspection_results(
            SimpleNamespace(matched=True, adapter_id="ais_class4", confidence=0.98, blocking_issues=())
        )

        # 4. Analysis pages: shared demo source
        demo_source = SimpleNamespace(
            project_id="proj_urban_01",
            recording_id="rec_01",
            analysis_source_id="original_scene",
            total_frames=_DEMO_TOTAL_FRAMES,
            fps=_DEMO_FPS,
            duration_us=_DEMO_DURATION_US,
            video_sha256="demo_sha256_0001",
        )
        demo_aois = [
            {"aoi_id": "aoi_dash", "display_name": "Dashboard Cluster", "source_kind": "Similarity", "subtitle": "Frame anchor · 48 hits"},
            {"aoi_id": "aoi_mirror", "display_name": "Rear-View Mirror", "source_kind": "Similarity", "subtitle": "Photo anchor · 22 hits"},
            {"aoi_id": "aoi_car", "display_name": "Lead Vehicle", "source_kind": "Pretrained YOLO", "subtitle": "BDD100K car/truck · 115 hits"},
            {"aoi_id": "aoi_sign", "display_name": "Traffic Sign", "source_kind": "Pretrained YOLO", "subtitle": "BDD100K traffic sign · 37 hits"},
        ]
        demo_events = [
            {"event_type": "fixation", "start_s": 0.4, "end_s": 1.1, "aoi_name": "Lead Vehicle"},
            {"event_type": "saccade", "start_s": 1.1, "end_s": 1.25, "amplitude_deg": 4.2, "peak_velocity_deg_s": 210.0},
            {"event_type": "fixation", "start_s": 1.25, "end_s": 2.3, "aoi_name": "Dashboard Cluster"},
            {"event_type": "saccade", "start_s": 2.3, "end_s": 2.48, "amplitude_deg": 7.8, "peak_velocity_deg_s": 340.0},
            {"event_type": "fixation", "start_s": 2.48, "end_s": 3.8, "aoi_name": "Traffic Sign"},
            {"event_type": "blink", "start_s": 3.85, "end_s": 4.02},
            {"event_type": "fixation", "start_s": 4.1, "end_s": 5.6, "aoi_name": "Lead Vehicle"},
            {"event_type": "saccade", "start_s": 5.6, "end_s": 5.75, "amplitude_deg": 5.4, "peak_velocity_deg_s": 265.0},
            {"event_type": "fixation", "start_s": 5.75, "end_s": 7.4, "aoi_name": "Rear-View Mirror"},
            {"event_type": "fixation", "start_s": 7.6, "end_s": 9.8, "aoi_name": "Lead Vehicle"},
            {"event_type": "blink", "start_s": 9.9, "end_s": 10.05},
            {"event_type": "fixation", "start_s": 10.2, "end_s": 12.6, "aoi_name": "Dashboard Cluster"},
            {"event_type": "saccade", "start_s": 12.6, "end_s": 12.78, "amplitude_deg": 6.1, "peak_velocity_deg_s": 295.0},
            {"event_type": "fixation", "start_s": 12.78, "end_s": 14.5, "aoi_name": "Lead Vehicle"},
        ]

        demo_stage_rows = [
            {
                "recording_id": "rec_01",
                "event_run_count": 1,
                "native_events_available": True,
                "available_source_count": 2,
                "external_video_status": "detected",
                "mapping_status": "published",
                "epoch_status": "finalized",
                "gaze_valid_percent": 94.2,
                "gaze_rows_total": 9420,
            },
            {
                "recording_id": "rec_02",
                "event_run_count": 1,
                "native_events_available": True,
                "available_source_count": 2,
                "external_video_status": "detected",
                "mapping_status": "mapped",
                "epoch_status": "draft",
                "gaze_valid_percent": 89.5,
                "gaze_rows_total": 8910,
            },
            {
                "recording_id": "rec_03",
                "event_run_count": 0,
                "native_events_available": True,
                "available_source_count": 1,
                "external_video_status": "detected",
                "mapping_status": "none",
                "epoch_status": "none",
                "gaze_valid_percent": 92.1,
                "gaze_rows_total": 9180,
            },
            {
                "recording_id": "rec_04",
                "event_run_count": 0,
                "native_events_available": False,
                "available_source_count": 1,
                "external_video_status": "not_detected",
                "mapping_status": "none",
                "epoch_status": "none",
                "gaze_valid_percent": 84.0,
                "gaze_rows_total": 7640,
            },
        ]

        # Events VM
        events_vm = self.analysis_workspace.event_detection_page.vm
        events_vm.set_recording_choices(demo_recordings, selected_recording_id="rec_01")
        events_vm.set_recording_stage_statuses(demo_stage_rows)
        events_vm.set_scene_video_source(demo_source)
        events_vm.set_detectors(
            [
                {"detector_id": "ivt_spatial", "display_name": "2D Spatial Velocity I-VT"},
                {"detector_id": "ivt_angular", "display_name": "3D Angular Velocity I-VT"},
                {"detector_id": "vendor", "display_name": "Device Native Events"},
            ]
        )
        events_vm.set_preprocessing_methods(
            [
                {
                    "stage": "validity",
                    "method_id": "gaze_valid",
                    "display_name": "Gaze validity flag",
                    "available": True,
                    "parameters": (),
                },
                {
                    "stage": "smoothing",
                    "method_id": "median",
                    "display_name": "Median filter",
                    "available": True,
                    "parameters": (
                        {"name": "window_ms", "label": "Window length", "kind": "int", "unit": "ms", "default": 20, "minimum": 1, "maximum": 200, "required": True},
                    ),
                },
                {
                    "stage": "smoothing",
                    "method_id": "one_euro",
                    "display_name": "One Euro filter",
                    "available": True,
                    "parameters": (
                        {"name": "min_cutoff", "label": "Min cutoff", "kind": "float", "unit": "Hz", "default": 1.0, "required": True},
                    ),
                },
                {
                    "stage": "smoothing",
                    "method_id": "savitzky_golay",
                    "display_name": "Savitzky-Golay",
                    "available": True,
                    "parameters": (
                        {"name": "window_ms", "label": "Window length", "kind": "int", "unit": "ms", "default": 60, "minimum": 1, "maximum": 1000, "required": True},
                        {"name": "poly_order", "label": "Polynomial order", "kind": "int", "default": 2, "minimum": 1, "maximum": 5, "required": False},
                    ),
                },
                {
                    "stage": "interpolation",
                    "method_id": "linear",
                    "display_name": "Linear interpolation",
                    "available": True,
                    "parameters": (
                        {"name": "max_gap_ms", "label": "Maximum gap", "kind": "int", "unit": "ms", "default": 100, "minimum": 1, "maximum": 500, "required": True},
                    ),
                },
            ]
        )
        events_vm.set_config_from_draft(PreprocessingConfigView())
        events_vm.set_visual_event_runs(
            events_vm._project_id,
            "rec_01",
            [
                {"event_run_id": "evt_ivt_01", "label": "I-VT Spatial · 2026-11-18 (342 fix)"},
                {"event_run_id": "evt_vendor_01", "label": "Vendor Native · AIS Class 4"},
            ],
            preferred_run_id="evt_ivt_01",
        )
        events_vm.set_events(demo_events)
        events_vm._fixation_count = 342
        events_vm._saccade_count = 318
        events_vm._blink_count = 24
        events_vm._median_fix_ms = 248
        events_vm._mean_fix_ms = 294
        events_vm._hist_bins = [12, 34, 68, 82, 54, 38, 22, 14, 9, 5, 3, 1]
        events_vm.resultsChanged.emit()
        events_vm.set_scene_playback_state(PlaybackState.PAUSED)
        events_vm.set_scene_frame_presentation(_demo_presentation(24, label="Events · Scene"))

        # Sync VM
        sync_vm = self.analysis_workspace.sync_preview_page.vm
        sync_vm.set_recordings(demo_recordings, selected_recording_id="rec_01")
        sync_vm.set_recording_stage_statuses(demo_stage_rows)
        sync_vm.set_source(demo_source)
        sync_vm.set_sync_pair(
            SimpleNamespace(
                project_id="proj_urban_01",
                recording_id="rec_01",
                action=demo_source,
                availability="available",
            )
        )
        sync_vm.set_event_sources(
            [{"source_id": "evt_ivt_01", "source_kind": "event_run", "display_label": "I-VT Spatial (342 fix)"}],
            recording_id="rec_01",
        )
        sync_vm.set_playback_state(PlaybackState.PAUSED)
        sync_vm.set_external_playback_state(PlaybackState.PAUSED)
        sync_vm.set_presentation(_demo_presentation(24, variant="scene", label="Sync · Scene"))
        sync_vm.set_external_presentation(_demo_presentation(28, variant="external", label="Sync · External"))

        # AOI Define VM
        aoi_define_vm = self.analysis_workspace.aoi_page.vm
        aoi_define_vm.set_recordings(demo_recordings, selected_recording_id="rec_01")
        aoi_define_vm.set_recording_stage_statuses(demo_stage_rows)
        aoi_define_vm.set_analysis_sources_by_recording(
            {
                "rec_01": (
                    SimpleNamespace(source_id="original_scene", kind="original_scene", display_name="Original scene", available=True, video_file_name="scenevideo.mp4"),
                    SimpleNamespace(source_id="sync:demo_1", kind="synced_external", display_name="External synced", available=True,
                                    created_at_utc="2026-11-28T06:41:00Z", video_file_name="GX010245.MP4"),
                    SimpleNamespace(source_id="sync:demo_1b", kind="synced_external", display_name="External synced", available=True,
                                    created_at_utc="2026-12-02T02:15:00Z", video_file_name="GX010245.MP4"),
                ),
                "rec_02": (
                    SimpleNamespace(source_id="original_scene", kind="original_scene", display_name="Original scene", available=True),
                    SimpleNamespace(source_id="sync:demo_2", kind="synced_external", display_name="External synced", available=True),
                ),
            }
        )
        aoi_define_vm.set_aois(demo_aois)
        aoi_define_vm.set_event_run_options(
            [{"event_run_id": "evt_ivt_01", "label": "I-VT Spatial (342 fix)"}],
            selected_run_id="evt_ivt_01",
        )
        aoi_define_vm.set_source(demo_source)
        aoi_define_vm.set_events(demo_events)
        aoi_define_vm.set_playback_state(PlaybackState.PAUSED)
        aoi_define_vm.set_frame_presentation(_demo_presentation(24, label="AOI Define"))

        # AOI Review VM
        from hmet_analyzer.app.viewmodels.aoi_define_vm import MappingAvailabilityState

        aoi_review_vm = self.analysis_workspace.aoi_review_page.vm
        aoi_review_vm.set_mapping_runs_by_recording(
            {
                "rec_01": ("run_01",),
                "rec_02": ("run_02",),
                "rec_03": (),
            }
        )
        aoi_review_vm.set_mapping_availability_state(MappingAvailabilityState.READY)
        aoi_review_vm.set_recordings(demo_recordings, selected_recording_id="rec_01")
        aoi_review_vm.set_recording_stage_statuses(demo_stage_rows)
        aoi_review_vm.set_aois(demo_aois)
        aoi_review_vm.selectAoi("aoi_car")
        aoi_review_vm.set_source(demo_source)
        aoi_review_vm.set_review_version_history(
            [
                {"version_id": "v1", "label": "v1 · Auto V3 mapping", "status": "published"},
                {"version_id": "v2", "label": "v2 · Human review draft", "status": "draft"},
            ]
        )
        aoi_review_vm.set_review_display_version("v2")
        aoi_review_vm.set_review_publish_available(True)
        aoi_review_vm.set_review_fixations(
            [
                {
                    "fixation_id": "F-001",
                    "aoi_id": "aoi_car",
                    "aoi_name": "Lead Vehicle",
                    "automatic_status": "MATCHED",
                    "automatic_confidence_class": "HIGH",
                    "match_confidence": 0.91,
                    "duration_ms": 620,
                    "start_s": 0.40,
                    "start_frame_idx": 12,
                    "end_frame_idx": 30,
                },
                {
                    "fixation_id": "F-002",
                    "aoi_id": "aoi_dash",
                    "aoi_name": "Dashboard Cluster",
                    "automatic_status": "MATCHED",
                    "automatic_confidence_class": "HIGH",
                    "match_confidence": 0.87,
                    "duration_ms": 580,
                    "start_s": 1.35,
                    "start_frame_idx": 40,
                    "end_frame_idx": 57,
                },
                {
                    "fixation_id": "F-003",
                    "aoi_id": "aoi_sign",
                    "aoi_name": "Traffic Sign",
                    "automatic_status": "MATCHED_LOW",
                    "automatic_confidence_class": "LOW",
                    "match_confidence": 0.52,
                    "duration_ms": 520,
                    "start_s": 2.48,
                    "start_frame_idx": 74,
                    "end_frame_idx": 89,
                },
                {
                    "fixation_id": "F-004",
                    "aoi_id": "aoi_mirror",
                    "aoi_name": "Rear-View Mirror",
                    "automatic_status": "AMBIGUOUS",
                    "automatic_confidence_class": "MEDIUM",
                    "match_confidence": 0.68,
                    "duration_ms": 480,
                    "start_s": 4.20,
                    "start_frame_idx": 126,
                    "end_frame_idx": 140,
                    "effective_decision": "MANUAL_ASSIGNED",
                },
                {
                    "fixation_id": "F-005",
                    "aoi_id": "aoi_car",
                    "aoi_name": "Lead Vehicle",
                    "automatic_status": "MATCHED",
                    "automatic_confidence_class": "HIGH",
                    "match_confidence": 0.95,
                    "duration_ms": 740,
                    "start_s": 6.10,
                    "start_frame_idx": 183,
                    "end_frame_idx": 205,
                },
                {
                    "fixation_id": "F-006",
                    "aoi_name": "Unmapped",
                    "automatic_status": "NOT_MATCHED",
                    "match_confidence": 0.31,
                    "duration_ms": 390,
                    "start_s": 8.40,
                    "start_frame_idx": 252,
                    "end_frame_idx": 263,
                },
            ]
        )
        aoi_review_vm.set_pending_review_drafts(
            [
                {"draft_id": "d1", "summary": "F-003 → Traffic Sign", "status": "staged"},
            ]
        )
        aoi_review_vm.set_playback_state(PlaybackState.PAUSED)
        aoi_review_vm.set_frame_presentation(_demo_presentation(24, label="AOI Review"))

        # Epoch Labels & GPS Epoch VMs
        demo_design = SimpleNamespace(
            design_revision_id="rev_demo_1",
            factors=[
                SimpleNamespace(
                    factor_id="fac_phase",
                    display_name="Driving Phase",
                    order=0,
                    active=True,
                    levels=[
                        SimpleNamespace(level_id="lv_highway", display_name="Highway", order=0, active=True),
                        SimpleNamespace(level_id="lv_urban", display_name="Urban", order=1, active=True),
                        SimpleNamespace(level_id="lv_intersect", display_name="Intersection", order=2, active=True),
                    ],
                ),
                SimpleNamespace(
                    factor_id="fac_load",
                    display_name="Cognitive Load",
                    order=1,
                    active=True,
                    levels=[
                        SimpleNamespace(level_id="lv_low", display_name="Baseline", order=0, active=True),
                        SimpleNamespace(level_id="lv_high", display_name="High Load", order=1, active=True),
                    ],
                ),
            ],
        )
        demo_revision = SimpleNamespace(
            epoch_revision_id="ep_rev_1",
            status="DRAFT",
            design=demo_design,
            sections=[
                SimpleNamespace(
                    section_id="sec_01",
                    start_frame_idx=30,
                    end_frame_idx=120,
                    start_time_us=1_000_000,
                    end_time_exclusive_us=4_000_000,
                    origin="gps_geofence",
                    assignments=[SimpleNamespace(level_id="lv_urban", level_name="Urban")],
                ),
                SimpleNamespace(
                    section_id="sec_02",
                    start_frame_idx=150,
                    end_frame_idx=270,
                    start_time_us=5_000_000,
                    end_time_exclusive_us=9_000_000,
                    origin="gps_geofence",
                    assignments=[SimpleNamespace(level_id="lv_highway", level_name="Highway")],
                ),
                SimpleNamespace(
                    section_id="sec_03",
                    start_frame_idx=315,
                    end_frame_idx=405,
                    start_time_us=10_500_000,
                    end_time_exclusive_us=13_500_000,
                    origin="gps_geofence",
                    assignments=[SimpleNamespace(level_id="lv_urban", level_name="Urban")],
                ),
                SimpleNamespace(
                    section_id="sec_04",
                    start_frame_idx=10,
                    end_frame_idx=26,
                    start_time_us=333_333,
                    end_time_exclusive_us=900_000,
                    origin="manual",
                    assignments=[SimpleNamespace(level_id="lv_urban", level_name="Urban")],
                ),
            ],
        )

        epoch_vm = self.analysis_workspace.epoch_labeling_page.vm
        epoch_vm.set_recordings(demo_recordings, selected_recording_id="rec_01")
        epoch_vm.set_recording_stage_statuses(demo_stage_rows)
        epoch_vm.set_event_runs(
            [{"run_id": "evt_ivt_01", "label": "I-VT Spatial (342 fix)"}],
            selected_id="evt_ivt_01",
        )
        epoch_vm.set_source(demo_source)
        epoch_vm.set_section_revision(SimpleNamespace(
            epoch_revision_id=demo_revision.epoch_revision_id,
            status="FINALIZED",
            design=demo_design,
            sections=demo_revision.sections,
        ))
        epoch_vm.set_timeline_events(demo_events)
        epoch_vm.set_gps_entry_available(True)
        epoch_vm.set_playback_state(PlaybackState.PAUSED)
        epoch_vm.set_presentation(_demo_presentation(45, label="Epoch Labels"))

        gps_vm = self.analysis_workspace.gps_epoch_page.vm
        gps_vm.set_recordings(demo_recordings, selected_recording_id="rec_01")
        gps_vm.setCheckedIndexes([0, 1])
        gps_vm.set_recording_stage_statuses(demo_stage_rows)
        gps_vm.set_event_runs(
            [{"run_id": "evt_ivt_01", "label": "I-VT Spatial (342 fix)"}],
            selected_id="evt_ivt_01",
        )
        gps_vm.set_source(demo_source)
        gps_vm.set_section_revision(demo_revision)
        gps_vm.set_timeline_events(demo_events)
        basemap_dir = Path(__file__).resolve().parents[3] / "basemaps"
        if basemap_dir.is_dir():
            gps_vm.set_basemap_root_provider(lambda p=str(basemap_dir): p)
        track = [
            {
                "lat": 30.2520 + 0.0028 * math.sin(i * 0.16) + i * 0.00022,
                "lon": 120.1480 + 0.0032 * math.cos(i * 0.12) + i * 0.00048,
                "t_session_us": i * 375_000,
                "speed_mps": 11.8 + 2.4 * math.sin(i * 0.2),
                "bearing_deg": 78.0 + 14.0 * math.cos(i * 0.15),
                "accuracy_m": 1.6,
            }
            for i in range(40)
        ]
        gps_vm.set_gps_track(track)
        demo_geofences = SimpleNamespace(
            geofence_revision_id="gf_demo_1",
            zones=[
                SimpleNamespace(
                    zone_id="gz_north",
                    name="North Intersection",
                    shape="polygon",
                    vertices=[
                        SimpleNamespace(lat=30.2564, lon=120.1510),
                        SimpleNamespace(lat=30.2572, lon=120.1544),
                        SimpleNamespace(lat=30.2554, lon=120.1560),
                        SimpleNamespace(lat=30.2540, lon=120.1536),
                        SimpleNamespace(lat=30.2545, lon=120.1508),
                    ],
                    factor_id="fac_phase",
                    level_id="lv_urban",
                    priority=1,
                    min_dwell_ms=500,
                    gap_merge_ms=1500,
                    buffer_m=3.0,
                    color_hex="#F59E0B",
                ),
                SimpleNamespace(
                    zone_id="gz_ramp",
                    name="Ring Ramp",
                    shape="circle",
                    center=SimpleNamespace(lat=30.2568, lon=120.1604),
                    radius_m=240.0,
                    vertices=[],
                    factor_id="fac_phase",
                    level_id="lv_highway",
                    priority=2,
                    min_dwell_ms=500,
                    gap_merge_ms=1500,
                    buffer_m=3.0,
                    color_hex="#2563EB",
                ),
                SimpleNamespace(
                    zone_id="gz_plaza",
                    name="South Plaza",
                    shape="polygon",
                    vertices=[
                        SimpleNamespace(lat=30.2624, lon=120.1652),
                        SimpleNamespace(lat=30.2632, lon=120.1684),
                        SimpleNamespace(lat=30.2612, lon=120.1692),
                        SimpleNamespace(lat=30.2606, lon=120.1658),
                    ],
                    factor_id="fac_phase",
                    level_id="lv_urban",
                    priority=1,
                    min_dwell_ms=500,
                    gap_merge_ms=1500,
                    buffer_m=3.0,
                    color_hex="#F59E0B",
                ),
            ],
        )
        demo_preview = SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    candidate_id="c1",
                    zone_id="gz_north",
                    zone_name="North Intersection",
                    display_name="Urban · North Intersection",
                    color_hex="#F59E0B",
                    start_frame_idx=30,
                    end_frame_idx=120,
                    start_time_us=1_000_000,
                    end_time_exclusive_us=4_000_000,
                    duration_ms=3000,
                ),
                SimpleNamespace(
                    candidate_id="c2",
                    zone_id="gz_ramp",
                    zone_name="Ring Ramp",
                    display_name="Highway · Ring Ramp",
                    color_hex="#2563EB",
                    start_frame_idx=150,
                    end_frame_idx=270,
                    start_time_us=5_000_000,
                    end_time_exclusive_us=9_000_000,
                    duration_ms=4000,
                ),
                SimpleNamespace(
                    candidate_id="c3",
                    zone_id="gz_plaza",
                    zone_name="South Plaza",
                    display_name="Urban · South Plaza",
                    color_hex="#F59E0B",
                    start_frame_idx=315,
                    end_frame_idx=405,
                    start_time_us=10_500_000,
                    end_time_exclusive_us=13_500_000,
                    duration_ms=3000,
                ),
            ],
            zone_hit_counts={"gz_north": 1, "gz_ramp": 1, "gz_plaza": 1},
            zone_duration_ms={"gz_north": 3000, "gz_ramp": 4000, "gz_plaza": 3000},
        )
        gps_vm.set_geofence_set(demo_geofences)
        gps_vm.set_geofence_preview(demo_preview)
        gps_vm.set_playback_state(PlaybackState.PAUSED)
        gps_vm.set_presentation(_demo_presentation(45, label="GPS PiP"))

        # Epoch Review VM (seeded with GPS-generated + manual sections for live review demo)
        self._sandbox_review_original = {
            "sec_01": (30, 120, "fac_phase", "lv_urban"),
            "sec_02": (150, 270, "fac_phase", "lv_highway"),
            "sec_03": (315, 405, "fac_phase", "lv_urban"),
        }
        self._sandbox_review_revision = SimpleNamespace(
            epoch_revision_id="rev_er_01",
            status="DRAFT",
            design=demo_design,
            sections=[
                SimpleNamespace(
                    section_id="sec_01",
                    start_frame_idx=30,
                    end_frame_idx=120,
                    start_time_us=1_000_000,
                    end_time_exclusive_us=4_000_000,
                    origin="gps_geofence",
                    review_status="confirmed",
                    source_zone_id="gz_north",
                    source_zone_name="North Intersection",
                    overlap_trimmed=False,
                    can_restore_gps=False,
                    assignments=[
                        SimpleNamespace(
                            factor_id="fac_phase",
                            level_id="lv_urban",
                            level_name="Urban",
                        )
                    ],
                ),
                SimpleNamespace(
                    section_id="sec_02",
                    start_frame_idx=150,
                    end_frame_idx=270,
                    start_time_us=5_000_000,
                    end_time_exclusive_us=9_000_000,
                    origin="gps_geofence",
                    review_status="unreviewed",
                    source_zone_id="gz_ramp",
                    source_zone_name="Ring Ramp",
                    overlap_trimmed=False,
                    can_restore_gps=False,
                    assignments=[
                        SimpleNamespace(
                            factor_id="fac_phase",
                            level_id="lv_highway",
                            level_name="Highway",
                        )
                    ],
                ),
                SimpleNamespace(
                    section_id="sec_03",
                    start_frame_idx=315,
                    end_frame_idx=405,
                    start_time_us=10_500_000,
                    end_time_exclusive_us=13_500_000,
                    origin="gps_geofence",
                    review_status="unreviewed",
                    source_zone_id="gz_plaza",
                    source_zone_name="South Plaza",
                    overlap_trimmed=True,
                    can_restore_gps=False,
                    assignments=[
                        SimpleNamespace(
                            factor_id="fac_phase",
                            level_id="lv_urban",
                            level_name="Urban",
                        )
                    ],
                ),
                SimpleNamespace(
                    section_id="sec_04",
                    start_frame_idx=10,
                    end_frame_idx=26,
                    start_time_us=333_333,
                    end_time_exclusive_us=900_000,
                    origin="manual",
                    review_status="unreviewed",
                    source_zone_id=None,
                    source_zone_name=None,
                    overlap_trimmed=False,
                    can_restore_gps=False,
                    assignments=[
                        SimpleNamespace(
                            factor_id="fac_phase",
                            level_id="lv_urban",
                            level_name="Urban",
                        )
                    ],
                ),
            ],
        )
        er_vm = self.analysis_workspace.epoch_review_page.vm
        er_vm.set_recordings(demo_recordings, selected_recording_id="rec_01")
        er_vm.set_recording_stage_statuses(demo_stage_rows)
        er_vm.set_event_runs(
            [{"run_id": "evt_ivt_01", "label": "I-VT Spatial (342 fix)"}],
            selected_id="evt_ivt_01",
        )
        er_vm.set_source(demo_source)
        if basemap_dir.is_dir():
            er_vm.set_basemap_root_provider(lambda p=str(basemap_dir): p)
        er_vm.set_gps_track(track)
        er_vm.set_geofence_set(demo_geofences)
        er_vm.set_timeline_events(demo_events)
        er_vm.set_section_revision(self._sandbox_review_revision)
        er_vm.set_playback_state(PlaybackState.PAUSED)
        er_vm.set_presentation(_demo_presentation(30, label="Epoch Review"))

        # Run Monitor VM
        run_vm = self.analysis_workspace.run_monitor_page.vm
        run_vm.set_recordings(demo_recordings, selected_recording_id="rec_01")
        run_vm.set_aois(demo_aois)
        run_vm.set_preflight_result({"ready": True})
        run_vm._active_run_label = "#DEMO-04"
        run_vm._overall_progress = 0.65
        run_vm._review_available = True
        run_vm.set_tasks(
            [
                {"recording_label": "REC-01_Day_Highway", "progress": 1.0, "status": "Done"},
                {"recording_label": "REC-02_City_Intersection", "progress": 0.68, "status": "Tracking 306/450"},
                {"recording_label": "REC-03_Night_Arterial", "progress": 0.28, "status": "Queued"},
            ]
        )
        run_vm._log_lines = [
            "INFO  [Sandbox] Preflight passed: CUDA:0 · Cutie base-mega · DINOv2 ViT-B/14",
            "INFO  [REC-01] Cutie tracking completed (450 frames in 4.2s)",
            "INFO  [REC-01] V3 fixation attribution: 342 fixations mapped (91.2% confident)",
            "INFO  [REC-02] Processing frame 306 / 450...",
        ]
        run_vm.logsChanged.emit()
        run_vm.stateChanged.emit()

        # Statistics & Export VM
        stats_vm = self.results_workspace.vm
        stats_vm.set_project_id("proj_urban_01", "Urban_Driving_Demo_v01")
        stats_vm.set_sources(
            [
                SimpleNamespace(
                    recording_id="rec_01",
                    participant_id="S01",
                    display_label="REC-01_Day_Highway",
                    status="READY",
                    event_candidates=[SimpleNamespace(source_id="evt_ivt_01", status="COMPLETED", algorithm_hash="h1")],
                    aoi_mapping=SimpleNamespace(status="VERIFIED", approved_for_statistics=True),
                    aoi_ready=True,
                    active_analysis_source_kind="synced_external",
                    default_snapshot=SimpleNamespace(recording_id="rec_01", participant_id="S01", event_artifacts_available=True),
                    epoch_v2=SimpleNamespace(
                        revision_id="rev_01",
                        design_revision_id="des_01",
                        status="FINALIZED",
                        finalized=True,
                        sections=[object(), object(), object(), object()],
                        factors=demo_design.factors,
                    ),
                    readiness_code="",
                    readiness_reason="",
                ),
                SimpleNamespace(
                    recording_id="rec_02",
                    participant_id="S02",
                    display_label="REC-02_City_Intersection",
                    status="READY",
                    event_candidates=[SimpleNamespace(source_id="evt_ivt_02", status="COMPLETED", algorithm_hash="h2")],
                    aoi_mapping=SimpleNamespace(status="REVIEW_REQUIRED", approved_for_statistics=False),
                    aoi_ready=False,
                    active_analysis_source_kind="original_scene",
                    default_snapshot=SimpleNamespace(recording_id="rec_02", participant_id="S02", event_artifacts_available=True),
                    epoch_v2=SimpleNamespace(
                        revision_id="rev_02",
                        design_revision_id="des_01",
                        status="FINALIZED",
                        finalized=True,
                        sections=[object(), object()],
                        factors=demo_design.factors,
                    ),
                    readiness_code="",
                    readiness_reason="",
                ),
                SimpleNamespace(
                    recording_id="rec_03",
                    participant_id="S03",
                    display_label="REC-03_Night_Arterial",
                    status="BLOCKED",
                    event_candidates=[SimpleNamespace(source_id="evt_ivt_03", status="COMPLETED", algorithm_hash="h3")],
                    aoi_mapping=SimpleNamespace(status="VERIFIED", approved_for_statistics=True),
                    aoi_ready=True,
                    active_analysis_source_kind="original_scene",
                    default_snapshot=SimpleNamespace(recording_id="rec_03", participant_id="S03", event_artifacts_available=True),
                    epoch_v2=SimpleNamespace(
                        revision_id="rev_03",
                        design_revision_id="des_01",
                        status="DRAFT",
                        finalized=False,
                        sections=[object()],
                        factors=demo_design.factors,
                    ),
                    readiness_code="EPOCH_NOT_FINALIZED",
                    readiness_reason="Epoch 分段尚为草稿，请前往分段›复核页确认发布",
                ),
                SimpleNamespace(
                    recording_id="rec_04",
                    participant_id="S04",
                    display_label="REC-04_Parking_Lot",
                    status="BLOCKED",
                    event_candidates=(),
                    aoi_mapping=None,
                    aoi_ready=False,
                    active_analysis_source_kind="original_scene",
                    default_snapshot=None,
                    epoch_v2=None,
                    readiness_code="NO_EVENTS",
                    readiness_reason="缺少可用事件运行，请先完成事件检测",
                ),
            ]
        )
        stats_vm.set_preset_catalog(
            [
                {"recipe_id": "driving_aoi_summary", "display_name": "Driving AOI Dwell & Fixation Summary"},
                {"recipe_id": "epoch_condition_matrix", "display_name": "Epoch Condition × AOI Matrix"},
            ]
        )
        stats_vm.set_metric_catalog(
            [
                {"metric_id": "total_dwell_ms", "display_name": "Total Dwell Time", "unit": "ms", "category": "Duration"},
                {"metric_id": "fixation_count", "display_name": "Fixation Count", "unit": "count", "category": "Frequency"},
                {"metric_id": "mean_fix_dur_ms", "display_name": "Mean Fixation Duration", "unit": "ms", "category": "Duration"},
                {"metric_id": "ttff_ms", "display_name": "Time to First Fixation", "unit": "ms", "category": "Latency"},
                {"metric_id": "visit_count", "display_name": "AOI Visit Count", "unit": "count", "category": "Frequency"},
                {"metric_id": "saccade_amp_deg", "display_name": "Saccade Amplitude", "unit": "deg", "category": "Kinematics"},
                {"metric_id": "glance_rate", "display_name": "Glance Rate", "unit": "1/min", "category": "Frequency"},
                {"metric_id": "blink_rate", "display_name": "Blink Rate", "unit": "1/min", "category": "Frequency"},
                {"metric_id": "trans_entropy", "display_name": "Transition Entropy", "unit": "bits", "category": "Transitions"},
                {
                    "metric_id": "pupil_mean_mm",
                    "display_name": "Pupil Diameter Mean",
                    "unit": "mm",
                    "category": "Pupil",
                    "availability": False,
                    "unavailable_reason": "Requires pupil channel in recording",
                },
                {"metric_id": "head_yaw_deg", "display_name": "Head Yaw Range", "unit": "deg", "category": "Kinematics"},
                {"metric_id": "gaze_disp_deg", "display_name": "Gaze Dispersion", "unit": "deg", "category": "Kinematics"},
            ]
        )
        stats_vm.set_dataset_preview(
            {
                "columns": [
                    "SUBJECT",
                    "RECORDING",
                    "EPOCH_ID",
                    "CONDITION",
                    "CODE",
                    "AOI",
                    "TOTAL_DWELL_MS",
                    "FIXATION_COUNT",
                    "MEAN_FIX_DUR_MS",
                    "TTFF_MS",
                    "VISIT_COUNT",
                    "PUPIL_MEAN_MM",
                ],
                "rows": [
                    ["S01", "REC-01_Day_Highway", "EP_001", "Highway × Low", "A1B1", "Windshield", "1842.5", "7", "263.2", "180.0", "3", "3.42"],
                    ["S01", "REC-01_Day_Highway", "EP_001", "Highway × Low", "A1B1", "Dashboard", "412.0", "2", "206.0", "620.0", "2", "3.39"],
                    ["S01", "REC-01_Day_Highway", "EP_002", "Highway × High", "A1B2", "Windshield", "1520.8", "6", "253.5", "210.5", "4", "3.78"],
                    ["S01", "REC-01_Day_Highway", "EP_002", "Highway × High", "A1B2", "Side Mirror", "295.4", "2", "147.7", "890.0", "1", "3.81"],
                    ["S01", "REC-01_Day_Highway", "EP_003", "Urban × Low", "A2B1", "Windshield", "1390.0", "5", "278.0", "145.0", "3", "3.51"],
                    ["S01", "REC-01_Day_Highway", "EP_003", "Urban × Low", "A2B1", "Traffic Sign", "640.2", "3", "213.4", "410.0", "2", "3.56"],
                    ["S01", "REC-01_Day_Highway", "EP_004", "Intersection × High", "A3B2", "Crosswalk", "985.6", "4", "246.4", "312.0", "3", "3.92"],
                    ["S02", "REC-02_City_Inter", "EP_005", "Highway × Low", "A1B1", "Windshield", "2105.0", "8", "263.1", "160.0", "2", "3.28"],
                    ["S02", "REC-02_City_Inter", "EP_005", "Highway × Low", "A1B1", "Dashboard", "380.4", "2", "190.2", "740.0", "1", "3.25"],
                    ["S02", "REC-02_City_Inter", "EP_006", "Highway × High", "A1B2", "Windshield", "1690.2", "7", "241.5", "195.0", "4", "3.64"],
                    ["S02", "REC-02_City_Inter", "EP_007", "Urban × Low", "A2B1", "Traffic Sign", "720.8", "3", "240.3", "355.0", "2", "3.45"],
                    ["S02", "REC-02_City_Inter", "EP_008", "Urban × High", "A2B2", "Windshield", "1455.0", "6", "242.5", "172.0", "3", "3.84"],
                    ["S02", "REC-02_City_Inter", "EP_008", "Urban × High", "A2B2", "Side Mirror", "318.6", "2", "159.3", "810.0", "2", "3.86"],
                    ["S02", "REC-02_City_Inter", "EP_009", "Intersection × Low", "A3B1", "Crosswalk", "1120.4", "5", "224.1", "260.0", "3", "3.59"],
                    ["S02", "REC-02_City_Inter", "EP_010", "Intersection × High", "A3B2", "Windshield", "1340.0", "6", "223.3", "205.0", "4", "3.95"],
                    ["S02", "REC-02_City_Inter", "EP_010", "Intersection × High", "A3B2", "Dashboard", "445.0", "2", "222.5", "540.0", "2", "3.91"],
                    ["S02", "REC-02_City_Inter", "EP_011", "Highway × Low", "A1B1", "Side Mirror", "268.0", "1", "268.0", "920.0", "1", "3.30"],
                    ["S02", "REC-02_City_Inter", "EP_012", "Urban × High", "A2B2", "Traffic Sign", "588.9", "3", "196.3", "430.0", "2", "3.88"],
                ],
            }
        )
        stats_vm.setExportLocation("F:/HMET_Demo_Workspace/exports")
        stats_vm.exportChanged.emit()


class _SandboxPhotoModelFlow(QObject):
    """Fake photo-model answers for the AOI page, so every phase opens without Core (sandbox only).

    Requests from the ViewModel are answered after short timers. ``set_failure`` makes the next
    training, preview or status read fail; ``open_phase`` puts the page into one phase directly.
    """

    _TRAIN_TICKS = 25
    _TICK_MS = 120
    _EPOCHS = 10

    def __init__(self, vm: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        import tempfile

        self._vm = vm
        self._state = "UNTRAINED"  # UNTRAINED | NEEDS_REVIEW | READY
        self._preview_ready = False
        self._failure = ""  # "" | check | train | preview
        self._job = ""
        self._ticks = 0
        self._scope: tuple[str, ...] = ()
        self._images_dir = Path(tempfile.mkdtemp(prefix="photo model sandbox "))
        self._image_paths: tuple[str, ...] = ()
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._tick)
        vm.photo_status_requested.connect(self._on_status)
        vm.photo_train_requested.connect(self._on_train)
        vm.photo_preview_requested.connect(self._on_preview)
        vm.photo_confirm_requested.connect(self._on_confirm)
        vm.photo_discard_requested.connect(self._on_discard)
        vm.photo_cancel_requested.connect(self._on_cancel)

    # ------------------------------------------------------------ controls

    def set_failure(self, kind: str) -> None:
        self._failure = str(kind or "")

    def open_phase(self, phase: str) -> None:
        """Set the fake state for one phase and start a Run, as a user would."""
        self._failure = ""
        if phase == "review":
            self._state, self._preview_ready = "NEEDS_REVIEW", True
        elif phase in ("review_building", "preview_failed"):
            self._state, self._preview_ready = "NEEDS_REVIEW", False
            if phase == "preview_failed":
                self._failure = "preview"
        elif phase == "check_failed":
            self._failure = "check"
        elif phase == "failed":
            self._failure = "train"
        else:
            self._state, self._preview_ready = "UNTRAINED", False
        self._vm.runMapping()  # the status answer opens the phase; "Train" and friends are the user's clicks

    # ------------------------------------------------------------ answers

    def _aoi_rows(self) -> dict[str, dict]:
        return {str(row.get("id")): row for row in self._vm.aois}

    def _status(self, scope: tuple[str, ...]):
        from hmet_analyzer.application.dto.aoi import (
            PhotoModelAoiView,
            PhotoModelPreviewAoiView,
            PhotoModelPreviewView,
            PhotoModelStatusView,
        )

        state_of_aoi = "READY" if self._state == "READY" else ("NEEDS_REVIEW" if self._state == "NEEDS_REVIEW" else "UNTRAINED")
        rows = self._aoi_rows()
        aois = tuple(
            PhotoModelAoiView(aoi_id=aoi, name=str(rows.get(aoi, {}).get("name", aoi)), photo_count=3, state=state_of_aoi)
            for aoi in scope
        )
        preview = None
        if self._state == "NEEDS_REVIEW" and self._preview_ready:
            self._ensure_images()
            preview = PhotoModelPreviewView(
                recording_id="sandbox",
                frames_checked=60,
                aois=tuple(
                    PhotoModelPreviewAoiView(
                        aoi_id=aoi,
                        name=str(rows.get(aoi, {}).get("name", aoi)),
                        color_hex=str(rows.get(aoi, {}).get("color") or "#3B82F6"),
                        found=12 - 4 * index,
                    )
                    for index, aoi in enumerate(scope)
                ),
                image_paths=self._image_paths,
            )
        return PhotoModelStatusView(
            project_id="sandbox",
            state=self._state,
            aois=aois,
            pending_revision_id="pym_sandbox0001" if self._state == "NEEDS_REVIEW" else None,
            photo_count=3 * max(1, len(scope)),
            estimated_seconds_min=146,
            estimated_seconds_max=220,
            preview=preview,
        )

    def _ensure_images(self) -> None:
        if self._image_paths:
            return
        from PySide6.QtCore import QRect, Qt as _Qt
        from PySide6.QtGui import QColor, QFont, QImage, QPainter

        paths = []
        for index in range(12):
            image = QImage(640, 400, QImage.Format.Format_RGB32)
            image.fill(QColor(30 + index * 12, 41, 59))
            painter = QPainter(image)
            painter.setPen(QColor(248, 250, 252))
            painter.setFont(QFont("Microsoft YaHei", 22))
            painter.drawText(QRect(20, 20, 600, 120), _Qt.AlignmentFlag.AlignLeft, f"Frame {index + 1:02d} · 检查图")
            painter.setPen(QColor(59, 130, 246))
            painter.drawRect(QRect(120 + index * 8, 150, 180, 120))
            painter.end()
            path = self._images_dir / f"check frame {index + 1:02d} + 中文.jpg"
            image.save(str(path), "JPG", 85)
            paths.append(str(path))
        self._image_paths = tuple(paths)

    def _on_status(self, scope) -> None:
        self._scope = tuple(scope)
        QTimer.singleShot(350, self._answer_status)

    def _answer_status(self) -> None:
        if self._failure == "check":
            self._failure = ""
            self._vm.on_photo_check_failed(self.tr("Sandbox: the photo model status could not be read."))
            return
        self._vm.on_photo_status(self._status(self._scope))

    # ------------------------------------------------------------ long jobs

    def _start_job(self, job: str, scope) -> None:
        self._job = job
        self._scope = tuple(scope)
        self._ticks = 0
        self._vm.on_photo_progress(0, self._stage_text(0))
        self._timer.start()

    def _stage_text(self, ticks: int) -> str:
        if self._job == "train":
            epoch = min(self._EPOCHS, 1 + ticks * self._EPOCHS // self._TRAIN_TICKS)
            return f"Training epoch {epoch} of {self._EPOCHS}"
        if self._job == "preview":
            return "Checking 60 frames"
        return ""

    def _tick(self) -> None:
        self._ticks += 1
        total = self._TRAIN_TICKS if self._job == "train" else 10
        if self._ticks < total:
            self._vm.on_photo_progress(int(100 * self._ticks / total), self._stage_text(self._ticks))
            return
        self._timer.stop()
        self._complete(self._job)

    def _complete(self, job: str) -> None:
        self._job = ""
        if job == "train":
            if self._failure == "train":
                self._failure = ""
                self._vm.on_photo_task_failed("train", self.tr("Sandbox: the GPU ran out of memory."), None)
                return
            self._state = "NEEDS_REVIEW"
            self._preview_ready = self._failure != "preview"
            if not self._preview_ready:
                self._failure = ""
                self._vm.on_photo_task_failed(
                    "preview", self.tr("Sandbox: the check images could not be saved."), self._status(self._scope)
                )
                return
            self._vm.on_photo_task_finished("train", self._status(self._scope))
        elif job == "preview":
            if self._failure == "preview":
                self._failure = ""
                self._vm.on_photo_task_failed(
                    "preview", self.tr("Sandbox: the check images could not be saved."), self._status(self._scope)
                )
                return
            self._preview_ready = True
            self._vm.on_photo_task_finished("preview", self._status(self._scope))
        elif job == "confirm":
            self._state, self._preview_ready = "READY", True
            self._vm.on_photo_task_finished("confirm", self._status(self._scope))
        elif job == "discard":
            self._state, self._preview_ready = "UNTRAINED", False
            self._vm.on_photo_task_finished("discard", self._status(self._scope))

    def _on_train(self, _overlap, scope) -> None:
        self._start_job("train", scope)

    def _on_preview(self, _revision_id, scope) -> None:
        self._start_job("preview", scope)

    def _on_confirm(self, _revision_id, scope) -> None:
        QTimer.singleShot(300, lambda: self._finish_quick("confirm", scope))

    def _on_discard(self, _revision_id, scope) -> None:
        QTimer.singleShot(300, lambda: self._finish_quick("discard", scope))

    def _finish_quick(self, job: str, scope) -> None:
        self._scope = tuple(scope)
        self._complete(job)

    def _on_cancel(self) -> None:
        if not self._timer.isActive():
            return
        self._timer.stop()
        job, self._job = self._job, ""
        self._vm.on_photo_task_cancelled(job, self._status(self._scope) if self._scope else None)


class UiSandboxWindow(QMainWindow):
    """Main window hosting the QML shell + all unlocked QML pages in sandbox mode."""

    def __init__(
        self,
        *,
        initial_page: str = "welcome",
        initial_section: str = "",
        initial_lang: str = "en",
        reset_guides: bool = False,
    ) -> None:
        super().__init__()
        self._reset_guides = reset_guides
        register_bundled_fonts()
        install_font_substitutions()
        self.setWindowTitle("HMET Analyzer — Pure UI Sandbox (No Engine)")
        self.setWindowIcon(application_icon())
        self.setMinimumSize(1080, 740)

        self.active_project_name = "Urban_Driving_Demo_v01"
        self.active_project_path = "F:/HMET_Demo_Workspace/projects/Urban_Driving_Demo_v01"

        self.bootstrap = SandboxBootstrap(initial_lang=initial_lang, parent=self)
        self.router = self.bootstrap.router
        self.state = self.bootstrap.state
        self.workspace_activity_bar = WorkspaceActivityBar()
        self._shortcuts: list[QShortcut] = []
        self._playback_drivers: list[_SandboxVideoPlaybackDriver] = []
        self._on_welcome_route: bool = str(initial_page or "").strip().lower() == "welcome"

        self._setup_shell()
        self._seed_tasks_and_step_states()
        self._wire_sandbox_interactions()
        self._apply_initial_geometry()

        self.router.route_changed.connect(self._on_sandbox_route_changed)

        if initial_section:
            self.bootstrap.settings_workspace.vm.selectSection(initial_section)
        self.activate_page(initial_page)
        self._sync_sidebar_for_route(self.router.current_route, force=True)

    def _setup_shell(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)

        self.workspace_activity_bar.setParent(central)
        self.workspace_activity_bar.hide()

        self.shell_controller = ShellController(
            adapter=SandboxShellAdapter(self),
            bootstrap=self.bootstrap,
            activity_bar=self.workspace_activity_bar,
            include_welcome=True,
            parent=self,
        )
        self.shell_controller.set_download_queue(self.bootstrap.download_queue)
        ai_assist = getattr(self.bootstrap, "ai_assist", None)
        if ai_assist is not None:
            from hmet_analyzer.app.controllers.assistant_actions import AssistantActionBridge

            self._assistant_actions = AssistantActionBridge(self.shell_controller, self.bootstrap)
            ai_assist.ask_vm.set_context_provider(self._assistant_actions.context)
            ai_assist.ask_vm.set_action_executor(self._assistant_actions.execute)
        register_page_motion(self.bootstrap)
        from hmet_analyzer.app.qml import page_motion

        page_motion.set_enabled(True)
        self.bootstrap.settings_vm.downloadLaunchRequested.connect(self.shell_controller.launchDownloads)
        self.shell_controller.set_network_hint_source(self.bootstrap.settings_vm)
        self.guide_controller = GuideController(
            store=QSettingsOnboardingStore(QSettings("HMET_Sandbox", "UI_Sandbox")),
            parent=self,
        )
        if self._reset_guides:
            self.guide_controller.resetDismissed()
        self.shell_view = ShellView(self.shell_controller, central, guide=self.guide_controller)
        from hmet_analyzer.app.viewmodels._navigation import page_navigator

        page_navigator().requested.connect(self.shell_controller.activate)
        replay = QShortcut(QKeySequence("F1"), self)
        replay.setContext(Qt.ShortcutContext.WindowShortcut)
        replay.activated.connect(lambda: self.guide_controller.start(self.shell_controller.currentKey))
        self._shortcuts.append(replay)

        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self.shell_view.sidebar)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        right_col.addWidget(self.shell_view.top_bar)
        right_col.addWidget(self.bootstrap.stack, stretch=1)
        root_layout.addLayout(right_col, stretch=1)

        # Ctrl+1..Ctrl+9 + Ctrl+B navigation shortcuts
        for idx, key in enumerate(self.shell_controller.leaf_keys()[:9], start=1):
            sc = QShortcut(QKeySequence(f"Ctrl+{idx}"), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(lambda k=key: self.shell_controller.activate(k))
            self._shortcuts.append(sc)
        collapse_sc = QShortcut(QKeySequence("Ctrl+B"), self)
        collapse_sc.setContext(Qt.ShortcutContext.WindowShortcut)
        collapse_sc.activated.connect(self.shell_controller.toggleCollapsed)
        self._shortcuts.append(collapse_sc)

    def _seed_tasks_and_step_states(self) -> None:
        self.bootstrap.analysis_controller.step_states_updated.emit(
            {
                "event_detection": StepState.COMPLETED,
                "sync_preview": StepState.COMPLETED,
                "aoi": StepState.READY,
            }
        )
        bar = self.workspace_activity_bar
        # Run Monitor history comes from the same activity bar, as in the main window.
        from hmet_analyzer.app.shell.shell_controller import activity_task_rows

        run_vm = self.bootstrap.analysis_workspace.run_monitor_page.vm

        def _push_history(*_args: object) -> None:
            run_vm.set_active_tasks(activity_task_rows(bar))

        for task_signal in (bar.task_started, bar.task_updated, bar.task_finished, bar.task_removed):
            task_signal.connect(_push_history)
        bar.start_task(
            "demo_events_task",
            workspace="Events",
            message="Detecting events",
            recording_label="REC-01_Day_Highway",
            details="I-VT 3D · 100 deg/s",
            progress=0,
        )
        bar.finish_task("demo_events_task", message="Events detected")
        bar.start_task(
            "demo_sync_task",
            workspace="Sync",
            message="Synced gaze",
            recording_label="REC-03_Night_Arterial",
            details="MASt3R FP16",
            progress=12,
        )
        bar.fail_task("demo_sync_task", message="Sync failed", details="CUDA out of memory (Demo)")
        self.workspace_activity_bar.start_task(
            "demo_track_task",
            workspace="AOI Tracking",
            message="Cutie tracking",
            recording_label="REC-02_City_Intersection",
            details="450 frames · Demo Task",
            progress=68,
            status="running",
        )
        self.shell_controller.set_footer_text("Pure UI Sandbox Mode")

    def _notify(self, text: str, tone: str = "info") -> None:
        if text:
            self.shell_controller.notify(tone, text)

    def _wire_video_driver(
        self,
        vm: Any,
        *,
        set_frame_method: str,
        set_state_method: str,
        label: str,
        variant: str = "scene",
    ) -> None:
        driver = _SandboxVideoPlaybackDriver(
            on_frame=lambda idx: getattr(vm, set_frame_method)(
                _demo_presentation(idx, variant=variant, label=label)
            ),
            on_state=lambda st: getattr(vm, set_state_method)(st),
            parent=self,
        )
        self._playback_drivers.append(driver)
        if hasattr(vm, "play_requested"):
            vm.play_requested.connect(driver.play)
        if hasattr(vm, "pause_requested"):
            vm.pause_requested.connect(driver.pause)
        if hasattr(vm, "seek_frame_requested"):
            vm.seek_frame_requested.connect(driver.seek)
        if hasattr(vm, "step_frames_requested"):
            vm.step_frames_requested.connect(driver.step)

    def _wire_sandbox_interactions(self) -> None:
        pw = self.bootstrap.project_workspace
        aw = self.bootstrap.analysis_workspace
        rw = self.bootstrap.results_workspace
        sw = self.bootstrap.settings_workspace

        # Forward PageViewModel notices/errors to the TopBar toast pill
        for vm in (
            self.bootstrap.welcome_page.vm,
            pw.summary_overview_page.vm,
            pw.import_page.vm,
            pw.recordings_page.vm,
            pw.project_selection_page.vm,
            pw.overview_page.vm,
            aw.event_detection_page.vm,
            aw.sync_preview_page.vm,
            aw.aoi_page.vm,
            aw.aoi_review_page.vm,
            aw.run_monitor_page.vm,
            aw.epoch_labeling_page.vm,
            aw.gps_epoch_page.vm,
            aw.epoch_review_page.vm,
            rw.vm,
            sw.vm,
        ):
            if hasattr(vm, "noticeChanged"):
                vm.noticeChanged.connect(lambda v=vm: self._notify(v.notice, "info"))
            if hasattr(vm, "errorChanged"):
                vm.errorChanged.connect(lambda v=vm: self._notify(v.error, "error"))

        # Welcome page buttons
        wvm = self.bootstrap.welcome_page.vm
        wvm.create_requested.connect(
            lambda: (
                self.router.navigate(PrimaryRoute.PROJECT, force=True),
                pw.show_creation_form(return_to_selection=False),
            )
        )
        wvm.open_requested.connect(
            lambda p: (
                self._switch_demo_project(Path(p).name or "Demo Project", str(p)),
                self.shell_controller.activate("overview"),
            )
        )
        wvm.settings_requested.connect(lambda: self.shell_controller.activate("settings"))

        # Project selection & creation form
        sel_vm = pw.project_selection_page.vm
        sel_vm.project_confirmed.connect(
            lambda pid: (
                self._notify(f"Switched to demo project: {pid}"),
                self.shell_controller.activate("overview"),
            )
        )
        sel_vm.create_project_requested.connect(
            lambda: pw.show_creation_form(return_to_selection=True)
        )
        sel_vm.project_edit_requested.connect(
            lambda pid: (
                pw.overview_page.vm.set_validation_error(""),
                pw.show_creation_form(return_to_selection=True),
                self._notify(f"Editing project {pid} (Sandbox)"),
            )
        )
        sel_vm.project_delete_requested.connect(
            lambda pid: self._notify(f"Delete requested for {pid} (blocked in Sandbox)", "info")
        )
        sel_vm.open_other_project_requested.connect(
            lambda: self._notify("Browse project directory (Sandbox demo)")
        )

        new_vm = pw.overview_page.vm
        new_vm.back_requested.connect(
            lambda: pw.switch_sub_page(3 if pw.consume_creation_return_to_selection() else 0)
        )
        new_vm.quick_check_requested.connect(
            lambda draft: (
                self._switch_demo_project(draft.name, str(draft.analysis_root or self.active_project_path)),
                self.shell_controller.activate("overview"),
                self._notify(f"Created demo project: {draft.name}"),
            )
        )
        new_vm.project_edit_submitted.connect(
            lambda draft: (
                self._switch_demo_project(draft.name, str(draft.destination_workspace_root or self.active_project_path)),
                self.shell_controller.activate("overview"),
                self._notify(f"Updated demo project: {draft.name}"),
            )
        )

        # Overview & Recordings & Import
        pw.enter_analysis_requested.connect(lambda: self.shell_controller.activate("events"))

        # Overview data panel: the analysis-source Core is faked in memory (no disk I/O).
        self._data_manager = _SandboxDataManager(
            pw.summary_overview_page.vm,
            self.bootstrap.summary_recordings,
            self.bootstrap.language_manager,
        )

        rec_vm = pw.recordings_page.vm
        rec_vm.recording_rename_requested.connect(
            lambda rid, name: self._notify(f"Renamed {rid} → {name} (Sandbox)")
        )
        rec_vm.recording_edit_requested.connect(
            lambda rid, note: self._notify(f"Saved note on {rid}: {note} (Sandbox)")
        )
        rec_vm.recording_delete_requested.connect(
            lambda rid: self._notify(f"Delete {rid} requested (Sandbox)")
        )

        imp_vm = pw.import_page.vm
        imp_vm.inspect_requested.connect(
            lambda path, adapter: (
                imp_vm.set_inspection_results(
                    SimpleNamespace(matched=True, adapter_id=adapter, confidence=0.99, blocking_issues=())
                ),
                self._notify(f"Inspection passed for {path.name} ({adapter})"),
            )
        )
        imp_vm.import_requested.connect(
            lambda path, adapter: (
                imp_vm.set_task_state("import_demo", TaskState.RUNNING),
                imp_vm.set_progress(ProgressView(percent=100.0, stage="Complete", message=f"Imported {path.name}")),
                imp_vm.set_task_state("import_demo", TaskState.SUCCEEDED),
                self._notify(f"Demo import finished: {path.name}"),
            )
        )

        # Analysis cross-page buttons
        evm = aw.event_detection_page.vm
        evm.continue_to_preview_requested.connect(lambda: self.shell_controller.activate("sync"))
        evm.pipeline_requested.connect(
            lambda cmd: (
                evm.set_task_state("demo_evt", TaskState.RUNNING),
                evm.set_task_state("demo_evt", TaskState.SUCCEEDED),
                self._notify(f"Demo event detection finished ({cmd.detector_id})"),
            )
        )

        svm = aw.sync_preview_page.vm
        svm.refresh_subjects_requested.connect(lambda: self._notify("Refreshed recordings (Sandbox)"))
        svm.mapping_requested.connect(
            lambda: (
                svm.set_mapping_started(),
                svm.set_mapping_finished(),
                self._notify("Demo gaze transfer completed"),
            )
        )
        svm.save_dataset_requested.connect(
            lambda: svm.set_dataset_materialized(SimpleNamespace(analysis_source_id="synced_external_demo"))
        )

        avm = aw.aoi_page.vm
        avm.new_frame_aoi_requested.connect(lambda: self._notify("New Frame AOI tool ready (Sandbox)"))
        avm.new_photo_aoi_requested.connect(lambda: self._notify("New Photo AOI dialog (Sandbox)"))
        avm.new_semantic_aoi_requested.connect(lambda: self._notify("New YOLO Semantic AOI (Sandbox)"))
        avm.matching_requested.connect(lambda: avm.set_fixation_attribution_result())
        self._photo_flow = _SandboxPhotoModelFlow(avm, parent=self)
        avm.open_run_monitor_requested.connect(lambda: self.shell_controller.activate("run-monitor"))

        rvm = aw.aoi_review_page.vm
        rvm.recording_selected.connect(
            lambda rid: (
                rvm.set_frame_presentation(_demo_presentation(24, label=f"AOI Review · {rid}")),
                self._notify(f"Switched Review recording to {rid}"),
            )
        )
        rvm.review_version_selected.connect(
            lambda vid: (
                rvm.set_review_display_version(vid),
                self._notify(f"Loaded mapping version {vid}"),
            )
        )
        rvm.fixation_review_commit_requested.connect(
            lambda op, aoi_id, fid: (
                rvm.upsert_pending_review_draft(
                    {"draft_id": f"{fid}_{op}", "summary": f"{fid} → {aoi_id or op}", "status": "staged"}
                ),
                self._notify(f"Staged {op} on {fid}"),
            )
        )
        rvm.execute_pending_requested.connect(
            lambda: (
                rvm.set_pending_review_drafts([]),
                self._notify("Applied staged review corrections (Sandbox)"),
            )
        )
        rvm.review_session_publish_requested.connect(
            lambda _: rvm.apply_review_published(
                {
                    "published_version_id": rvm.review_display_version_id or "sandbox",
                    "published_at_utc": "2026-01-01T09:00:00+00:00",
                    "total_fixation_count": rvm.fixationCount,
                }
            )
        )

        rm_vm = aw.run_monitor_page.vm
        rm_vm.preflight_requested.connect(lambda: rm_vm.set_preflight_result({"ready": True}))
        rm_vm.start_requested.connect(
            lambda: (
                rm_vm.set_tracking_started("#DEMO-05"),
                rm_vm.set_tracking_finished(),
                self._notify("Demo tracking run finished"),
            )
        )
        rm_vm.review_requested.connect(lambda: self.shell_controller.activate("aoi-review"))
        rm_vm.history_requested.connect(lambda: self._notify("Showing demo run history"))

        ep_vm = aw.epoch_labeling_page.vm
        ep_vm.save_section_requested.connect(
            lambda cmd: (
                ep_vm.set_save_state("SAVED"),
                self._notify(f"Saved epoch interval {cmd.start_frame_idx}–{cmd.end_frame_idx} (Sandbox)"),
            )
        )
        ep_vm.finalize_sections_requested.connect(lambda: self._notify("Marked recording epochs complete"))
        ep_vm.export_sections_requested.connect(lambda: self._notify("Exported epoch labels (Sandbox)"))

        gps_vm = aw.gps_epoch_page.vm
        gps_vm.save_section_requested.connect(
            lambda cmd: (
                gps_vm.set_save_state("SAVED"),
                self._notify(f"Saved GPS epoch {cmd.start_frame_idx}–{cmd.end_frame_idx} (Sandbox)"),
            )
        )
        er_vm = aw.epoch_review_page.vm

        def _sandbox_design_usage(cmd: Any) -> Any:
            # Saved epochs and zones of the sandbox that use the factor/level.
            def uses(item: Any) -> bool:
                return getattr(item, "factor_id", "") == cmd.factor_id and (
                    cmd.action == "remove_factor" or getattr(item, "level_id", "") == cmd.level_id
                )

            # Demo sections name only their level; find its factor in the design.
            factor_of = {
                lv.level_id: f.factor_id
                for f in getattr(ep_vm._design, "factors", ()) or ()
                for lv in getattr(f, "levels", ()) or ()
            }
            revision = getattr(ep_vm, "_section_revision", None)
            sections = sum(
                1 for s in getattr(revision, "sections", ()) or ()
                if any(
                    uses(SimpleNamespace(factor_id=factor_of.get(a.level_id, ""), level_id=a.level_id))
                    for a in getattr(s, "assignments", ()) or ()
                )
            )
            zones = sum(
                1 for z in getattr(gps_vm, "_geofences", ()) or ()
                if uses(SimpleNamespace(**z) if isinstance(z, dict) else z)
            )
            return SimpleNamespace(
                sections=sections, recordings=1 if sections else 0, finalized_recordings=0,
                zones=zones, rules=0, in_use=bool(sections or zones),
            )

        def _apply_sandbox_design_edit(requester: Any, cmd: Any) -> None:
            # In-memory stand-in for EpochV2Service.edit_design. A removal that the
            # sandbox data uses asks first; the confirmed one does not release data.
            if cmd.action in ("remove_factor", "remove_level") and not getattr(cmd, "cascade", False):
                usage = _sandbox_design_usage(cmd)
                if usage.in_use:
                    requester.ask_design_removal(cmd, usage)
                    requester.finish_design_edit(None)
                    return
            base = ep_vm._design
            factors = [
                SimpleNamespace(
                    factor_id=f.factor_id, display_name=f.display_name, order=f.order,
                    active=getattr(f, "active", True),
                    levels=[SimpleNamespace(**vars(lv)) if hasattr(lv, "__dict__") else lv for lv in f.levels],
                )
                for f in (getattr(base, "factors", ()) or ())
            ]
            fid, lid = cmd.factor_id, cmd.level_id
            if cmd.action == "add_factor":
                fid = f"fac_{len(factors)}"
                factors.append(SimpleNamespace(factor_id=fid, display_name=cmd.name, order=len(factors), active=True, levels=[]))
            for f in factors:
                if f.factor_id != cmd.factor_id:
                    continue
                if cmd.action == "add_level":
                    lid = f"{fid}_lv_{len(f.levels)}"
                    f.levels.append(SimpleNamespace(level_id=lid, display_name=cmd.name, order=len(f.levels), active=True))
                elif cmd.action == "remove_factor":
                    f.active = False
                elif cmd.action == "remove_level":
                    f.levels = [lv for lv in f.levels if lv.level_id != cmd.level_id]
            new_design = SimpleNamespace(
                design_revision_id=getattr(base, "design_revision_id", "des_sandbox"),
                project_id=getattr(base, "project_id", ""),
                factors=factors,
            )
            for vm in (ep_vm, gps_vm, er_vm):
                vm.set_experiment_design(new_design)
            requester.finish_design_edit(SimpleNamespace(design=new_design, factor_id=fid, level_id=lid))

        for _vm in (ep_vm, gps_vm, er_vm):
            _vm.design_edit_requested.connect(
                lambda cmd, requester=_vm: _apply_sandbox_design_edit(requester, cmd)
            )
        gps_vm.geofence_set_save_requested.connect(
            lambda _zones: self._notify("Saved geofence zones (Sandbox)")
        )
        gps_vm.geofence_compute_requested.connect(
            lambda payload: (
                gps_vm.set_geofence_computing(
                    False,
                    f"Computed across {len((payload or {}).get('recording_ids') or ())} recording(s)",
                ),
                self._notify(
                    f"Computed epochs across {len((payload or {}).get('recording_ids') or ())} recording(s) (Sandbox)"
                ),
            )
        )

        def _refresh_sandbox_review_rev() -> None:
            er_vm.set_section_revision(self._sandbox_review_revision)

        def _sandbox_save_review_section(cmd: Any) -> None:
            rev = self._sandbox_review_revision
            for sec in rev.sections:
                if sec.section_id == getattr(cmd, "edited_section_id", ""):
                    sec.start_frame_idx = int(cmd.start_frame_idx)
                    sec.end_frame_idx = int(cmd.end_frame_idx)
                    sec.start_time_us = int(cmd.start_time_us or 0)
                    sec.end_time_exclusive_us = int(cmd.end_time_exclusive_us or 0)
                    if cmd.assignments:
                        a0 = cmd.assignments[0]
                        sec.assignments = [
                            SimpleNamespace(
                                factor_id=a0.factor_id,
                                level_id=a0.level_id,
                                level_name=a0.level_id,
                            )
                        ]
                    if sec.origin in ("gps_geofence", "manual_edit_of_generated"):
                        sec.origin = "manual_edit_of_generated"
                        sec.can_restore_gps = True
                    sec.review_status = "confirmed"
                    break
            er_vm.set_save_state("SAVED")
            _refresh_sandbox_review_rev()
            self._notify(f"Saved epoch interval {cmd.start_frame_idx}–{cmd.end_frame_idx} (Sandbox)")

        def _sandbox_set_review_status(section_id: str, status: str) -> None:
            rev = self._sandbox_review_revision
            for sec in rev.sections:
                if sec.section_id == section_id:
                    sec.review_status = status
                    break
            _refresh_sandbox_review_rev()

        def _sandbox_delete_review_section(section_id: str) -> None:
            rev = self._sandbox_review_revision
            rev.sections = [s for s in rev.sections if s.section_id != section_id]
            _refresh_sandbox_review_rev()
            self._notify(f"Deleted interval {section_id} (Sandbox)")

        def _sandbox_restore_gps_section(section_id: str) -> None:
            orig = self._sandbox_review_original.get(section_id)
            if orig is None:
                return
            sf, ef, fid, lid = orig
            rev = self._sandbox_review_revision
            for sec in rev.sections:
                if sec.section_id == section_id:
                    sec.start_frame_idx = sf
                    sec.end_frame_idx = ef
                    sec.origin = "gps_geofence"
                    sec.can_restore_gps = False
                    sec.assignments = [
                        SimpleNamespace(factor_id=fid, level_id=lid, level_name=lid)
                    ]
                    break
            _refresh_sandbox_review_rev()
            self._notify(f"Restored GPS auto bounds {sf}–{ef} (Sandbox)")

        def _sandbox_publish_review() -> None:
            self._sandbox_review_revision.status = "FINALIZED"
            for sec in self._sandbox_review_revision.sections:
                sec.review_status = "confirmed"
            _refresh_sandbox_review_rev()
            self._notify("Published Epoch Review (Sandbox)")

        def _sandbox_reopen_review() -> None:
            self._sandbox_review_revision.status = "DRAFT"
            _refresh_sandbox_review_rev()
            self._notify("Reopened Epoch Review (Sandbox)")

        er_vm.save_section_requested.connect(_sandbox_save_review_section)
        er_vm.delete_section_requested.connect(_sandbox_delete_review_section)
        er_vm.section_review_status_requested.connect(_sandbox_set_review_status)
        er_vm.restore_gps_section_requested.connect(_sandbox_restore_gps_section)
        er_vm.publish_review_requested.connect(_sandbox_publish_review)
        er_vm.reopen_sections_requested.connect(_sandbox_reopen_review)
        er_vm.export_sections_requested.connect(
            lambda: self._notify("Exported reviewed epochs (Sandbox)")
        )

        # Statistics & Export
        st_vm = rw.vm
        st_vm.dataset_preview_requested.connect(
            lambda _spec: (
                st_vm.set_validation_message("Valid · 6 rows"),
                self._notify("Preview refreshed (Sandbox)"),
            )
        )
        st_vm.dataset_create_requested.connect(
            lambda _spec: self._notify("Dataset materialized (Sandbox)")
        )
        st_vm.dataset_export_requested.connect(
            lambda spec: self._notify(f"Exported {spec['format'].upper()} dataset (Sandbox)")
        )

        # Settings back & live language toggle
        set_vm = sw.vm
        set_vm.back_requested.connect(self.router.return_from_settings)
        set_vm.settingsChanged.connect(lambda: self._sync_language_from_settings(set_vm.language))

        # Synthetic video playback drivers
        self._wire_video_driver(
            evm,
            set_frame_method="set_scene_frame_presentation",
            set_state_method="set_scene_playback_state",
            label="Events · Scene",
        )
        def _sync_frame(idx: int) -> None:
            svm.set_presentation(_demo_presentation(idx, variant="scene", label="Sync · Scene"))
            svm.set_external_presentation(
                _demo_presentation((idx + 4) % _DEMO_TOTAL_FRAMES, variant="external", label="Sync · External")
            )

        sync_driver = _SandboxVideoPlaybackDriver(
            on_frame=_sync_frame,
            on_state=svm.set_playback_state,
            parent=self,
        )
        self._playback_drivers.append(sync_driver)
        svm.play_requested.connect(sync_driver.play)
        svm.pause_requested.connect(sync_driver.pause)
        svm.seek_frame_requested.connect(sync_driver.seek)
        svm.step_frames_requested.connect(sync_driver.step)
        self._wire_video_driver(
            avm,
            set_frame_method="set_frame_presentation",
            set_state_method="set_playback_state",
            label="AOI Define",
        )
        self._wire_video_driver(
            rvm,
            set_frame_method="set_frame_presentation",
            set_state_method="set_playback_state",
            label="AOI Review",
        )
        self._wire_video_driver(
            ep_vm,
            set_frame_method="set_presentation",
            set_state_method="set_playback_state",
            label="Epoch Labels",
        )
        self._wire_video_driver(
            gps_vm,
            set_frame_method="set_presentation",
            set_state_method="set_playback_state",
            label="GPS PiP",
        )
        self._wire_video_driver(
            er_vm,
            set_frame_method="set_presentation",
            set_state_method="set_playback_state",
            label="Epoch Review",
        )

    def _switch_demo_project(self, name: str, path: str) -> None:
        self.active_project_name = name
        self.active_project_path = path
        self.shell_controller._refresh_project()

    def _sync_language_from_settings(self, lang_code: str) -> None:
        target = normalize_language(lang_code, default=self.bootstrap.language_manager.language)
        if self.bootstrap.language_manager.language != target:
            self.bootstrap.language_manager.set_language(target)
            profile = build_adaptive_capability_profile(self.bootstrap.hardware_snapshot)
            self.bootstrap.adaptive_profile = profile
            self.bootstrap.analysis_workspace.aoi_page.vm.set_adaptive_capability_profile(profile)
            self.bootstrap.analysis_workspace.sync_preview_page.vm.set_adaptive_capability_profile(profile)

    def _apply_initial_geometry(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(1380, 880)
            return
        avail = screen.availableGeometry()
        width = min(1400, max(1080, int(avail.width() * 0.92)))
        height = min(900, max(740, int(avail.height() * 0.90)))
        self.resize(width, height)
        self.move(
            avail.x() + (avail.width() - width) // 2,
            avail.y() + (avail.height() - height) // 2,
        )

    def _on_sandbox_route_changed(self, _old_route: str = "", _new_route: str = "") -> None:
        self._sync_sidebar_for_route(self.router.current_route)

    def _sync_sidebar_for_route(self, route: PrimaryRoute, *, force: bool = False) -> None:
        if not hasattr(self, "shell_controller"):
            return
        self.shell_controller._refresh_project()
        is_welcome = route == PrimaryRoute.WELCOME
        was_welcome = self._on_welcome_route
        self._on_welcome_route = is_welcome
        if is_welcome and (force or not was_welcome):
            # Default to icon rail on Welcome so the hero page has full breathing room.
            self.shell_controller.setCollapsed(True)
        elif not is_welcome and (force or was_welcome):
            if self.width() >= AUTO_COLLAPSE_BELOW_WIDTH:
                self.shell_controller.setCollapsed(False)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "shell_controller"):
            on_welcome = (
                hasattr(self, "router")
                and self.router.current_route == PrimaryRoute.WELCOME
            )
            if on_welcome and self.width() >= AUTO_COLLAPSE_BELOW_WIDTH:
                self.shell_controller._auto_low_width = False
                return
            self.shell_controller.on_window_width(self.width())

    def activate_page(self, key: str) -> None:
        norm = str(key or "welcome").strip().lower()
        if norm == "projects":
            self.router.navigate(PrimaryRoute.PROJECT, force=True)
            self.bootstrap.project_workspace.switch_sub_page(3)
            return
        if norm == "new-project":
            self.router.navigate(PrimaryRoute.PROJECT, force=True)
            self.bootstrap.project_workspace.switch_sub_page(4)
            return
        self.shell_controller.activate(norm)


def build_sandbox_application(argv: list[str] | None = None) -> tuple[QApplication, UiSandboxWindow]:
    parser = argparse.ArgumentParser(description="HMET Analyzer Pure UI Sandbox")
    parser.add_argument(
        "--page",
        default="welcome",
        help=(
            "Initial route key: welcome, overview, recordings, import, projects, "
            "new-project, events, sync, aoi-define, aoi-review, epoch-labels, "
            "gps-epoch, run-monitor, statistics, export, settings"
        ),
    )
    parser.add_argument(
        "--section",
        default="",
        help="Initial Settings section (storage, interface, video, sync, aoi, hardware, models, feedback, about)",
    )
    parser.add_argument(
        "--lang",
        default="en",
        choices=("en", "zh"),
        help="Initial UI language (en or zh)",
    )
    parser.add_argument(
        "--reset-guides",
        action="store_true",
        help="Forget every page's \"don't show again\" choice for the onboarding tours",
    )
    args, qt_args = parser.parse_known_args(argv)

    # The Run Monitor terminal reads the session console; the sandbox has no setup_logging.
    from loguru import logger as _logger
    from hmet_analyzer.infrastructure.logging.session_console import console_sink

    _logger.add(console_sink, level="INFO", format="{message}")
    configure_qt_font_engine()
    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0], *qt_args])
        app.setApplicationName("HMET Analyzer UI Sandbox")
        app.setOrganizationName("HMET_Sandbox")
        install_application_icon(app)
    install_application_fonts(app)

    theme_path = Path(__file__).resolve().parent / "themes" / "dark_theme.qss"
    if theme_path.is_file():
        app.setStyleSheet(apply_tokens(theme_path.read_text(encoding="utf-8")))

    window = UiSandboxWindow(
        initial_page=args.page,
        initial_section=args.section,
        initial_lang=args.lang,
        reset_guides=args.reset_guides,
    )
    return app, window


def run(argv: list[str] | None = None) -> int:
    app, window = build_sandbox_application(argv)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(run())
