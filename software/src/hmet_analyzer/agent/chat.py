"""Chat backends for the top-bar assistant (U1).

The view model only knows :class:`ChatBackend`. :class:`EchoChatBackend` replays the
question so the bubble works without a model. :class:`LocalModelChatBackend` answers with
the local chat model once it is started (Settings, AI assistant, Start) and falls back to
the echo while it is not running. Docs search and page tools come later.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ChatTurn:
    """One message of the conversation: ``role`` is "user" or "assistant"."""

    role: str
    text: str


class ChatBackend(Protocol):
    """Streams one reply. ``stream`` runs on a worker thread; ``cancel`` may come from any thread."""

    def stream(self, history: Sequence[ChatTurn], text: str) -> Iterator[str]: ...

    def cancel(self) -> None: ...


class EchoChatBackend:
    """Demo backend: replays a fixed echo of the question in small pieces.

    ``reply_template`` gets the question as ``{question}``; the view model passes a
    translated template so the echo follows the UI language.
    """

    def __init__(
        self,
        *,
        reply_template: str = "(Demo echo) You asked: “{question}”.",
        chunk_chars: int = 2,
        delay_s: float = 0.03,
    ) -> None:
        self.reply_template = reply_template
        self._chunk = max(1, int(chunk_chars))
        self._delay = max(0.0, float(delay_s))
        self._cancel = threading.Event()

    def stream(self, history: Sequence[ChatTurn], text: str) -> Iterator[str]:
        self._cancel.clear()
        full = self.reply_template.replace("{question}", str(text).strip())
        for start in range(0, len(full), self._chunk):
            if self._cancel.is_set():
                return
            if self._delay:
                time.sleep(self._delay)
            if self._cancel.is_set():
                return
            yield full[start:start + self._chunk]

    def cancel(self) -> None:
        self._cancel.set()


LOCAL_SYSTEM_PROMPT = (
    "You are the assistant inside HMET Analyzer, a desktop program for analysing head-mounted "
    "eye-tracking recordings. Answer briefly and plainly, in the language of the question. "
    "If you do not know, say so."
)


class LocalModelChatBackend:
    """Answers with the running local chat model; the echo stands in while no model runs.

    The manager is a ``LocalModelManager`` (or a stand-in with ``status`` and ``chat``).
    This backend never starts a model: loading happens only from Settings.
    """

    def __init__(
        self,
        manager: Any,
        *,
        fallback: EchoChatBackend | None = None,
        max_tokens: int = 512,
        chunk_chars: int = 3,
        system_prompt: str = LOCAL_SYSTEM_PROMPT,
    ) -> None:
        self._manager = manager
        self._fallback = fallback if fallback is not None else EchoChatBackend()
        self._max_tokens = int(max_tokens)
        self._chunk = max(1, int(chunk_chars))
        self._system_prompt = system_prompt
        self._cancel = threading.Event()

    # The view model sets a translated echo text through this attribute.
    @property
    def reply_template(self) -> str:
        return self._fallback.reply_template

    @reply_template.setter
    def reply_template(self, value: str) -> None:
        self._fallback.reply_template = value

    def model_running(self) -> bool:
        try:
            return bool((self._manager.status() or {}).get("running"))
        except Exception:  # noqa: BLE001 - an unreadable status counts as not running
            return False

    def stream(self, history: Sequence[ChatTurn], text: str) -> Iterator[str]:
        self._cancel.clear()
        if not self.model_running():
            yield from self._fallback.stream(history, text)
            return
        messages: list[dict[str, str]] = [{"role": "system", "content": self._system_prompt}]
        for turn in history:
            if turn.role in ("user", "assistant") and turn.text:
                messages.append({"role": turn.role, "content": turn.text})
        messages.append({"role": "user", "content": str(text).strip()})
        result = self._manager.chat(messages, max_tokens=self._max_tokens, temperature=0.3)
        content = str((result or {}).get("content", "") or "").strip()
        for start in range(0, len(content), self._chunk):
            if self._cancel.is_set():
                return
            yield content[start:start + self._chunk]

    def cancel(self) -> None:
        self._cancel.set()
        self._fallback.cancel()


__all__ = ["ChatBackend", "ChatTurn", "EchoChatBackend", "LocalModelChatBackend", "LOCAL_SYSTEM_PROMPT"]
