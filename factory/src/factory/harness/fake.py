"""Scripted harness for tests and dry runs. No LLM calls."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from typing import Any

from factory.harness.base import EventSink, HarnessRequest, HarnessResult, _noop_sink

Script = HarnessResult | Callable[[HarnessRequest], Awaitable[HarnessResult]]


class FakeHarness:
    name = "fake"

    def __init__(self) -> None:
        self.scripts: dict[str, deque[Script]] = defaultdict(deque)
        self.calls: list[HarnessRequest] = []

    def script(self, agent: str, *results: Script) -> None:
        self.scripts[agent].extend(results)

    def ok(self, agent: str, structured: dict[str, Any], cost: float = 0.01) -> None:
        self.script(agent, HarnessResult(ok=True, structured=structured, cost_usd=cost))

    async def run(self, req: HarnessRequest, on_event: EventSink = _noop_sink) -> HarnessResult:
        self.calls.append(req)
        queue = self.scripts.get(req.agent)
        if not queue:
            return HarnessResult(ok=False, error=f"FakeHarness: no script for agent {req.agent!r}")
        item = queue.popleft()
        result = item if isinstance(item, HarnessResult) else await item(req)
        await on_event("result", {"ok": result.ok})
        return result
