"""Settings draft state machine binding the workspace to the preference service.

Implements plan step 9: every edit lands in an immutable draft, "应用" is
enabled only for a valid dirty draft, "放弃" restores the committed values,
"恢复默认" fills the *current group* of the draft with built-in defaults and
still requires an explicit apply.  Persistence failures keep both the last
committed configuration and the retryable draft — the UI never shows a fake
success.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.app_preferences import (
    AppPreferences,
    ModelImportLink,
    normalize_preferences,
    validate_preferences,
)
from hmet_analyzer.application.services.app_settings_service import AppSettingsService
from hmet_analyzer.app.workers.task_runner import TaskRunner

# Group identifiers exposed to the workspace; "恢复默认" works per group.
PREFERENCE_GROUPS = ("general", "video", "sync", "aoi", "model_import")

_SCAN_TASK_ID = "settings.model_import.scan"
_VERIFY_TASK_ID = "settings.model_import.verify"
_DISCOVERY_PROBE_TASK_ID = "settings.discovery_probe"
_HARDWARE_PROBE_TASK_ID = "settings.hardware_probe"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SettingsController(QObject):
    """Owns committed vs. draft preferences for the settings workspace."""

    draft_changed = Signal(object)  # AppPreferences draft
    state_changed = Signal(bool, bool)  # (dirty, valid)
    save_failed = Signal(str)
    saved = Signal(object)  # AppPreferences committed
    # Model-import group: emitted after a scan/verify/clear result mutated the
    # draft links; the workspace re-reads ``draft.model_import`` and rebuilds.
    model_import_changed = Signal()
    # One-line scan/verify progress and result text for the models page.
    model_import_status = Signal(str)
    # True while a scan/verify task runs on the TaskRunner.
    model_import_busy_changed = Signal(bool)

    def __init__(
        self,
        service: AppSettingsService,
        committed: AppPreferences,
        parent: QObject | None = None,
        *,
        task_runner: TaskRunner | None = None,
        model_import_port: Any | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._committed = committed
        self._draft = committed
        self._saving = False
        self._task_runner = task_runner
        self._model_import_port = model_import_port
        self._model_import_busy = False

    def rebind_service(
        self, service: AppSettingsService, committed: AppPreferences
    ) -> None:
        """Swap the persistence service and reset the draft to ``committed``.

        Test-isolation seam: replacing the store must also replace the
        captured service, otherwise saves silently land in the previous
        namespace.
        """
        self._service = service
        self._committed = committed
        self._draft = committed
        self._publish()

    # -- state ------------------------------------------------------------
    @property
    def committed(self) -> AppPreferences:
        return self._committed

    @property
    def draft(self) -> AppPreferences:
        return self._draft

    @property
    def dirty(self) -> bool:
        return self._draft != self._committed

    def is_valid(self, draft: AppPreferences | None = None) -> bool:
        return validate_preferences(draft or self._draft).is_valid

    @property
    def validation_messages(self) -> tuple[str, ...]:
        return tuple(issue.message for issue in validate_preferences(self._draft).issues)

    def _publish(self) -> None:
        self.draft_changed.emit(self._draft)
        self.state_changed.emit(self.dirty, self.is_valid())

    # -- draft mutations ---------------------------------------------------
    def update_general(self, **changes) -> None:
        self._draft = normalize_preferences(
            replace(self._draft, general=replace(self._draft.general, **changes))
        )
        self._publish()

    def update_video(self, **changes) -> None:
        self._draft = normalize_preferences(
            replace(self._draft, video=replace(self._draft.video, **changes))
        )
        self._publish()

    def update_sync(self, **changes) -> None:
        self._draft = normalize_preferences(
            replace(self._draft, sync=replace(self._draft.sync, **changes))
        )
        self._publish()

    def update_aoi(self, **changes) -> None:
        self._draft = normalize_preferences(
            replace(self._draft, aoi=replace(self._draft.aoi, **changes))
        )
        self._publish()

    def reset_group_to_defaults(self, group: str) -> None:
        """Fill one group of the draft with built-in defaults (not saved yet)."""
        defaults = self._service.builtin_defaults()
        if group not in PREFERENCE_GROUPS:
            return
        self._draft = normalize_preferences(
            replace(self._draft, **{group: getattr(defaults, group)})
        )
        self._publish()
        if group == "model_import":
            self.model_import_changed.emit()

    # -- persistence -------------------------------------------------------
    def apply(self) -> bool:
        """Persist the draft.  Returns True on success; failures keep both."""
        if self._saving or not self.dirty:
            return False
        if not self.is_valid():
            return False
        self._saving = True
        saved, error = self._service.save_or_keep(self._draft)
        self._saving = False
        if saved is None:
            self.save_failed.emit(error or "设置保存失败")
            return False
        self._committed = saved
        self._draft = saved
        self.saved.emit(saved)
        self._publish()
        return True

    def discard(self) -> None:
        self._draft = self._committed
        self._publish()

    def refresh_committed(self, committed: AppPreferences) -> None:
        """Adopt a configuration committed through another path (e.g. language)."""
        self._committed = committed
        self._draft = committed
        self._publish()

    # -- model import (settings plan §6.6) --------------------------------
    def is_model_import_busy(self) -> bool:
        return self._model_import_busy

    def scan_model_folder(self, folder: str) -> bool:
        """Scan *folder* on the TaskRunner and link hash-matched checkpoints.

        Results land in the draft (not persisted until an explicit apply).
        Returns False when no runner/port is wired or a scan is already
        running; failures keep the draft untouched and report via
        ``model_import_status``.
        """
        if self._model_import_busy or self._task_runner is None or self._model_import_port is None:
            return False
        directory = str(folder or "").strip()
        if not directory:
            self.model_import_status.emit("请先选择要扫描的文件夹。")
            return False
        self._model_import_busy = True
        self.model_import_busy_changed.emit(True)
        self.model_import_status.emit("正在扫描并计算 SHA-256…")
        port = self._model_import_port

        def progress(count: int, name: str) -> None:
            self.model_import_status.emit(f"已校验 {count} 个文件：{name}")

        def work() -> Any:
            return port.scan_folder(directory, progress=progress)

        def succeeded(_task_id: str, report: Any) -> None:
            self._model_import_busy = False
            self.model_import_busy_changed.emit(False)
            self._apply_scan_report(report)

        def failed(_task_id: str, error: Any) -> None:
            self._model_import_busy = False
            self.model_import_busy_changed.emit(False)
            message = getattr(error, "message", None) or str(error)
            self.model_import_status.emit(f"扫描失败：{message}")

        try:
            self._task_runner.submit(
                work,
                task_id=_SCAN_TASK_ID,
                on_succeeded=succeeded,
                on_failed=failed,
            )
        except Exception:
            # Pool rejection must not leave the page stuck on "Scanning…".
            self._model_import_busy = False
            self.model_import_busy_changed.emit(False)
            raise
        return True

    def verify_model_asset(self, entry: Any, file_path: str) -> bool:
        """Verify one manually picked file against its catalog entry.

        A size or hash mismatch is reported and never written into the draft.
        """
        if self._model_import_busy or self._task_runner is None or self._model_import_port is None:
            return False
        if entry is None or not str(file_path or "").strip():
            return False
        self._model_import_busy = True
        self.model_import_busy_changed.emit(True)
        self.model_import_status.emit("正在校验所选文件…")
        port = self._model_import_port
        candidate_path = str(file_path)

        def work() -> Any:
            return port.verify_file(entry, candidate_path)

        def succeeded(_task_id: str, status: Any) -> None:
            self._model_import_busy = False
            self.model_import_busy_changed.emit(False)
            self._apply_verify_status(entry, status, candidate_path)

        def failed(_task_id: str, error: Any) -> None:
            self._model_import_busy = False
            self.model_import_busy_changed.emit(False)
            message = getattr(error, "message", None) or str(error)
            self.model_import_status.emit(f"校验失败：{message}")

        try:
            self._task_runner.submit(
                work,
                task_id=_VERIFY_TASK_ID,
                on_succeeded=succeeded,
                on_failed=failed,
            )
        except Exception:
            # Pool rejection must not leave the page stuck on "Verifying…".
            self._model_import_busy = False
            self.model_import_busy_changed.emit(False)
            raise
        return True

    def run_readonly_probe(
        self,
        work: Callable[[], Any],
        *,
        task_id: str,
        on_result: Callable[[Any], None],
    ) -> bool:
        """Run a read-only settings probe on the TaskRunner pool.

        ``on_result`` receives ``work()``'s return value, or ``None`` when the
        work raised.  Returns False when no runner is wired or the pool
        rejected the task; the workspace then keeps its legacy daemon-thread
        path instead of blocking the GUI thread.
        """
        if self._task_runner is None:
            return False

        def succeeded(_task_id: str, result: Any) -> None:
            on_result(result)

        def failed(_task_id: str, _error: Any) -> None:
            on_result(None)

        try:
            self._task_runner.submit(
                work,
                task_id=task_id,
                on_succeeded=succeeded,
                on_failed=failed,
            )
        except Exception:
            return False
        return True

    def clear_model_link(self, asset_key: str) -> bool:
        """Drop one link from the draft (takes effect on the next apply)."""
        links = dict(self._draft.model_import.links or {})
        if asset_key not in links:
            return False
        del links[asset_key]
        self._draft = normalize_preferences(
            replace(
                self._draft,
                model_import=replace(self._draft.model_import, links=links),
            )
        )
        self._publish()
        self.model_import_changed.emit()
        return True

    def _apply_scan_report(self, report: Any) -> None:
        matched = dict(getattr(report, "matched", {}) or {})
        duplicates = dict(getattr(report, "duplicates", {}) or {})
        scanned = int(getattr(report, "scanned_file_count", 0) or 0)
        if not matched:
            self.model_import_status.emit(
                f"扫描完成：未发现可关联的模型文件（校验 {scanned} 个文件）。"
            )
            self.model_import_changed.emit()
            return
        links = dict(self._draft.model_import.links or {})
        for key, path in matched.items():
            links[key] = ModelImportLink(
                path=str(path),
                sha256_verified=True,
                linked_at_utc=_utc_now_iso(),
            )
        self._draft = normalize_preferences(
            replace(
                self._draft,
                model_import=replace(self._draft.model_import, links=links),
            )
        )
        self._publish()
        self.model_import_changed.emit()
        duplicate_note = (
            f"，{len(duplicates)} 个文件存在多副本（已取第一个）" if duplicates else ""
        )
        self.model_import_status.emit(
            f"扫描完成：新关联 {len(matched)} 个模型{duplicate_note}；点击“应用设置”保存。"
        )

    def _apply_verify_status(self, entry: Any, status: Any, verified_path: str) -> None:
        key = str(getattr(entry, "asset_key", "") or "")
        ok = bool(getattr(status, "ok", False))
        if ok:
            links = dict(self._draft.model_import.links or {})
            links[key] = ModelImportLink(
                path=str(verified_path),
                sha256_verified=True,
                linked_at_utc=_utc_now_iso(),
            )
            self._draft = normalize_preferences(
                replace(
                    self._draft,
                    model_import=replace(self._draft.model_import, links=links),
                )
            )
            self._publish()
            self.model_import_changed.emit()
            self.model_import_status.emit(f"校验通过，已关联：{key}；点击“应用设置”保存。")
            return
        reason = str(getattr(status, "reason", "") or "unknown")
        if reason == "size_mismatch":
            detail = (
                f"大小不符（期望 {getattr(status, 'expected_size', 0)} 字节，"
                f"实际 {getattr(status, 'actual_size', '?')} 字节）"
            )
        elif reason == "hash_mismatch":
            detail = (
                f"SHA-256 不符（期望 {getattr(status, 'expected_sha256', '')[:12]}…，"
                f"实际 {getattr(status, 'actual_sha256', '')[:12] or '?'}…）"
            )
        else:
            detail = "文件不存在或不可读"
        # A mismatched file must never enter the draft (source-pinned lineage).
        self.model_import_status.emit(f"校验未通过：{detail}。未建立关联。")
