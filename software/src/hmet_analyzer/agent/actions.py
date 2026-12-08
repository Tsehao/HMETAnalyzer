"""Actions the in-app assistant may propose inside the software.

The assistant never runs an action itself. It produces an :class:`ActionProposal`; the
app shows it and runs it through its own controls. ``navigate`` actions only change the
visible page and run at once; ``compute`` actions start work and wait for the user to
press Run in the reply. Delete-type actions are not offered at all.

This module has no Qt and no Core imports, so the MCP process and tests can read it.
Matching here is by fixed word lists; :mod:`hmet_analyzer.agent.assistant` asks the model
only when these lists find nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

ActionRisk = Literal["navigate", "compute"]

# Sidebar keys the assistant may open (``ShellController.activate``), in sidebar order.
PAGE_KEYS: tuple[str, ...] = (
    "welcome",
    "overview",
    "recordings",
    "import",
    "events",
    "sync",
    "aoi-define",
    "aoi-review",
    "epoch-labels",
    "gps-epoch",
    "epoch-review",
    "run-monitor",
    "statistics",
    "export",
    "settings",
)

# Words that name a page, most specific first. Lower-case; matched as substrings of the
# lower-cased question with spaces removed.
_PAGE_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("aoi-review", ("aoi审核", "审核aoi", "aoireview", "reviewaoi")),
    ("aoi-define", ("aoi定义", "定义aoi", "aoidefine", "defineaoi")),
    ("epoch-review", ("epoch审核", "审核epoch", "epochreview", "reviewepoch")),
    ("gps-epoch", ("gpsepoch", "gps")),
    ("epoch-labels", ("帧epoch", "frameepoch", "epoch标注", "epoch")),
    ("run-monitor", ("运行监视", "运行监控", "任务监视", "runmonitor")),
    ("statistics", ("统计", "statistics", "stats")),
    ("export", ("导出", "export")),
    ("import", ("导入", "import")),
    ("recordings", ("录制列表", "recordings", "recordinglist")),
    ("overview", ("概览", "数据管理", "overview")),
    ("events", ("事件检测", "事件", "eventdetection", "events", "event")),
    ("sync", ("视频同步", "同步", "sync")),
    ("settings", ("设置", "settings", "preferences")),
    ("welcome", ("欢迎页", "首页", "welcome", "home")),
    ("aoi-define", ("aoi",)),
)

_OPEN_WORDS = ("打开", "跳转", "跳到", "切换到", "切到", "进入", "转到", "去到", "open", "goto", "switchto", "show")
_RUN_WORDS = ("运行", "执行", "开始", "跑一下", "跑", "run", "start", "detect")
_EVENT_WORDS = ("事件检测", "检测事件", "事件", "eventdetection", "detectevents", "events")
_ALL_WORDS = ("所有", "全部", "每一份", "每份", "all", "every")
_HOW_WORDS = ("怎么", "如何", "怎样", "为什么", "什么", "能不能", "可以吗", "吗", "how", "what", "why", "cani", "should")


@dataclass(frozen=True)
class ActionSpec:
    name: str
    risk: ActionRisk
    description: str
    params: dict[str, Any] = field(default_factory=dict)


ACTIONS: tuple[ActionSpec, ...] = (
    ActionSpec(
        "navigate_page",
        "navigate",
        "Open one page of the software.",
        {"page": {"type": "string", "enum": list(PAGE_KEYS)}},
    ),
    ActionSpec(
        "run_event_detection",
        "compute",
        "Run event detection with the settings shown on the Events page.",
        {"scope": {"type": "string", "enum": ["all", "checked"]}},
    ),
)
ACTION_NAMES: tuple[str, ...] = tuple(spec.name for spec in ACTIONS)


@dataclass(frozen=True)
class ActionProposal:
    """One action for the app to show; ``args`` follows the spec's ``params``."""

    name: str
    risk: ActionRisk
    args: dict[str, Any]

    def to_event(self) -> dict[str, Any]:
        return {"type": "action", "name": self.name, "risk": self.risk, "args": dict(self.args)}


def spec_for(name: str) -> Optional[ActionSpec]:
    return next((spec for spec in ACTIONS if spec.name == name), None)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def match_page(text: str) -> Optional[str]:
    """Page key named in ``text``, or None."""
    squashed = _squash(text)
    for key, words in _PAGE_WORDS:
        if any(word in squashed for word in words):
            return key
    return None


def looks_like_request(text: str) -> bool:
    """True for "open X" / "run Y" wording that is not a how-to question.

    "帮我" or "please" makes it a request even with a question word.
    """
    squashed = _squash(text)
    polite = any(word in squashed for word in ("帮我", "帮忙", "请你", "please", "canyou", "couldyou"))
    asks_how = any(word.lower() in squashed for word in _HOW_WORDS)
    if asks_how and not polite:
        return False
    starts = any(squashed.startswith(word) for word in (*_OPEN_WORDS, *_RUN_WORDS))
    return polite or starts


def match_action(text: str) -> Optional[ActionProposal]:
    """Action named by fixed words, or None when the words do not settle it."""
    if not looks_like_request(text):
        return None
    squashed = _squash(text)
    if any(word in squashed for word in _RUN_WORDS) and any(word in squashed for word in _EVENT_WORDS):
        scope = "all" if any(word in squashed for word in _ALL_WORDS) else "checked"
        return ActionProposal("run_event_detection", "compute", {"scope": scope})
    if any(word in squashed for word in _OPEN_WORDS):
        page = match_page(text)
        if page is not None:
            return ActionProposal("navigate_page", "navigate", {"page": page})
    return None


def proposal_from_choice(choice: dict[str, Any]) -> Optional[ActionProposal]:
    """Check a model's ``{"action": ..., "page": ..., "scope": ...}`` answer against the catalogue."""
    name = str(choice.get("action") or "")
    if name == "navigate_page":
        page = str(choice.get("page") or "")
        if page in PAGE_KEYS:
            return ActionProposal(name, "navigate", {"page": page})
        return None
    if name == "run_event_detection":
        scope = str(choice.get("scope") or "checked")
        return ActionProposal(name, "compute", {"scope": scope if scope in ("all", "checked") else "checked"})
    return None


def choice_schema() -> dict[str, Any]:
    """JSON Schema for the model's action choice; ``none`` means no catalogue action fits."""
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": [*ACTION_NAMES, "none"]},
            "page": {"type": "string", "enum": list(PAGE_KEYS)},
            "scope": {"type": "string", "enum": ["all", "checked"]},
        },
        "required": ["action", "page", "scope"],
        "additionalProperties": False,
    }


__all__ = [
    "ACTIONS",
    "ACTION_NAMES",
    "PAGE_KEYS",
    "ActionProposal",
    "ActionSpec",
    "choice_schema",
    "looks_like_request",
    "match_action",
    "match_page",
    "proposal_from_choice",
    "spec_for",
]
