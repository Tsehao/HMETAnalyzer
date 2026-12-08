"""Tool specs and the registry that validates, runs and reports tool calls."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, ValidationError

from headgaze_v01 import HeadGazeError

from .context import ToolContext
from .errors import ToolError, map_core_error
from .schemas import sanitize_json

logger = logging.getLogger(__name__)

RiskLevel = Literal["read", "compute", "write", "destructive"]
RISK_LEVELS: tuple[str, ...] = ("read", "compute", "write", "destructive")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


@dataclass(frozen=True)
class ToolSpec:
    """Definition of one tool: metadata, input and output models, and the handler."""

    name: str
    description: str
    risk: RiskLevel
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[ToolContext, Any], Any]


def _failure(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _describe_validation(exc: ValidationError) -> str:
    fields: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ())) or "(root)"
        if location not in fields:
            fields.append(location)
    return "Invalid arguments for fields: " + ", ".join(fields)


def _to_result(spec: ToolSpec, output: Any) -> dict[str, Any]:
    if isinstance(output, Mapping):
        model = spec.output_model.model_validate(dict(output))
    elif isinstance(output, spec.output_model):
        model = output
    else:
        raise TypeError(f"Tool {spec.name} returned {type(output).__name__}")
    return sanitize_json(model.model_dump(mode="json"))


class ToolRegistry:
    """Holds tool specs; ``call`` never raises and always returns an ok/error dict."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    @staticmethod
    def _allowed(spec: ToolSpec, max_risk: str) -> bool:
        return max_risk in RISK_LEVELS and RISK_LEVELS.index(spec.risk) <= RISK_LEVELS.index(max_risk)

    def register(self, spec: ToolSpec) -> None:
        if not isinstance(spec.name, str) or not _NAME_RE.match(spec.name):
            raise ValueError(f"Invalid tool name: {spec.name!r}")
        if spec.risk not in RISK_LEVELS:
            raise ValueError(f"Invalid risk level for {spec.name}: {spec.risk!r}")
        if spec.name in self._specs:
            raise ValueError(f"Duplicate tool name: {spec.name}")
        self._specs[spec.name] = spec

    def names(self) -> list[str]:
        return list(self._specs)

    def describe(self, max_risk: str = "read") -> list[dict[str, Any]]:
        """List tools whose risk is at most ``max_risk``, ordered read < compute < write < destructive."""
        if max_risk not in RISK_LEVELS:
            raise ValueError(f"Invalid max_risk: {max_risk!r}")
        allowed = [spec for spec in self._specs.values() if self._allowed(spec, max_risk)]
        allowed.sort(key=lambda spec: RISK_LEVELS.index(spec.risk))
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "risk": spec.risk,
                "input_schema": spec.input_model.model_json_schema(),
                "output_schema": spec.output_model.model_json_schema(),
            }
            for spec in allowed
        ]

    def openai_tools(self, max_risk: str = "read") -> list[dict[str, Any]]:
        """The same tools as :meth:`describe`, in the OpenAI ``tools`` request format.

        llama-server accepts this list in ``/v1/chat/completions`` (its jinja chat
        templates are on by default). The output schema is left out: the request format
        has no place for it, and the model sees results as tool messages.
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["input_schema"],
                },
            }
            for item in self.describe(max_risk)
        ]

    def call(
        self,
        name: str,
        arguments: Optional[Mapping[str, Any]],
        ctx: ToolContext,
        *,
        max_risk: str = "read",
    ) -> dict[str, Any]:
        """Run one tool. Returns ``{"ok": True, "result": ...}`` or ``{"ok": False, "error": ...}``."""
        spec = self._specs.get(name) if isinstance(name, str) else None
        if spec is None or not self._allowed(spec, max_risk):
            return _failure("unknown_tool", f"Tool '{name}' is not available.")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            return _failure("invalid_argument", "Arguments must be a JSON object.")
        try:
            params = spec.input_model.model_validate(dict(arguments))
        except ValidationError as exc:
            return _failure("invalid_argument", _describe_validation(exc))
        try:
            output = spec.handler(ctx, params)
            return {"ok": True, "result": _to_result(spec, output)}
        except ToolError as exc:
            return _failure(exc.code, exc.message)
        except HeadGazeError as exc:
            mapped = map_core_error(exc)
            return _failure(mapped.code, mapped.message)
        except Exception as exc:
            logger.exception("Agent tool %s failed", spec.name)
            return _failure("internal_error", type(exc).__name__)
