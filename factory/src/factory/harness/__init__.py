"""Harness adapters. Add a new harness by implementing ``Harness.run`` and registering it."""

from __future__ import annotations

from factory.config import Settings
from factory.harness.base import Harness, HarnessRequest, HarnessResult, extract_json
from factory.harness.claude_code import ClaudeCodeHarness
from factory.harness.command import CommandHarness
from factory.harness.fake import FakeHarness

# Ready-made command templates for other CLIs. Not exercised in CI: verify flags against the
# installed version before enabling.
COMMAND_TEMPLATES: dict[str, list[str]] = {
    "codex": ["codex", "exec", "--full-auto", "-C", "{cwd}", "{prompt}"],
    "gemini": ["gemini", "-p", "{prompt}", "--yolo"],
}


class HarnessRegistry:
    def __init__(self) -> None:
        self._harnesses: dict[str, Harness] = {}

    def register(self, harness: Harness) -> None:
        self._harnesses[harness.name] = harness

    def get(self, name: str) -> Harness:
        if name not in self._harnesses:
            raise KeyError(f"unknown harness {name!r}; registered: {sorted(self._harnesses)}")
        return self._harnesses[name]

    def names(self) -> list[str]:
        return sorted(self._harnesses)


def default_registry(settings: Settings) -> HarnessRegistry:
    reg = HarnessRegistry()
    reg.register(ClaudeCodeHarness(binary=settings.claude_bin))
    for name, argv in COMMAND_TEMPLATES.items():
        reg.register(CommandHarness(name, argv))
    return reg


__all__ = [
    "COMMAND_TEMPLATES",
    "ClaudeCodeHarness",
    "CommandHarness",
    "FakeHarness",
    "Harness",
    "HarnessRegistry",
    "HarnessRequest",
    "HarnessResult",
    "default_registry",
    "extract_json",
]
