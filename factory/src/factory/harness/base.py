"""Harness interface. A harness is an existing coding agent (Claude Code, Codex, ...) that we
drive non-interactively. The factory never implements its own agent loop."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

EventSink = Callable[[str, dict[str, Any]], Awaitable[None]]


async def _noop_sink(kind: str, data: dict[str, Any]) -> None:
    return None


@dataclass
class HarnessRequest:
    agent: str
    prompt: str
    cwd: Path
    system_prompt: str = ""
    model: str | None = None
    read_only: bool = False
    allowed_tools: list[str] = field(default_factory=list)
    output_schema: dict[str, Any] | None = None
    timeout_s: int = 3600
    max_budget_usd: float | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class HarnessResult:
    ok: bool
    text: str = ""
    structured: dict[str, Any] | None = None
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class Harness(Protocol):
    name: str

    async def run(self, req: HarnessRequest, on_event: EventSink = _noop_sink) -> HarnessResult: ...


_JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)


def extract_json(text: str) -> dict[str, Any] | None:
    """Last fenced ```json block in ``text``, or the whole text if it is a JSON object."""
    blocks = _JSON_BLOCK.findall(text or "")
    candidates = [*reversed(blocks), (text or "").strip()]
    for c in candidates:
        try:
            value = json.loads(c)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(value, dict):
            return value
    return None


def output_instructions(schema: dict[str, Any] | None) -> str:
    """Prompt suffix for harnesses without native structured output."""
    if not schema:
        return ""
    return (
        "\n\n## Final answer format\n"
        "When you are done, end your reply with one fenced ```json block that matches this "
        f"JSON Schema exactly:\n```\n{json.dumps(schema, indent=2)}\n```\n"
    )
