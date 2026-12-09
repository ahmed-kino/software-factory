"""The Factory object: wires the DB, settings, GitHub port, harnesses and workspaces."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.agents import AGENTS, AgentSpec
from factory.config import Settings
from factory.db import Database
from factory.db.models import Control, Project, Run
from factory.harness import HarnessRegistry
from factory.integrations import gh_cli
from factory.integrations.gh_cli import LoginManager
from factory.integrations.git import Workspaces
from factory.integrations.github import FakeGitHub, GitHub, HttpGitHub

KILL_SWITCH = "kill_switch"


@dataclass
class Factory:
    settings: Settings
    db: Database
    github: GitHub
    harnesses: HarnessRegistry
    agents: dict[str, AgentSpec] = field(default_factory=lambda: dict(AGENTS))
    # agent name -> harness name override (e.g. {"reviewer": "codex"})
    agent_harness: dict[str, str] = field(default_factory=dict)
    # GitHub connection state, resolved from the `gh` CLI login by ``refresh_github``.
    github_token: str | None = None
    github_login: str | None = None
    allow_real_github: bool = True  # False = always dry-run (fake GitHub)
    gh_login: LoginManager = field(default_factory=LoginManager)

    def __post_init__(self) -> None:
        self.gh_login.on_done.append(self.refresh_github)

    github_live_override: bool | None = None  # tests: treat the fake GitHub as live

    @property
    def github_live(self) -> bool:
        if self.github_live_override is not None:
            return self.github_live_override
        return not isinstance(self.github, FakeGitHub)

    async def refresh_github(self) -> None:
        """(Re)connect to GitHub with the active `gh` account, or fall back to dry-run."""
        token = await gh_cli.token() if self.allow_real_github else None
        if token == self.github_token and (token is None) != self.github_live:
            return
        if token:
            self.github = HttpGitHub(token, self.settings.github_api_url)
            st = await gh_cli.status()
            self.github_login = st.active.login if st.active else None
        else:
            self.github = FakeGitHub()
            self.github_login = None
        self.github_token = token
        # The previous client is not closed here: a handler may still be mid-request with it.

    @property
    def workspaces(self) -> Workspaces:
        return Workspaces(self.settings.workspace_dir)

    def harness_for(self, agent: AgentSpec, project: Project | None = None) -> str:
        per_project = (project.settings.get("harness", {}) if project else {}) or {}
        return (
            per_project.get(agent.name)
            or self.agent_harness.get(agent.name)
            or agent.harness
            or per_project.get("default")
            or self.settings.default_harness
        )

    def model_for(self, agent: AgentSpec, project: Project | None = None) -> str:
        per_project = (project.settings.get("models", {}) if project else {}) or {}
        return per_project.get(agent.name) or agent.model or self.settings.default_model


async def kill_switch_on(session: AsyncSession) -> bool:
    row = await session.get(Control, KILL_SWITCH)
    return bool(row and row.value.get("enabled"))


async def set_kill_switch(session: AsyncSession, enabled: bool, by: str) -> None:
    row = await session.get(Control, KILL_SWITCH)
    value = {"enabled": enabled, "by": by, "at": datetime.now(UTC).isoformat()}
    if row:
        row.value = value
    else:
        session.add(Control(key=KILL_SWITCH, value=value))


async def spent_today(session: AsyncSession, project_id: int | None = None) -> float:
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    stmt = select(func.coalesce(func.sum(Run.cost_usd), 0.0)).where(Run.started_at >= start)
    if project_id is not None:
        stmt = stmt.where(Run.project_id == project_id)
    return float(await session.scalar(stmt) or 0.0)


async def budget_left(session: AsyncSession, settings: Settings, project: Project) -> float:
    limit = float(project.settings.get("daily_budget_usd", settings.daily_budget_usd))
    return limit - await spent_today(session, project.id)
