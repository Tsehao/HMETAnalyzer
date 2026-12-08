"""Settings > AI assistant > External connection card (roadmap B2).

Wraps the app's external MCP controller (duck-typed: ``state()``, ``set_enabled``,
``set_port``, ``regenerate_key``, ``config_text`` and a ``changed`` signal) and turns its
state into the texts the card shows.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication


class ExternalMcpViewModel(QObject):
    stateChanged = Signal()
    noticeChanged = Signal()

    def __init__(self, controller: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._notice = ""
        changed = getattr(controller, "changed", None)
        if changed is not None:
            changed.connect(self._on_changed)

    def _on_changed(self) -> None:
        self.stateChanged.emit()

    # -- what the card shows -----------------------------------------------------------
    @Property("QVariantMap", notify=stateChanged)
    def state(self) -> dict[str, Any]:
        raw = dict(self._controller.state() or {})
        running = bool(raw.get("running"))
        enabled = bool(raw.get("enabled"))
        ai_on = bool(raw.get("aiOn"))
        error = str(raw.get("error") or "")
        if not ai_on:
            status, tone = self.tr("Off"), "neutral"
            note = self.tr("Turn on AI assist above to allow outside tools.")
        elif error == "start_failed":
            status, tone = self.tr("Failed"), "danger"
            note = self.tr("The connection could not start. Try another port.")
        elif running:
            status, tone = self.tr("On"), "success"
            note = ""
            moved = int(raw.get("movedFrom") or 0)
            if moved:
                note = self.tr(
                    "Port %1 was in use by another program, so port %2 is used now. "
                    "Copy the configuration again for tools set up with the old port."
                ).replace("%1", str(moved)).replace("%2", str(raw.get("port") or ""))
        else:
            status, tone, note = self.tr("Off"), "neutral", ""
        clients = []
        for item in raw.get("clients") or []:
            seen = float(item.get("lastSeen") or 0)
            clients.append(
                {
                    "name": str(item.get("name") or ""),
                    "version": str(item.get("version") or ""),
                    "detail": self.tr("Last used %1 · %2 calls")
                    .replace("%1", datetime.fromtimestamp(seen).strftime("%H:%M") if seen else "-")
                    .replace("%2", str(int(item.get("calls") or 0))),
                }
            )
        return {
            "enabled": enabled,
            "aiOn": ai_on,
            "running": running,
            "port": int(raw.get("port") or 0),
            "url": str(raw.get("url") or ""),
            "keyText": ("…" + str(raw.get("keyTail"))) if raw.get("hasKey") else self.tr("Made when first switched on"),
            "statusText": status,
            "statusTone": tone,
            "note": note,
            "clients": clients,
            "clientsText": self.tr("No tool has connected since the connection started.") if running and not clients else "",
        }

    @Property(str, notify=noticeChanged)
    def notice(self) -> str:
        return self._notice

    def _set_notice(self, text: str) -> None:
        self._notice = text
        self.noticeChanged.emit()

    # -- actions -------------------------------------------------------------------------
    @Slot(bool)
    def setEnabled(self, enabled: bool) -> None:
        self._set_notice("")
        self._controller.set_enabled(bool(enabled))
        self.stateChanged.emit()

    @Slot(str, result=bool)
    def setPort(self, text: str) -> bool:
        try:
            port = int(str(text).strip())
        except ValueError:
            port = 0
        ok = bool(self._controller.set_port(port)) if port else False
        self._set_notice("" if ok else self.tr("Enter a port number from 1024 to 65535."))
        self.stateChanged.emit()
        return ok

    @Slot()
    def regenerateKey(self) -> None:
        self._controller.regenerate_key()
        self._set_notice(self.tr("New access key made. Tools set up with the old key must be set up again."))
        self.stateChanged.emit()

    @Slot(str)
    def copyConfig(self, kind: str) -> None:
        text = str(self._controller.config_text(str(kind)) or "")
        if not text:
            self._set_notice(self.tr("Switch the connection on first."))
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        names = {"claude": "Claude Code", "codex": "Codex", "json": "JSON"}
        self._set_notice(
            self.tr("%1 configuration copied. It contains the access key: do not share it.").replace(
                "%1", names.get(str(kind), str(kind))
            )
        )


__all__ = ["ExternalMcpViewModel"]
