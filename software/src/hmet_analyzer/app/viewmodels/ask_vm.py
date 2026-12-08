"""Top-bar AI conversation (U1): messages, streaming, sources, actions and stop.

The reply comes from a chat backend (``hmet_analyzer.agent.chat.ChatBackend``) set by the
app while AI assist is on; with the switch off the backend is ``None`` and the conversation
is cleared. ``stream`` runs on a worker thread; pieces come back through a queued signal and
a generation number drops pieces of a reply that was stopped or cleared.

A backend may also yield ``dict`` events (see ``hmet_analyzer.agent.assistant``): progress
(``status``), the passages used (``sources``), the tools read (``tools``) and a proposed
action (``action``). Page changes run at once; work such as event detection waits for the
user to press Run on the reply. The app supplies the current page and project through
:meth:`set_context_provider` and runs actions through :meth:`set_action_executor`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, Optional

from PySide6.QtCore import Property, QObject, Qt, Signal, Slot

from hmet_analyzer.infrastructure.logging.logger import log_event

# Action card states shown by the bubble.
ACTION_PROPOSED = "proposed"
ACTION_DONE = "done"
ACTION_DISMISSED = "dismissed"
ACTION_FAILED = "failed"


class AskViewModel(QObject):
    messagesChanged = Signal()
    busyChanged = Signal()
    availableChanged = Signal()
    modelRunningChanged = Signal()
    # Worker -> GUI thread: (generation, piece); piece None means the reply ended.
    _piece = Signal(int, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._backend: Any = None
        self._messages: list[dict[str, Any]] = []
        self._busy = False
        self._model_running = False
        self._generation = 0
        self._context_provider: Optional[Callable[[], Any]] = None
        self._action_executor: Optional[Callable[[str, dict[str, Any]], bool]] = None
        self._piece.connect(self._on_piece, Qt.ConnectionType.QueuedConnection)

    # -- wiring ----------------------------------------------------------
    def set_backend(self, backend: Any) -> None:
        """Backend for replies; ``None`` (AI assist off) stops and clears the conversation."""
        if backend is self._backend:
            return
        self.stop()
        self._backend = backend
        if backend is None:
            self._clear()
        self.availableChanged.emit()
        self.refresh_model_running()

    def refresh_model_running(self) -> None:
        """Re-read whether the backend's chat model runs (Settings Start/Stop calls this too)."""
        check = getattr(self._backend, "model_running", None)
        try:
            running = bool(check()) if callable(check) else False
        except Exception:  # noqa: BLE001 - unknown counts as not running
            running = False
        if running != self._model_running:
            self._model_running = running
            self.modelRunningChanged.emit()

    def set_context_provider(self, provider: Optional[Callable[[], Any]]) -> None:
        """``provider()`` returns an ``AssistantContext``; called on the GUI thread at submit."""
        self._context_provider = provider

    def set_action_executor(self, executor: Optional[Callable[[str, dict[str, Any]], bool]]) -> None:
        """``executor(name, args)`` runs one action and returns True when it started."""
        self._action_executor = executor

    # -- properties ------------------------------------------------------
    @Property(bool, notify=availableChanged)
    def available(self) -> bool:
        return self._backend is not None

    @Property("QVariantList", notify=messagesChanged)
    def messages(self) -> list[dict[str, Any]]:
        return [dict(m) for m in self._messages]

    @Property(bool, notify=modelRunningChanged)
    def modelRunning(self) -> bool:
        return self._model_running

    @Property(int, notify=messagesChanged)
    def count(self) -> int:
        return len(self._messages)

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    # -- slots -----------------------------------------------------------
    @Slot(str, result=bool)
    def submit(self, text: str) -> bool:
        question = str(text or "").strip()
        backend = self._backend
        if not question or backend is None:
            return False
        self.stop()
        self.refresh_model_running()
        history = [_turn(m) for m in self._messages]
        context = self._read_context()
        self._messages.append({"role": "user", "text": question, "streaming": False})
        self._messages.append(_assistant_message())
        self._generation += 1
        generation = self._generation
        self._set_busy(True)
        self.messagesChanged.emit()
        template = getattr(backend, "reply_template", None)
        if isinstance(template, str):
            # The echo (shown while no model is loaded) speaks the UI language.
            backend.reply_template = self.tr("The local model is not started, so there is no written answer yet. Matching passages from the software documents are listed below. Start the model in Settings, AI assistant, to get a full answer.")
        if isinstance(getattr(backend, "no_material_text", None), str):
            backend.no_material_text = self.tr("The local model is not started and no matching passage was found. Start the model in Settings, AI assistant, to get an answer.")
        if isinstance(getattr(backend, "truncated_text", None), str):
            backend.truncated_text = self.tr("(The answer reached the length limit and was cut off. Ask a narrower question for the rest.)")
        threading.Thread(
            target=self._run,
            args=(backend, history, question, context, generation),
            name="ask-reply",
            daemon=True,
        ).start()
        return True

    @Slot()
    def stop(self) -> None:
        if not self._busy:
            return
        backend = self._backend
        if backend is not None:
            try:
                backend.cancel()
            except Exception as exc:  # noqa: BLE001
                log_event("ui.ask_cancel_failed", "Chat cancel failed", level="WARNING", error=str(exc))
        self._generation += 1
        self._finish_reply()

    @Slot()
    def newChat(self) -> None:
        self.stop()
        self._clear()

    @Slot(int)
    def runAction(self, index: int) -> None:
        """Run the action proposed in message ``index`` (the Run button on its card)."""
        action = self._action_at(index)
        if action is None or action.get("state") != ACTION_PROPOSED:
            return
        action["state"] = ACTION_DONE if self._execute(action) else ACTION_FAILED
        self.messagesChanged.emit()

    @Slot(int)
    def dismissAction(self, index: int) -> None:
        action = self._action_at(index)
        if action is None or action.get("state") != ACTION_PROPOSED:
            return
        action["state"] = ACTION_DISMISSED
        self.messagesChanged.emit()

    # -- internals -------------------------------------------------------
    def _read_context(self) -> Any:
        provider = self._context_provider
        if provider is None:
            return None
        try:
            return provider()
        except Exception as exc:  # noqa: BLE001 - the question still goes out without context
            log_event("ui.ask_context_failed", "Reading the assistant context failed", level="WARNING", error=str(exc))
            return None

    def _run(self, backend: Any, history: list[Any], question: str, context: Any, generation: int) -> None:
        try:
            try:
                if context is not None and getattr(backend, "accepts_context", False):
                    pieces = backend.stream(history, question, context)
                else:
                    pieces = backend.stream(history, question)
                for piece in pieces:
                    if generation != self._generation:
                        return
                    self._piece.emit(generation, piece if isinstance(piece, dict) else str(piece))
            except RuntimeError as exc:
                if "deleted" in str(exc):
                    return  # the view model went away (AI assist off, app closing)
                log_event("ui.ask_reply_failed", "Chat reply failed", level="WARNING", error=str(exc))
                self._piece.emit(generation, {"type": "error"})
            except Exception as exc:  # noqa: BLE001 - shown as the end of the reply
                log_event("ui.ask_reply_failed", "Chat reply failed", level="WARNING", error=str(exc))
                self._piece.emit(generation, {"type": "error"})
            self._piece.emit(generation, None)
        except RuntimeError:
            pass  # signal source deleted while the reply finished

    def _on_piece(self, generation: int, piece: object) -> None:
        if generation != self._generation or not self._messages:
            return
        if piece is None:
            self._finish_reply()
            return
        last = self._messages[-1]
        if last.get("role") != "assistant":
            return
        if isinstance(piece, dict):
            self._apply_event(last, piece)
        else:
            last["text"] = str(last.get("text", "")) + str(piece)
            last["status"] = ""
        self.messagesChanged.emit()

    def _apply_event(self, message: dict[str, Any], event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "status":
            message["status"] = self._stage_text(str(event.get("stage") or ""))
        elif kind == "sources":
            items = [dict(item) for item in event.get("items") or [] if isinstance(item, dict)]
            message["sources"] = items
            message["sourceMethod"] = str(event.get("method") or "")
        elif kind == "tools":
            message["tools"] = [str(name) for name in event.get("names") or []]
        elif kind == "action":
            action = {
                "name": str(event.get("name") or ""),
                "risk": str(event.get("risk") or ""),
                "args": dict(event.get("args") or {}),
                "label": self._action_label(event),
                "state": ACTION_PROPOSED,
            }
            message["action"] = action
            if action["risk"] == "navigate":
                # Opening a page changes nothing in the project, so it runs at once.
                action["state"] = ACTION_DONE if self._execute(action) else ACTION_FAILED
        elif kind == "error":
            message["status"] = ""
            message["failed"] = True
            if not message.get("text"):
                message["text"] = self.tr("The reply failed. Check that the local model is running in Settings, AI assistant.")

    def _execute(self, action: dict[str, Any]) -> bool:
        executor = self._action_executor
        if executor is None:
            return False
        try:
            return bool(executor(str(action.get("name") or ""), dict(action.get("args") or {})))
        except Exception as exc:  # noqa: BLE001 - shown on the card
            log_event("ui.ask_action_failed", "Assistant action failed", level="WARNING", error=str(exc), action=action.get("name"))
            return False

    def _action_at(self, index: int) -> Optional[dict[str, Any]]:
        if not 0 <= int(index) < len(self._messages):
            return None
        action = self._messages[int(index)].get("action")
        return action if isinstance(action, dict) else None

    def _stage_text(self, stage: str) -> str:
        if stage == "searching":
            return self.tr("Searching the documents…")
        if stage == "reading_project":
            return self.tr("Reading project data…")
        if stage == "answering":
            return self.tr("Writing the answer…")
        return ""

    def _action_label(self, event: dict[str, Any]) -> str:
        name = str(event.get("name") or "")
        args = dict(event.get("args") or {})
        if name == "navigate_page":
            return self.tr("Open page: {page}").format(page=_page_label(str(args.get("page") or "")))
        if name == "run_event_detection":
            if args.get("scope") == "all":
                return self.tr("Run event detection on all recordings, with the settings on the Events page")
            return self.tr("Run event detection on the ticked recordings, with the settings on the Events page")
        return name

    def _finish_reply(self) -> None:
        changed = False
        for message in self._messages:
            if message.get("streaming"):
                message["streaming"] = False
                message["status"] = ""
                changed = True
        self._set_busy(False)
        if changed:
            self.messagesChanged.emit()

    def _clear(self) -> None:
        self._generation += 1
        self._set_busy(False)
        if self._messages:
            self._messages = []
            self.messagesChanged.emit()

    def _set_busy(self, busy: bool) -> None:
        if self._busy != busy:
            self._busy = busy
            self.busyChanged.emit()


def _assistant_message() -> dict[str, Any]:
    return {
        "role": "assistant",
        "text": "",
        "streaming": True,
        "status": "",
        "sources": [],
        "sourceMethod": "",
        "tools": [],
        "action": None,
        "failed": False,
    }


def _page_label(key: str) -> str:
    from hmet_analyzer.app.shell.shell_controller import LABELS, label

    return label(key) if key in LABELS else key


def _turn(message: dict[str, Any]) -> Any:
    from hmet_analyzer.agent.chat import ChatTurn

    role = "user" if message.get("role") == "user" else "assistant"
    return ChatTurn(role=role, text=str(message.get("text", "")))
