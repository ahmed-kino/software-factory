"""``factory`` command line."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Annotated

import typer

from factory.config import get_settings
from factory.db import Database
from factory.db.models import Project
from factory.engine.context import Factory, set_kill_switch
from factory.harness import default_registry
from factory.integrations import gh_cli
from factory.integrations.github import FakeGitHub

app = typer.Typer(
    help="Software factory: orchestrate coding-agent harnesses.", no_args_is_help=True
)


def build_factory(*, dry_github: bool = False) -> Factory:
    """GitHub starts as a dry-run fake; ``Factory.refresh_github`` connects the `gh` login."""
    settings = get_settings()
    return Factory(
        settings=settings,
        db=Database(settings.database_url),
        github=FakeGitHub(),
        harnesses=default_registry(settings),
        allow_real_github=not dry_github,
    )


@app.command("db-init")
def db_init() -> None:
    """Create database tables (dev). Use migrations in production."""
    f = build_factory()
    asyncio.run(f.db.create_all())
    typer.echo(f"tables created in {f.settings.database_url}")


@app.command()
def doctor() -> None:
    """Check config, tools and connectivity."""
    s = get_settings()
    checks: list[tuple[str, bool, str]] = []
    for tool in ("git", s.claude_bin, "gh", "docker"):
        path = shutil.which(tool)
        checks.append((f"binary {tool}", path is not None, path or "not found"))
    st = asyncio.run(gh_cli.status())
    active = st.active
    checks.append(
        (
            "GitHub (gh)",
            active is not None,
            f"{active.login} · scopes: {', '.join(active.scopes)}"
            if active
            else (
                st.error or "not logged in: run `gh auth login` or use the UI (dry-run until then)"
            ),
        )
    )
    checks.append(
        ("webhook secret", s.github_webhook_secret is not None, "FACTORY_GITHUB_WEBHOOK_SECRET")
    )

    async def db_ok() -> str:
        f = build_factory(dry_github=True)
        await f.db.create_all()
        await f.db.dispose()
        return s.database_url.split("@")[-1]

    try:
        checks.append(("database", True, asyncio.run(db_ok())))
    except Exception as e:
        checks.append(("database", False, str(e)[:200]))
    if shutil.which(s.claude_bin):
        out = subprocess.run([s.claude_bin, "--version"], capture_output=True, text=True)
        checks.append(("claude version", out.returncode == 0, out.stdout.strip()))
    for name, ok, detail in checks:
        typer.echo(f"{'ok  ' if ok else 'FAIL'} {name:<16} {detail}")
    required = {"binary git", "database"}
    if not all(ok for name, ok, _ in checks if name in required):
        raise typer.Exit(1)


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    worker: Annotated[bool, typer.Option(help="Also run the worker in this process")] = False,
) -> None:
    """Run the control-plane API (and optionally the worker)."""
    import uvicorn

    from factory.api.app import create_app
    from factory.workers.worker import serve as worker_serve

    f = build_factory()
    api = create_app(f)

    async def main() -> None:
        server = uvicorn.Server(uvicorn.Config(api, host=host, port=port, log_level="info"))
        tasks = [server.serve()]
        if worker:
            tasks.append(worker_serve(f))
        await asyncio.gather(*tasks)

    asyncio.run(main())


@app.command()
def worker(
    concurrency: int = 1,
    tick: Annotated[float, typer.Option(help="Seconds between scheduler ticks")] = 30,
    once: Annotated[bool, typer.Option(help="One tick, drain the queue, exit")] = False,
) -> None:
    """Run the scheduler and job workers."""
    from factory.engine.scheduler import tick as do_tick
    from factory.workers.worker import drain, serve

    f = build_factory()

    async def main() -> None:
        await f.db.create_all()
        await f.refresh_github()
        if once:
            report = await do_tick(f)
            n = await drain(f)
            typer.echo(f"scheduled={report.scheduled} ran={n}")
        else:
            await serve(f, concurrency=concurrency, tick_s=tick)

    asyncio.run(main())


@app.command("add-project")
def add_project(
    name: str,
    repo: Annotated[str, typer.Argument(help="owner/name")],
    clone: Annotated[Path, typer.Option(help="Local clone used for worktrees")],
    branch: str = "main",
) -> None:
    """Register a target repo. Reads ``factory.toml`` from the clone if present."""
    settings: dict[str, object] = {}
    toml_path = clone / "factory.toml"
    if toml_path.exists():
        settings = tomllib.loads(toml_path.read_text())
    f = build_factory()

    async def main() -> int:
        await f.db.create_all()
        async with f.db.session() as s:
            p = Project(
                name=name,
                repo=repo,
                default_branch=branch,
                local_path=str(clone.resolve()),
                settings=settings,
            )
            s.add(p)
            await s.flush()
            return p.id

    typer.echo(f"project id {asyncio.run(main())}")


@app.command("kill-switch")
def kill_switch(enabled: Annotated[bool, typer.Argument()]) -> None:
    """Stop (true) or resume (false) all agent work."""
    f = build_factory()

    async def main() -> None:
        await f.db.create_all()
        async with f.db.session() as s:
            await set_kill_switch(s, enabled, "cli")

    asyncio.run(main())
    typer.echo(f"kill switch {'ON' if enabled else 'off'}")


@app.command("show-agents")
def show_agents() -> None:
    """List agents with their harness, model and prompt version."""
    f = build_factory(dry_github=True)
    rows = [
        {
            "agent": a.name,
            "harness": f.harness_for(a),
            "model": f.model_for(a),
            "read_only": a.read_only,
            "prompt_version": a.prompt_version,
        }
        for a in f.agents.values()
    ]
    typer.echo(json.dumps(rows, indent=2))
