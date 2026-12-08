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
import logging
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.app_preferences import (
    AppPreferences,
    ModelImportLink,
    ThirdPartySourceLink,
    normalize_preferences,
    validate_preferences,
)
from hmet_analyzer.application.services.app_settings_service import AppSettingsService
from hmet_analyzer.app.workers.task_runner import TaskRunner

logger = logging.getLogger(__name__)

# Group identifiers exposed to the workspace; "恢复默认" works per group.
PREFERENCE_GROUPS = ("general", "video", "sync", "aoi", "model_import")

_SCAN_TASK_ID = "settings.model_import.scan"
_VERIFY_TASK_ID = "settings.model_import.verify"
_DOWNLOAD_TASK_ID = "settings.model_import.download"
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
    # True while a scan/verify/download task runs on the TaskRunner.
    model_import_busy_changed = Signal(bool)
    # Download lifecycle signals (M2).
    asset_download_started = Signal(str)
    asset_download_progress = Signal(str, float, str)  # key, ratio (0..1 or -1), text
    asset_download_finished = Signal(str, bool, str)   # key, ok, message
    # Byte-level progress for the download queue: key, phase, done, total.
    # ``object`` because batch sizes can exceed 32-bit int.
    asset_download_bytes = Signal(str, str, object, object)
    # Exactly one per started download, emitted right after asset_download_finished
    # (the link is saved first and the busy flag is already cleared).
    asset_download_result = Signal(str, bool, str, str)  # key, ok, reason, message
    # Emitted after isolated model_import persistence writeback succeeds.
    model_links_persisted = Signal(object)  # AppPreferences committed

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
        self._active_download_key = ""
        self._download_cancel_event: threading.Event | None = None
        self._download_seq = 0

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
            self.save_failed.emit(error or self.tr("Saving settings failed"))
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
            self.model_import_status.emit(self.tr("Select a folder to scan first."))
            return False
        self._model_import_busy = True
        self.model_import_busy_changed.emit(True)
        self.model_import_status.emit(self.tr("Scanning and computing SHA-256…"))
        port = self._model_import_port

        def progress(count: int, name: str) -> None:
            self.model_import_status.emit(self.tr("Verified {count} file(s): {name}").format(count=count, name=name))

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
            self.model_import_status.emit(self.tr("Scan failed: {message}").format(message=message))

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
        self.model_import_status.emit(self.tr("Verifying the selected file…"))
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
            self.model_import_status.emit(self.tr("Verification failed: {message}").format(message=message))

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
                self.tr("Scan finished: no linkable model files found ({scanned} files checked).").format(scanned=scanned)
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
            self.tr(", {duplicates} file(s) had several copies (the first was used)").format(duplicates=len(duplicates)) if duplicates else ""
        )
        self.model_import_status.emit(
            self.tr("Scan finished: {matched} new model link(s){duplicate_note}; click “Apply settings” to save.").format(matched=len(matched), duplicate_note=duplicate_note)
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
            self.model_import_status.emit(self.tr("Verified and linked: {key}; click “Apply settings” to save.").format(key=key))
            return
        reason = str(getattr(status, "reason", "") or "unknown")
        if reason == "size_mismatch":
            detail = (
                self.tr("Size mismatch (expected {status} bytes, got {status2} bytes)").format(status=getattr(status, 'expected_size', 0), status2=getattr(status, 'actual_size', '?'))
            )
        elif reason == "hash_mismatch":
            detail = (
                self.tr("SHA-256 mismatch (expected {value}…, got {value2}…)").format(value=getattr(status, 'expected_sha256', '')[:12], value2=getattr(status, 'actual_sha256', '')[:12] or '?')
            )
        else:
            detail = self.tr("The file does not exist or is not readable")
        # A mismatched file must never enter the draft (source-pinned lineage).
        self.model_import_status.emit(self.tr("Verification failed: {detail}. No link was created.").format(detail=detail))

    # -- official-source downloads & isolated writeback (M2) ---------------
    def set_model_download_root(self, folder: str) -> None:
        """Update the draft download root (persisted on apply or download)."""
        cleaned = str(folder or "").strip()
        self._draft = normalize_preferences(
            replace(
                self._draft,
                model_import=replace(self._draft.model_import, download_root=cleaned),
            )
        )
        self._publish()
        self.model_import_changed.emit()

    def set_model_assistant_settings(
        self,
        *,
        llm_vram_cap_mib: int | None = None,
        llm_download_source: str | None = None,
        llm_chat_model: str | None = None,
        llm_load_embedding: bool | None = None,
        llm_ctx_tokens: int | None = None,
    ) -> None:
        """Save the AI assistant choices (graphics memory limit, download site, models to load,
        context size) straight to the committed preferences."""
        changes: dict[str, Any] = {}
        if llm_chat_model is not None:
            changes["llm_chat_model"] = str(llm_chat_model)
        if llm_load_embedding is not None:
            changes["llm_load_embedding"] = bool(llm_load_embedding)
        if llm_ctx_tokens is not None:
            changes["llm_ctx_tokens"] = int(llm_ctx_tokens)
        if llm_vram_cap_mib is not None:
            changes["llm_vram_cap_mib"] = int(llm_vram_cap_mib)
        if llm_download_source is not None:
            changes["llm_download_source"] = str(llm_download_source)
        if not changes:
            return
        self._persist_model_import_change(update_fn=lambda mi: replace(mi, **changes))

    def external_mcp_settings(self) -> dict[str, Any]:
        general = self._committed.general
        return {
            "enabled": bool(general.external_mcp_enabled),
            "port": int(general.external_mcp_port),
            "key": str(general.external_mcp_key),
        }

    def set_external_mcp(
        self, *, enabled: bool | None = None, port: int | None = None, key: str | None = None
    ) -> bool:
        """Save the external connection settings at once (like the AI assist switch)."""
        changes: dict[str, Any] = {}
        if enabled is not None:
            changes["external_mcp_enabled"] = bool(enabled)
        if port is not None:
            changes["external_mcp_port"] = int(port)
        if key is not None:
            changes["external_mcp_key"] = str(key)
        if not changes:
            return True
        next_committed = normalize_preferences(
            replace(self._committed, general=replace(self._committed.general, **changes))
        )
        saved, error = self._service.save_or_keep(next_committed)
        self._draft = normalize_preferences(replace(self._draft, general=replace(self._draft.general, **changes)))
        if saved is None:
            self.save_failed.emit(error or self.tr("Saving the external connection settings failed"))
            self._publish()
            return False
        self._committed = saved
        self._publish()
        return True

    def set_ai_assist_enabled(self, enabled: bool) -> bool:
        """Save the AI assist switch straight to the committed preferences (it takes effect at once).

        Other unsaved draft changes stay in the draft. Returns False when saving failed.
        """
        value = bool(enabled)
        next_committed = normalize_preferences(
            replace(self._committed, general=replace(self._committed.general, ai_assist_enabled=value))
        )
        saved, error = self._service.save_or_keep(next_committed)
        self._draft = normalize_preferences(
            replace(self._draft, general=replace(self._draft.general, ai_assist_enabled=value))
        )
        if saved is None:
            self.save_failed.emit(error or self.tr("Saving the AI assist switch failed"))
            self._publish()
            return False
        self._committed = saved
        self._publish()
        return True

    def cancel_active_download(self) -> bool:
        """Signal any active model or library download to stop."""
        if self._download_cancel_event is None or not self._active_download_key:
            return False
        self._download_cancel_event.set()
        self.model_import_status.emit(self.tr("Cancelling download…"))
        return True

    def download_model_asset(
        self,
        entry: Any,
        target_root: str = "",
        *,
        persist_download_root: bool = False,
        url_override: str | None = None,
        allow_untrusted_localhost: bool = False,
    ) -> bool:
        """Download and verify one checkpoint, then persist its link in isolation."""
        if self._model_import_busy or self._task_runner is None or self._model_import_port is None:
            return False
        if entry is None:
            return False
        key = str(getattr(entry, "asset_key", "") or "")
        if not key:
            return False
        effective_root = str(
            target_root or getattr(self._draft.model_import, "download_root", "") or ""
        ).strip()

        return self._submit_download_task(
            item_key=key,
            display_name=str(getattr(entry, "component", key)),
            work=lambda cancel_ev, progress_cb: self._model_import_port.download_model_asset(
                entry,
                target_root=effective_root,
                cancel_check=cancel_ev.is_set,
                progress_cb=progress_cb,
                url_override=url_override,
                allow_untrusted_localhost=allow_untrusted_localhost,
            ),
            on_verified=lambda result: self._commit_downloaded_model_link(
                key,
                str(result.dest_path),
                custom_root=effective_root if persist_download_root else "",
            ),
        )

    def download_third_party_source(
        self,
        component_id: str,
        target_root: str = "",
        *,
        revision: str = "",
        persist_download_root: bool = False,
        url_override_map: dict[str, str] | None = None,
        allow_untrusted_localhost: bool = False,
    ) -> bool:
        """Download, unpack & patch one third-party GitHub repo, then persist."""
        if self._model_import_busy or self._task_runner is None or self._model_import_port is None:
            return False
        comp = str(component_id or "").strip()
        if not comp:
            return False
        effective_root = str(
            target_root or getattr(self._draft.model_import, "download_root", "") or ""
        ).strip()
        rev = str(revision or "").strip()
        if not rev and hasattr(self._model_import_port, "get_third_party_source"):
            try:
                rev = str(
                    getattr(self._model_import_port.get_third_party_source(comp), "revision", "")
                )
            except Exception:
                rev = ""

        return self._submit_download_task(
            item_key=f"third_party:{comp}",
            display_name=comp,
            work=lambda cancel_ev, progress_cb: self._model_import_port.download_third_party_source(
                comp,
                target_root=effective_root,
                revision=rev,
                cancel_check=cancel_ev.is_set,
                progress_cb=progress_cb,
                url_override_map=url_override_map,
                allow_untrusted_localhost=allow_untrusted_localhost,
            ),
            on_verified=lambda result: self._commit_downloaded_third_party_link(
                comp,
                str(result.dest_path),
                revision=rev,
                custom_root=effective_root if persist_download_root else "",
            ),
        )

    def _submit_download_task(
        self,
        *,
        item_key: str,
        display_name: str,
        work: Callable[[threading.Event, Callable[[Any], None]], Any],
        on_verified: Callable[[Any], None],
    ) -> bool:
        cancel_ev = threading.Event()
        # TaskRunner frees a task id only after its success handler returns, so
        # every download needs its own id.
        self._download_seq += 1
        task_id = f"{_DOWNLOAD_TASK_ID}.{self._download_seq}"
        self._model_import_busy = True
        self._active_download_key = item_key
        self._download_cancel_event = cancel_ev
        self.model_import_busy_changed.emit(True)
        self.asset_download_started.emit(item_key)
        self.model_import_status.emit(
            self.tr("Downloading {name}…").format(name=display_name)
        )

        def on_progress(prog: Any) -> None:
            done = int(getattr(prog, "bytes_downloaded", 0) or 0)
            total = int(getattr(prog, "total_bytes", 0) or 0)
            phase = str(getattr(prog, "phase", "downloading") or "downloading")
            ratio = (done / total) if total > 0 else -1.0
            if phase == "verifying":
                text = self.tr("Verifying {name}…").format(name=display_name)
            elif phase == "extracting":
                text = self.tr("Extracting {name}…").format(name=display_name)
            elif total > 0:
                text = self.tr("Downloading {name}: {done:.1f} / {total:.1f} MB").format(
                    name=display_name,
                    done=done / (1024.0 * 1024.0),
                    total=total / (1024.0 * 1024.0),
                )
            else:
                text = self.tr("Downloading {name}: {done:.1f} MB").format(
                    name=display_name,
                    done=done / (1024.0 * 1024.0),
                )
            self.asset_download_progress.emit(item_key, float(ratio), text)
            self.asset_download_bytes.emit(item_key, phase, done, total)
            self.model_import_status.emit(text)

        def run_work() -> Any:
            return work(cancel_ev, on_progress)

        def succeeded(_task_id: str, result: Any) -> None:
            self._model_import_busy = False
            self._active_download_key = ""
            self._download_cancel_event = None
            self.model_import_busy_changed.emit(False)
            ok = bool(getattr(result, "ok", False))
            message = str(getattr(result, "message", "") or "")
            if ok and getattr(result, "dest_path", None) is not None:
                try:
                    on_verified(result)
                except Exception as error:
                    # The queue waits for a result, so this must still end the item.
                    logger.exception("Could not save the link for %s", item_key)
                    failed(_task_id, error)
                    return
                self.model_import_status.emit(
                    self.tr("Ready: {name}").format(name=display_name)
                )
                self.asset_download_finished.emit(item_key, True, message)
                self.asset_download_result.emit(item_key, True, "ok", message)
            else:
                reason = str(getattr(result, "reason", "") or "") or "error"
                self.model_import_status.emit(message or self.tr("Download failed."))
                self.asset_download_finished.emit(item_key, False, message)
                self.asset_download_result.emit(item_key, False, reason, message)

        def failed(_task_id: str, error: Any) -> None:
            self._model_import_busy = False
            self._active_download_key = ""
            self._download_cancel_event = None
            self.model_import_busy_changed.emit(False)
            message = getattr(error, "message", None) or str(error)
            self.model_import_status.emit(
                self.tr("Download failed: {message}").format(message=message)
            )
            self.asset_download_finished.emit(item_key, False, message)
            self.asset_download_result.emit(item_key, False, "error", message)

        try:
            self._task_runner.submit(
                run_work,
                task_id=task_id,
                on_succeeded=succeeded,
                on_failed=failed,
            )
        except Exception:
            self._model_import_busy = False
            self._active_download_key = ""
            self._download_cancel_event = None
            self.model_import_busy_changed.emit(False)
            raise
        return True

    def _commit_downloaded_model_link(
        self,
        asset_key: str,
        resolved_path: str,
        *,
        custom_root: str = "",
    ) -> None:
        new_link = ModelImportLink(
            path=str(resolved_path),
            sha256_verified=True,
            linked_at_utc=_utc_now_iso(),
        )
        self._persist_model_import_change(
            update_fn=lambda mi: replace(
                mi,
                links={**dict(mi.links or {}), asset_key: new_link},
                download_root=custom_root or mi.download_root,
            )
        )

    def _commit_downloaded_third_party_link(
        self,
        component_id: str,
        resolved_path: str,
        *,
        revision: str = "",
        custom_root: str = "",
    ) -> None:
        new_link = ThirdPartySourceLink(
            path=str(resolved_path),
            revision=revision,
            installed_at_utc=_utc_now_iso(),
        )
        self._persist_model_import_change(
            update_fn=lambda mi: replace(
                mi,
                third_party_links={
                    **dict(getattr(mi, "third_party_links", {}) or {}),
                    component_id: new_link,
                },
                download_root=custom_root or mi.download_root,
            )
        )

    def _persist_model_import_change(
        self,
        *,
        update_fn: Callable[[Any], Any],
    ) -> None:
        """Persist ONLY ``model_import`` onto committed preferences.

        Unrelated dirty draft changes in other tabs stay intact in ``_draft``.
        """
        next_committed = normalize_preferences(
            replace(
                self._committed,
                model_import=update_fn(self._committed.model_import),
            )
        )
        saved, error = self._service.save_or_keep(next_committed)
        if saved is None:
            # Keep link in draft so the user can retry saving cleanly.
            self._draft = normalize_preferences(
                replace(
                    self._draft,
                    model_import=update_fn(self._draft.model_import),
                )
            )
            self.save_failed.emit(error or self.tr("Saving model link failed"))
            self._publish()
            self.model_import_changed.emit()
            return

        self._committed = saved
        self._draft = normalize_preferences(
            replace(
                self._draft,
                model_import=update_fn(self._draft.model_import),
            )
        )
        self.model_links_persisted.emit(saved)
        self._publish()
        self.model_import_changed.emit()
