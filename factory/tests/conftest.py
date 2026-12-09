from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from factory.config import Settings
from factory.db import Database
from factory.db.models import Project
from factory.engine.context import Factory
from factory.harness import FakeHarness, HarnessRegistry
from factory.integrations.github import FakeGitHub


def sh(cwd: Path, *args: str) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


GIT_ENV = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]


def commit_all(cwd: Path, message: str) -> None:
    sh(cwd, "git", "add", "-A")
    sh(cwd, "git", *GIT_ENV, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A bare 'origin' with one commit on main, and a local clone. Returns the clone path."""
    origin = tmp_path / "origin.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    sh(tmp_path, "git", "clone", "-q", str(origin), str(seed))
    (seed / "AGENTS.md").write_text("# Agents\nRun `true` to test.\n")
    (seed / "src").mkdir()
    (seed / "src" / "app.py").write_text("print('hi')\n")
    commit_all(seed, "init")
    sh(seed, "git", "push", "-q", "origin", "HEAD:main")
    clone = tmp_path / "clone"
    sh(tmp_path, "git", "clone", "-q", str(origin), str(clone))
    return clone


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'factory.db'}",
        workspace_dir=tmp_path / "ws",
        default_harness="fake",
        daily_budget_usd=100,
        _env_file=None,  # type: ignore[call-arg]
    )


@pytest.fixture
async def factory(settings: Settings) -> AsyncIterator[Factory]:
    reg = HarnessRegistry()
    reg.register(FakeHarness())
    f = Factory(
        settings=settings, db=Database(settings.database_url), github=FakeGitHub(), harnesses=reg
    )
    await f.db.create_all()
    yield f
    await f.db.dispose()


@pytest.fixture
def fake(factory: Factory) -> FakeHarness:
    h = factory.harnesses.get("fake")
    assert isinstance(h, FakeHarness)
    return h


@pytest.fixture
def gh(factory: Factory) -> FakeGitHub:
    assert isinstance(factory.github, FakeGitHub)
    return factory.github


@pytest.fixture
async def project(factory: Factory, repo: Path) -> Project:
    async with factory.db.session() as s:
        p = Project(name="demo", repo="acme/demo", local_path=str(repo), settings={})
        s.add(p)
        await s.flush()
        return p
