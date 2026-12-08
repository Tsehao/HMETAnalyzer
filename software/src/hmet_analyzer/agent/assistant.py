"""The in-app assistant's answer pipeline (roadmap A3, A4).

One question goes through fixed steps; the model only writes the final text and, when the
word lists cannot tell, picks an action from a closed list:

1. :func:`classify_question` sorts the question by fixed word lists into a :class:`Route`.
2. Material is gathered by the program, not by the model:
   * docs questions: docs search (same language preferred, kind boost per route, page boost);
   * project-data questions: read-only tools chosen by keywords;
   * action requests: an :class:`~hmet_analyzer.agent.actions.ActionProposal`.
3. :func:`build_messages` puts rules, current page, material and recent turns into the prompt.
4. :class:`AssistantChatBackend` streams the reply and reports progress as events.

``AssistantChatBackend.stream`` yields ``str`` pieces of the reply text and ``dict`` events:
``{"type": "status", "stage": "searching" | "reading_project" | "answering"}``,
``{"type": "sources", "items": [...]}``, ``{"type": "action", ...}`` and
``{"type": "truncated"}`` (the reply was cut at the length limit even after one
continuation; ``truncated_text`` follows as text).

No Qt here: the view model runs ``stream`` on a worker thread.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from headgaze_v01.api.knowledge import estimate_tokens

from .actions import (
    ActionProposal,
    choice_schema,
    looks_like_request,
    match_action,
    match_page,
    proposal_from_choice,
)
from .chat import ChatTurn, EchoChatBackend

logger = logging.getLogger(__name__)


class Route(str, Enum):
    SOFTWARE = "software"
    ERROR = "error"
    CONCEPT = "concept"
    PROJECT_DATA = "project_data"
    ACTION = "action"
    CHAT = "chat"


@dataclass(frozen=True)
class AssistantContext:
    """What the app knows when the question is asked; read on the GUI thread."""

    page_key: str = ""
    page_label: str = ""
    project_id: str = ""
    project_name: str = ""
    recording_id: str = ""


@dataclass(frozen=True)
class Source:
    """One passage given to the model, also shown under the reply."""

    number: int
    source_id: str
    title: str
    text: str
    kind: str

    def to_item(self) -> dict[str, Any]:
        excerpt = self.text if len(self.text) <= 600 else self.text[:600].rstrip() + "…"
        return {
            "number": self.number,
            "source": self.source_id,
            "title": self.title,
            "kind": self.kind,
            "excerpt": excerpt,
        }


@dataclass
class Material:
    sources: list[Source] = field(default_factory=list)
    tool_text: str = ""
    tools_used: list[str] = field(default_factory=list)
    action: Optional[ActionProposal] = None
    method: str = ""


# --- 1. classification ----------------------------------------------------------------

_CJK_RE = re.compile(r"[㐀-鿿]")
_PROJECT_WORDS = (
    "这个项目", "当前项目", "本项目", "我的项目", "项目里", "项目中", "我的录制", "这份录制", "当前录制",
    "几份", "多少份", "多少个录制", "多少条录制",
    "thisproject", "currentproject", "myproject", "myrecording", "thisrecording", "howmanyrecordings",
)
_ORDINAL_RE = re.compile(r"第\s*([0-9]+|[一二三四五六七八九十]+)\s*(份|个|条)")
# A problem report even when the question also asks "what is" (an error code, a failure).
_STRONG_ERROR_WORDS = (
    "报错", "失败", "出错", "崩溃", "闪退", "打不开", "找不到", "怎么解决", "提示",
    "failed", "fail", "failure", "exception", "traceback", "crash", "outofmemory",
)
# A problem report unless the question is a concept question ("what is temporal error").
_WEAK_ERROR_WORDS = (
    "错误", "异常", "无法", "不能", "请先", "为什么", "原因", "不足",
    "error", "cannot", "can't", "unable", "why",
)
_ERROR_CODE_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+){1,}\b")
_CONCEPT_WORDS = (
    "什么是", "是什么意思", "的意思", "区别", "的定义", "定义是", "怎么定义", "如何定义", "原理", "概念",
    "误差",
    "whatis", "whatare", "differencebetween", "definition", "meaningof", "whatdoes", "mean",
)
_CHAT_RE = re.compile(r"^(你好|您好|嗨|在吗|谢谢|多谢|好的|hi|hello|hey|thanks|thankyou|ok)[!！。.~～]*$", re.I)


def detect_language(text: str) -> str:
    return "zh" if _CJK_RE.search(str(text or "")) else "en"


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _content_route(text: str) -> Route:
    """Route for a question that is not an action request."""
    squashed = _squash(text)
    if any(word in squashed for word in _PROJECT_WORDS) or _ORDINAL_RE.search(text or ""):
        return Route.PROJECT_DATA
    if any(word in squashed for word in _STRONG_ERROR_WORDS) or _ERROR_CODE_RE.search(text or ""):
        return Route.ERROR
    if any(word in squashed for word in _CONCEPT_WORDS):
        return Route.CONCEPT
    if any(word in squashed for word in _WEAK_ERROR_WORDS):
        return Route.ERROR
    return Route.SOFTWARE


def classify_question(text: str) -> Route:
    """Route by fixed word lists. Anything not recognised goes to the docs (``SOFTWARE``).

    A problem report ("运行……时提示……失败") stays a problem report even when it starts with
    an action word, unless the user asks for help with "帮我" / "please".
    ``ACTION`` covers every request; when neither the word lists nor the model find a
    catalogue action, the backend answers it as :func:`_content_route` would.
    """
    squashed = _squash(text)
    if not squashed or _CHAT_RE.match(squashed):
        return Route.CHAT
    content = _content_route(text)
    polite = any(word in squashed for word in ("帮我", "帮忙", "请你", "please", "canyou", "couldyou"))
    if content == Route.ERROR and not polite:
        return Route.ERROR
    if match_action(text) is not None or looks_like_request(text):
        return Route.ACTION
    return content


# --- 2a. docs -------------------------------------------------------------------------

# Kind preferred per route (score x1.3).
_ROUTE_KINDS: dict[Route, tuple[str, ...]] = {
    Route.ERROR: ("faq",),
    Route.CONCEPT: ("eye_tracking",),
}
# Words in a chunk title that belong to the page the user is on (score x1.2).
_PAGE_TITLE_WORDS: dict[str, tuple[str, ...]] = {
    "overview": ("概览", "overview"),
    "recordings": ("录制", "recording"),
    "import": ("导入", "import", "设备", "device"),
    "events": ("事件", "event"),
    "sync": ("同步", "sync"),
    "aoi-define": ("aoi",),
    "aoi-review": ("aoi",),
    "epoch-labels": ("epoch",),
    "gps-epoch": ("gps", "epoch"),
    "epoch-review": ("epoch",),
    "run-monitor": ("运行", "run monitor"),
    "statistics": ("统计", "statistic", "results"),
    "export": ("导出", "export"),
    "settings": ("设置", "settings"),
}


def _section_key(source_id: str, title: str) -> str:
    """Same section in both languages: drop the language suffix and keep the last heading."""
    base = re.sub(r"\.zh-CN(?=\.md$)", "", source_id)
    return f"{base}#{title.split('>')[-1].strip().lower()}"


def retrieve_docs(
    knowledge: Any,
    question: str,
    route: Route,
    *,
    language: str,
    page_key: str = "",
    budget_tokens: int = 1500,
    max_sources: int = 4,
) -> tuple[list[Source], str]:
    """Passages for ``question`` within ``budget_tokens``; returns (sources, search method).

    Two searches (question language only, then any language) are merged so a question in
    one language still finds a passage that exists only in the other. A section present in
    both languages keeps only the question's language.
    """
    if knowledge is None:
        return [], ""
    try:
        same = knowledge.search_detailed(question, top_k=10, language=language)
        anyl = knowledge.search_detailed(question, top_k=10)
    except Exception as exc:  # noqa: BLE001 - the answer goes on without passages
        logger.warning("Docs search failed: %s", exc)
        return [], ""
    preferred = _ROUTE_KINDS.get(route, ())
    page_words = _PAGE_TITLE_WORDS.get(page_key, ())
    scored: dict[str, tuple[float, Any]] = {}
    for hit in [*same.hits, *anyl.hits]:
        chunk = hit.chunk
        score = float(hit.score)
        if chunk.kind in preferred:
            score *= 1.3
        if page_words and any(word in chunk.title.lower() for word in page_words):
            score *= 1.2
        if chunk.language == language:
            score *= 1.1
        best = scored.get(chunk.chunk_id)
        if best is None or score > best[0]:
            scored[chunk.chunk_id] = (score, chunk)
    ranked = sorted(scored.values(), key=lambda item: -item[0])
    chosen: list[Source] = []
    seen_sections: dict[str, int] = {}
    used = 0
    for _score, chunk in ranked:
        key = _section_key(chunk.source_id, chunk.title)
        if key in seen_sections:
            continue
        cost = estimate_tokens(chunk.text)
        if chosen and used + cost > budget_tokens:
            continue
        seen_sections[key] = len(chosen)
        chosen.append(Source(len(chosen) + 1, chunk.source_id, chunk.title, chunk.text, chunk.kind))
        used += cost
        if len(chosen) >= max_sources:
            break
    method = same.method or anyl.method
    return chosen, method


# --- 2b. project data -----------------------------------------------------------------

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_EN_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}


def _ordinal(text: str) -> Optional[int]:
    match = _ORDINAL_RE.search(text or "")
    if match:
        raw = match.group(1)
        if raw.isdigit():
            return int(raw)
        if raw == "十":
            return 10
        if raw.startswith("十"):
            return 10 + _CN_DIGITS.get(raw[1:], 0)
        if "十" in raw:
            tens, _, ones = raw.partition("十")
            return _CN_DIGITS.get(tens, 1) * 10 + _CN_DIGITS.get(ones, 0)
        return _CN_DIGITS.get(raw)
    lowered = str(text or "").lower()
    if "最后一份" in lowered:
        return -1
    for word, value in _EN_ORDINALS.items():
        if re.search(rf"\b{word}\b", lowered):
            return value
    match = re.search(r"\b(\d+)(st|nd|rd|th)\b", lowered)
    return int(match.group(1)) if match else None


def _tools_for(question: str) -> list[str]:
    squashed = _squash(question)
    tools = ["project_info"]
    if any(w in squashed for w in ("注视", "扫视", "眨眼", "事件", "fixation", "saccade", "blink", "event")):
        tools.append("events_summary")
    if any(w in squashed for w in ("录制", "被试", "recording", "participant", "几份", "多少份")):
        tools.append("recordings_list")
    if "aoi" in squashed or "兴趣区" in squashed:
        tools.append("aoi_list")
    if any(w in squashed for w in ("epoch", "因子", "水平", "条件", "factor", "condition")):
        tools.append("epochs_list")
    if any(w in squashed for w in ("统计", "数据集", "statistic", "dataset")):
        tools.append("statistics_datasets_list")
    return tools


def _pick_recording(registry: Any, ctx: Any, question: str, current: str) -> tuple[str, Optional[dict]]:
    """Recording the question means: an ordinal ("第二份"), else the current one, else the first."""
    listing = registry.call("recordings_list", {"limit": 200}, ctx)
    items = list(((listing or {}).get("result") or {}).get("items") or []) if listing.get("ok") else []
    position = _ordinal(question)
    if position is not None and items:
        index = position - 1 if position > 0 else len(items) - 1
        if 0 <= index < len(items):
            return str(items[index].get("recording_id") or ""), listing
    if current:
        return current, listing
    if items:
        return str(items[0].get("recording_id") or ""), listing
    return "", listing


def _rounded(value: Any) -> Any:
    """Floats to at most 3 decimals, so the model does not repeat 296.13323649041257."""
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, dict):
        return {key: _rounded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_rounded(item) for item in value]
    return value


_TAIL_SHARE = 0.3


def _compact(result: Any, limit_chars: int) -> str:
    """Compact JSON of a tool result, cut to ``limit_chars`` by keeping its head and tail.

    The tail often holds totals or the last rows, which a head-only cut used to drop.
    """
    text = json.dumps(_rounded(result), ensure_ascii=False, separators=(",", ":"))
    if len(text) <= limit_chars:
        return text
    limit = max(0, int(limit_chars))
    tail = int(limit * _TAIL_SHARE)
    head = limit - tail
    omitted = len(text) - head - tail
    return f"{text[:head]}…({omitted} chars omitted)…{text[len(text) - tail:] if tail else ''}"


def read_project(
    registry: Any,
    ctx: Any,
    question: str,
    *,
    recording_id: str = "",
    budget_chars: int = 3600,
) -> tuple[str, list[str]]:
    """Run the read-only tools the question needs; returns (text for the prompt, tool names)."""
    if registry is None or ctx is None:
        return "", []
    names = _tools_for(question)
    parts: list[str] = []
    used: list[str] = []
    listing: Optional[dict] = None
    if "events_summary" in names:
        recording_id, listing = _pick_recording(registry, ctx, question, recording_id)
    share = max(400, budget_chars // max(1, len(names)))
    for name in names:
        if name == "events_summary":
            if not recording_id:
                continue
            outcome = registry.call(name, {"recording_id": recording_id}, ctx)
        elif name == "recordings_list" and listing is not None:
            outcome = listing
        elif name in ("recordings_list", "aoi_list", "statistics_datasets_list"):
            outcome = registry.call(name, {"limit": 50}, ctx)
        else:
            outcome = registry.call(name, {}, ctx)
        used.append(name)
        if outcome.get("ok"):
            parts.append(f"{name}: {_compact(outcome.get('result'), share)}")
        else:
            error = outcome.get("error") or {}
            parts.append(f"{name}: not available ({error.get('code', 'error')}: {error.get('message', '')})")
    return "\n".join(parts), used


# --- 3. prompt ------------------------------------------------------------------------

SYSTEM_RULES = (
    "You are the assistant inside HMET Analyzer, a desktop program for analysing "
    "head-mounted eye-tracking recordings (import, event detection, video sync, AOI, "
    "Epoch, statistics and export).\n"
    "Rules:\n"
    "- Project numbers come only from PROJECT DATA. Never invent values, file names or settings.\n"
    "- When the material does not cover the question, say which part is missing and name "
    "the page where the user can look, instead of only saying you do not know.\n"
    "- Reply in the language of the question. Start with the answer. Add numbered steps only "
    "when the user asks how to do something. Give units with numbers."
)

# Only added when MATERIAL has passages: without them a small model still copies "[1]"
# onto project values and action replies.
CITATION_RULE = (
    "- Answer from the MATERIAL below. When a sentence uses a MATERIAL passage, end it with "
    "the passage number, for example [2]. Put no numbers in brackets anywhere else."
)
NO_CITATION_RULE = "- Do not write passage numbers such as [1]; there is no MATERIAL to cite."

_ROUTE_NOTES: dict[Route, str] = {
    Route.ERROR: "The user reports a problem. Give the likely cause and what to do next.",
    Route.CONCEPT: "The user asks about an eye-tracking concept. Explain it plainly, then how it shows in this software.",
    Route.PROJECT_DATA: (
        "The user asks about the open project. Give the values from PROJECT DATA directly, "
        "without steps; say so when PROJECT DATA lacks the value."
    ),
    Route.ACTION: (
        "The software has prepared the action under ACTION. Say in one sentence what it does, "
        "naming the page it opens or uses. No steps."
    ),
    Route.CHAT: "Reply briefly and offer help with the software.",
}


_HISTORY_TURNS = 6
_HISTORY_TURN_CHARS = 800
_FIRST_QUESTION_CHARS = 300


def _usable_turns(history: Sequence[ChatTurn]) -> list[ChatTurn]:
    return [turn for turn in history if turn.role in ("user", "assistant") and turn.text]


def _history_messages(history: Sequence[ChatTurn], budget_tokens: int) -> list[dict[str, str]]:
    """The most recent turns that fit ``budget_tokens``, oldest first.

    Roles alternate and the first kept message is a user turn: some chat templates
    (Gemma's among them) reject two user messages in a row, and an empty reply (cancelled
    or failed) would otherwise leave one.
    """
    kept: list[dict[str, str]] = []
    used = 0
    for turn in reversed(_usable_turns(history)[-_HISTORY_TURNS:]):
        if kept and kept[-1]["role"] == turn.role:
            continue  # the newer of two same-role turns is kept
        text = turn.text if len(turn.text) <= _HISTORY_TURN_CHARS else turn.text[:_HISTORY_TURN_CHARS] + "…"
        cost = estimate_tokens(text)
        if used + cost > budget_tokens:
            break
        kept.append({"role": turn.role, "content": text})
        used += cost
    kept.reverse()
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    return kept


def _first_question(history: Sequence[ChatTurn], kept: Sequence[dict[str, str]]) -> str:
    """The conversation's first question when the kept turns no longer include it.

    It usually states the task, and the short history window drops it first. It goes into
    the system message, so the user/assistant turns still alternate.
    """
    turns = _usable_turns(history)
    first = next((turn for turn in turns if turn.role == "user"), None)
    if first is None:
        return ""
    if len(turns) <= _HISTORY_TURNS and len(kept) == len(turns):
        return ""  # every turn is still in the prompt
    text = " ".join(first.text.split())
    return text if len(text) <= _FIRST_QUESTION_CHARS else text[:_FIRST_QUESTION_CHARS] + "…"


# Room left for the chat template's own tokens and the estimate's error.
_CTX_MARGIN_TOKENS = 256
CONTINUE_PROMPT = "Continue the answer exactly where it stopped. Do not repeat what you already wrote."


@dataclass(frozen=True)
class _Finish:
    """End-of-reply marker inside :meth:`AssistantChatBackend._answer`."""

    reason: str


def prompt_tokens(messages: Sequence[dict[str, str]]) -> int:
    """Rough token count of a chat prompt (text estimate plus a few per message)."""
    return sum(estimate_tokens(str(message.get("content", ""))) + 4 for message in messages)


def continuation_messages(messages: Sequence[dict[str, str]], partial: str) -> list[dict[str, str]]:
    """``messages`` plus the cut-off reply and a request to go on from there."""
    return [
        *messages,
        {"role": "assistant", "content": partial},
        {"role": "user", "content": CONTINUE_PROMPT},
    ]


_PAGE_NAMES: dict[str, str] = {
    "welcome": "Welcome", "overview": "Overview", "recordings": "Recordings", "import": "Import",
    "events": "Events", "sync": "Sync", "aoi-define": "AOI Define", "aoi-review": "AOI Review",
    "epoch-labels": "Frame Epoch", "gps-epoch": "GPS Epoch", "epoch-review": "Epoch Review",
    "run-monitor": "Run Monitor", "statistics": "Statistics", "export": "Export preview", "settings": "Settings",
}


def describe_action(action: ActionProposal) -> str:
    if action.name == "navigate_page":
        page = str(action.args.get("page") or "")
        return f"Open the {_PAGE_NAMES.get(page, page)} page. It opens at once."
    if action.name == "run_event_detection":
        which = "all recordings" if action.args.get("scope") == "all" else "the recordings ticked on the Events page"
        return (
            f"Run event detection for {which}, with the detector and thresholds shown on the Events "
            "page. It starts only after the user presses Run under this reply."
        )
    return action.name


def build_messages(
    question: str,
    route: Route,
    context: AssistantContext,
    material: Material,
    history: Sequence[ChatTurn],
    *,
    history_budget: int = 600,
) -> list[dict[str, str]]:
    # Past the history window the first question is certain to drop: keep room for it.
    reserve = 0
    if len(_usable_turns(history)) > _HISTORY_TURNS:
        reserve = estimate_tokens(_first_question(history, []))
    recent = _history_messages(history, max(0, history_budget - reserve))
    first = _first_question(history, recent)
    lines = [SYSTEM_RULES, CITATION_RULE if material.sources else NO_CITATION_RULE]
    note = _ROUTE_NOTES.get(route)
    if note:
        lines += ["", note]
    state = []
    # With an action the current page only distracts: the model named it instead of the target.
    if (context.page_label or context.page_key) and material.action is None:
        state.append(f"Page: {context.page_label or context.page_key}")
    state.append(f"Project: {context.project_name or context.project_id}" if (context.project_name or context.project_id) else "Project: none open")
    if first:
        state.append(f"First question in this conversation: {first}")
    lines += ["", "CURRENT STATE", *state]
    if material.sources:
        lines += ["", "MATERIAL"]
        for source in material.sources:
            lines += [f"[{source.number}] {source.source_id} › {source.title}", source.text, ""]
    elif route not in (Route.PROJECT_DATA, Route.ACTION, Route.CHAT):
        lines += ["", "MATERIAL", "(no matching passage in the software documents)"]
    if material.tool_text:
        lines += ["", "PROJECT DATA", material.tool_text]
    if material.action is not None:
        lines += ["", "ACTION", describe_action(material.action)]
    messages: list[dict[str, str]] = [{"role": "system", "content": "\n".join(lines).strip()}]
    messages += recent
    messages.append({"role": "user", "content": str(question).strip()})
    return messages


# --- 4. backend -----------------------------------------------------------------------


@dataclass(frozen=True)
class Budgets:
    docs_tokens: int
    history_tokens: int
    tool_chars: int
    reply_tokens: int

    @classmethod
    def for_context(cls, ctx_tokens: int) -> "Budgets":
        if ctx_tokens >= 8192:
            return cls(docs_tokens=3500, history_tokens=1500, tool_chars=9000, reply_tokens=1500)
        return cls(docs_tokens=1500, history_tokens=600, tool_chars=3600, reply_tokens=900)


class AssistantChatBackend:
    """Chat backend for the ask bubble: gathers material, then streams the model's reply.

    ``knowledge`` (KnowledgeService), ``registry`` (ToolRegistry) and
    ``tool_context_provider(project_id) -> ToolContext | None`` may each be None; the
    matching material is then skipped. While no chat model runs, the reply is the
    ``reply_template`` text (set by the view model) followed by the passages found.
    """

    # The view model passes the current page and project as a third argument.
    accepts_context = True

    def __init__(
        self,
        manager: Any,
        *,
        knowledge: Any = None,
        registry: Any = None,
        tool_context_provider: Optional[Callable[[str], Any]] = None,
        fallback: EchoChatBackend | None = None,
        temperature: float = 0.3,
    ) -> None:
        self._manager = manager
        self._knowledge = knowledge
        self._registry = registry
        self._tool_context_provider = tool_context_provider
        self._fallback = fallback if fallback is not None else EchoChatBackend()
        self._temperature = float(temperature)
        self._cancel = threading.Event()
        # Reply while no model runs and nothing was found; the view model sets a translation.
        self.no_material_text = (
            "The local model is not started and no matching passage was found. "
            "Start the model in Settings, AI assistant, to get an answer."
        )
        # Added after a reply that was cut at the length limit; the view model sets a translation.
        self.truncated_text = "(The answer reached the length limit and was cut off. Ask a narrower question for the rest.)"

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

    def _ctx_tokens(self) -> int:
        try:
            return int(getattr(self._manager, "chat_ctx_tokens", 4096) or 4096)
        except (TypeError, ValueError):
            return 4096

    def cancel(self) -> None:
        self._cancel.set()
        self._fallback.cancel()

    # -- material ------------------------------------------------------------
    def _choose_action_with_model(self, question: str) -> Optional[ActionProposal]:
        """Closed-list pick for a request the word lists could not place."""
        prompt = (
            "Pick the software action the user asks for. Actions: navigate_page (open a page: "
            "welcome, overview, recordings, import, events, sync, aoi-define, aoi-review, "
            "epoch-labels, gps-epoch, epoch-review, run-monitor, statistics, export, settings); "
            "run_event_detection (scope all or checked); none (anything else). "
            "Fill page and scope even when unused."
        )
        try:
            result = self._manager.chat(
                [{"role": "system", "content": prompt}, {"role": "user", "content": question}],
                json_schema=choice_schema(),
                max_tokens=60,
                temperature=0.0,
            )
            choice = json.loads(str((result or {}).get("content") or "{}"))
        except Exception as exc:  # noqa: BLE001 - no action is a safe answer
            logger.info("Action choice failed: %s", exc)
            return None
        return proposal_from_choice(choice) if isinstance(choice, dict) else None

    def gather(
        self, question: str, route: Route, context: AssistantContext, budgets: Budgets, *, use_model: bool
    ) -> Iterator[dict[str, Any] | Material]:
        """Yield status events, then the :class:`Material` as the last item."""
        material = Material()
        language = detect_language(question)
        if route == Route.ACTION:
            material.action = match_action(question)
            if material.action is None and use_model:
                material.action = self._choose_action_with_model(question)
            if material.action is not None:
                yield material
                return
            route = _content_route(question)  # not an action after all
        if route == Route.PROJECT_DATA:
            yield {"type": "status", "stage": "reading_project"}
            ctx = None
            if context.project_id and self._tool_context_provider is not None:
                try:
                    ctx = self._tool_context_provider(context.project_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Tool context failed: %s", exc)
            if ctx is None:
                material.tool_text = "No project is open." if not context.project_id else "Project data could not be read."
            else:
                material.tool_text, material.tools_used = read_project(
                    self._registry, ctx, question, recording_id=context.recording_id, budget_chars=budgets.tool_chars
                )
            yield material
            return
        if route == Route.CHAT:
            yield material
            return
        yield {"type": "status", "stage": "searching"}
        material.sources, material.method = retrieve_docs(
            self._knowledge,
            question,
            route,
            language=language,
            page_key=context.page_key,
            budget_tokens=budgets.docs_tokens,
        )
        yield material

    # -- reply ---------------------------------------------------------------
    def stream(
        self,
        history: Sequence[ChatTurn],
        text: str,
        context: AssistantContext | None = None,
    ) -> Iterator[str | dict[str, Any]]:
        self._cancel.clear()
        question = str(text).strip()
        context = context or AssistantContext()
        running = self.model_running()
        budgets = Budgets.for_context(self._ctx_tokens())
        route = classify_question(question)
        material = Material()
        for item in self.gather(question, route, context, budgets, use_model=running):
            if self._cancel.is_set():
                return
            if isinstance(item, Material):
                material = item
            else:
                yield item
        if material.action is not None:
            route = Route.ACTION
            yield material.action.to_event()
        elif route == Route.ACTION:
            route = _content_route(question)
        if material.sources:
            yield {
                "type": "sources",
                "method": material.method,
                "items": [source.to_item() for source in material.sources],
            }
        if material.tools_used:
            yield {"type": "tools", "names": list(material.tools_used)}
        if self._cancel.is_set():
            return
        if not running:
            if material.action is not None:
                return  # the action card says what happened
            if material.sources:
                yield from self._fallback.stream(history, question)
            else:
                yield self.no_material_text
            return
        yield {"type": "status", "stage": "answering"}
        messages = build_messages(
            question, route, context, material, history, history_budget=budgets.history_tokens
        )
        reply: list[str] = []
        finish = ""
        for piece_or_finish in self._answer(messages, budgets.reply_tokens):
            if isinstance(piece_or_finish, _Finish):
                finish = piece_or_finish.reason
                continue
            reply.append(piece_or_finish)
            yield piece_or_finish
        if self._cancel.is_set() or finish != "length":
            return
        # The reply hit max_tokens. Continue once when prompt, reply so far and a second
        # reply still fit the context; otherwise, or when it is cut again, say so.
        partial = "".join(reply)
        more = continuation_messages(messages, partial)
        if prompt_tokens(more) + budgets.reply_tokens <= self._ctx_tokens() - _CTX_MARGIN_TOKENS:
            finish = ""
            for piece_or_finish in self._answer(more, budgets.reply_tokens):
                if isinstance(piece_or_finish, _Finish):
                    finish = piece_or_finish.reason
                    continue
                yield piece_or_finish
            if self._cancel.is_set() or finish != "length":
                return
        yield {"type": "truncated"}
        yield "\n\n" + self.truncated_text

    def _answer(self, messages: list[dict[str, str]], max_tokens: int) -> Iterator["str | _Finish"]:
        """Stream one model reply; the last item is its :class:`_Finish` when the server sent one."""
        finish: list[str] = []
        stream = getattr(self._manager, "chat_stream", None)
        if stream is None:
            result = self._manager.chat(messages, max_tokens=max_tokens, temperature=self._temperature) or {}
            content = str(result.get("content", "") or "")
            if content and not self._cancel.is_set():
                yield content
            if result.get("finish_reason"):
                yield _Finish(str(result["finish_reason"]))
            return
        for piece in stream(
            messages,
            max_tokens=max_tokens,
            temperature=self._temperature,
            cancel=self._cancel.is_set,
            on_finish=finish.append,
        ):
            if self._cancel.is_set():
                return
            yield piece
        if finish:
            yield _Finish(finish[0])


__all__ = [
    "AssistantChatBackend",
    "AssistantContext",
    "Budgets",
    "Material",
    "Route",
    "Source",
    "SYSTEM_RULES",
    "build_messages",
    "classify_question",
    "describe_action",
    "detect_language",
    "read_project",
    "retrieve_docs",
]
