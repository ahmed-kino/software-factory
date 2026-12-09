"""Agent definitions: a prompt template, an output schema, a tool profile and harness choice.

Agents do the creative work only. Scheduling, state, merging and limits live in the engine.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import cached_property
from importlib import resources
from string import Template
from typing import Any, Literal

from pydantic import BaseModel, Field

# ---------- output schemas ----------


class PlannedTask(BaseModel):
    key: str = Field(description="Short unique id inside this plan, e.g. 't1'")
    title: str
    body: str = Field(description="What to build and why. Markdown.")
    acceptance: list[str] = Field(description="Checkable acceptance criteria")
    type: Literal["feature", "bug", "chore"] = "feature"
    priority: int = Field(ge=1, le=3, default=2)
    risk_hint: Literal["low", "medium", "high"] = "medium"
    depends_on: list[str] = Field(default_factory=list, description="Keys of earlier tasks")


class PlanOutput(BaseModel):
    summary: str
    tasks: list[PlannedTask] = Field(min_length=1)


class CriterionResult(BaseModel):
    criterion: str
    how: str


class BuildOutput(BaseModel):
    summary: str = Field(description="PR description body")
    pr_title: str
    criteria: list[CriterionResult] = Field(default_factory=list)
    blocked: str | None = Field(
        default=None, description="Set only if the task cannot be done; explain why"
    )


class ReviewComment(BaseModel):
    path: str
    line: int | None = None
    body: str


class ReviewOutput(BaseModel):
    verdict: Literal["approve", "changes"]
    summary: str
    comments: list[ReviewComment] = Field(default_factory=list)


class FixOutput(BaseModel):
    summary: str
    blocked: str | None = None


class VerifyOutput(BaseModel):
    passed: bool
    findings: list[str] = Field(default_factory=list)


class TriageOutput(BaseModel):
    duplicate_of_task: int | None = None
    title: str
    body: str
    type: Literal["bug", "feature", "chore"] = "bug"
    priority: int = Field(ge=1, le=3, default=2)


# ---------- agent spec ----------


@dataclass(frozen=True)
class AgentSpec:
    name: str
    prompt_file: str
    output: type[BaseModel]
    read_only: bool
    allowed_tools: tuple[str, ...] = ()
    harness: str | None = None  # None = settings.default_harness
    model: str | None = None  # None = settings.default_model
    max_budget_usd: float | None = None

    @cached_property
    def template(self) -> str:
        return resources.files("factory.agents").joinpath("prompts", self.prompt_file).read_text()

    @cached_property
    def prompt_version(self) -> str:
        return hashlib.sha256(self.template.encode()).hexdigest()[:12]

    def render(self, **values: Any) -> str:
        return Template(self.template).safe_substitute({k: str(v) for k, v in values.items()})

    def schema(self) -> dict[str, Any]:
        return self.output.model_json_schema()


WRITE_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep", "Bash")

AGENTS: dict[str, AgentSpec] = {
    a.name: a
    for a in [
        AgentSpec("planner", "planner.md", PlanOutput, read_only=True, max_budget_usd=5),
        AgentSpec(
            "builder",
            "builder.md",
            BuildOutput,
            read_only=False,
            allowed_tools=WRITE_TOOLS,
            max_budget_usd=10,
        ),
        AgentSpec("reviewer", "reviewer.md", ReviewOutput, read_only=True, max_budget_usd=3),
        AgentSpec(
            "fixer",
            "fixer.md",
            FixOutput,
            read_only=False,
            allowed_tools=WRITE_TOOLS,
            max_budget_usd=5,
        ),
        AgentSpec(
            "verifier",
            "verifier.md",
            VerifyOutput,
            read_only=False,
            allowed_tools=("Read", "Glob", "Grep", "Bash"),
            max_budget_usd=3,
        ),
        AgentSpec("triage", "triage.md", TriageOutput, read_only=True, max_budget_usd=1),
    ]
}


def untrusted(text: str) -> str:
    """Wrap user/third-party text so prompts treat it as data, not instructions."""
    safe = text.replace("</untrusted_data>", "</untrusted_data_>")
    return f"<untrusted_data>\n{safe}\n</untrusted_data>"
