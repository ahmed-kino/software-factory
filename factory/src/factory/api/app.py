"""Control-plane REST API (consumed by the Next.js UI) and webhook receivers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from factory.db.models import (
    Approval,
    ApprovalState,
    Project,
    PullRequest,
    Run,
    RunEvent,
    Spec,
    SpecState,
    Task,
    TaskState,
    TaskTransition,
    TaskType,
)
from factory.engine import queue
from factory.engine.context import Factory, kill_switch_on, set_kill_switch, spent_today
from factory.engine.events import handle_github, record_delivery, submit_report
from factory.engine.flow import PlanError, decide_approval, mirror_labels
from factory.engine.states import InvalidTransition, resolve_human, transition
from factory.integrations import gh_cli
from factory.integrations.github import verify_signature
from factory.integrations.repo import (
    CloneError,
    clone_path,
    clone_url,
    ensure_clone,
    lookup,
    parse_repo,
    read_factory_toml,
)

# ---------- schemas ----------


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1)
    repo: str = Field(description="owner/name, or any GitHub URL / SSH remote")
    default_branch: str | None = Field(default=None, description="Omit to use GitHub's default")
    local_path: str | None = None
    clone: bool = Field(default=False, description="Clone the repo if local_path is empty")
    settings: dict[str, Any] = Field(default_factory=dict)


class RepoLookupOut(BaseModel):
    repo: str
    name: str
    default_branch: str
    private: bool | None
    description: str | None
    found: bool
    suggested_local_path: str
    local_path_exists: bool


class ProjectOut(ORM):
    id: int
    name: str
    repo: str
    default_branch: str
    local_path: str | None
    settings: dict[str, Any]
    paused: bool


class SpecIn(BaseModel):
    title: str
    body: str


class SpecOut(ORM):
    id: int
    project_id: int
    title: str
    body: str
    state: SpecState
    plan: dict[str, Any] | None
    created_at: datetime


class TaskIn(BaseModel):
    title: str
    body: str = ""
    acceptance: list[str] = Field(default_factory=list)
    type: TaskType = TaskType.FEATURE
    priority: int = Field(default=2, ge=1, le=3)


class TaskOut(ORM):
    id: int
    project_id: int
    spec_id: int | None
    title: str
    body: str
    acceptance: list[Any]
    type: str
    priority: int
    risk: str
    state: str
    issue_number: int | None
    branch: str | None
    fix_attempts: int
    build_attempts: int
    created_at: datetime
    updated_at: datetime


class TransitionOut(ORM):
    from_state: str
    to_state: str
    reason: str
    actor: str
    at: datetime


class PrOut(ORM):
    id: int
    task_id: int | None
    number: int
    head_sha: str | None
    ci_state: str
    review_verdict: str | None
    preview_verified: bool | None
    merged: bool
    changed_files: list[Any]


class RunOut(ORM):
    id: int
    project_id: int
    task_id: int | None
    agent: str
    harness: str
    model: str | None
    prompt_version: str
    status: str
    error: str | None
    output: dict[str, Any] | None
    cost_usd: float
    input_tokens: int
    output_tokens: int
    started_at: datetime
    finished_at: datetime | None


class RunEventOut(ORM):
    id: int
    kind: str
    data: dict[str, Any]
    at: datetime


class ApprovalOut(ORM):
    id: int
    project_id: int
    task_id: int | None
    spec_id: int | None
    kind: str
    reason: str
    state: str
    decided_by: str | None
    created_at: datetime


class Decision(BaseModel):
    approve: bool


class KillSwitch(BaseModel):
    enabled: bool


class ReportIn(BaseModel):
    source: str = "feedback"
    report: str = Field(max_length=20000)


class GhAccountOut(BaseModel):
    login: str
    active: bool
    state: str
    scopes: list[str]
    git_protocol: str | None
    token_source: str | None


class GhLoginFlowOut(BaseModel):
    status: str
    code: str | None
    url: str | None
    error: str | None


class GitHubAuthOut(BaseModel):
    connected: bool = Field(description="True = real GitHub; False = dry-run fake")
    login: str | None
    gh_installed: bool
    accounts: list[GhAccountOut]
    error: str | None
    missing_scopes: list[str]
    login_flow: GhLoginFlowOut


class GhLoginIn(BaseModel):
    git_protocol: str = Field(default="ssh", pattern="^(ssh|https)$")


class GhUserIn(BaseModel):
    login: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9-]+$")


REQUIRED_SCOPES = ["repo"]


class CiIn(BaseModel):
    sha: str
    state: str = Field(pattern="^(success|failure|pending)$")


# ---------- auth ----------


async def auth(request: Request, authorization: Annotated[str | None, Header()] = None) -> str:
    """Bearer token check. With no ``FACTORY_API_TOKEN`` set, the API is open (local dev)."""
    token = request.app.state.factory.settings.api_token
    if token is None:
        return "local"
    if authorization != f"Bearer {token.get_secret_value()}":
        raise HTTPException(401, "invalid token")
    return "operator"


Actor = Annotated[str, Depends(auth)]


# ---------- app ----------


def create_app(f: Factory) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await f.db.create_all()
        await f.refresh_github()
        yield
        await f.gh_login.cancel()
        await f.db.dispose()

    app = FastAPI(title="Software Factory", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.factory = f

    async def get_or_404(model: Any, id_: int) -> Any:
        async with f.db.session() as s:
            obj = await s.get(model, id_)
            if obj is None:
                raise HTTPException(404, f"{model.__name__} {id_} not found")
            return obj

    @app.get("/health")
    async def health() -> dict[str, Any]:
        async with f.db.session() as s:
            ks = await kill_switch_on(s)
        return {
            "ok": True,
            "kill_switch": ks,
            "harnesses": f.harnesses.names(),
            "github": {"connected": f.github_live, "login": f.github_login},
        }

    # --- projects ---

    @app.get("/projects", response_model=list[ProjectOut])
    async def list_projects(_: Actor) -> Any:
        async with f.db.session() as s:
            return (await s.scalars(select(Project).order_by(Project.id))).all()

    @app.post("/projects", response_model=ProjectOut, status_code=201)
    async def create_project(body: ProjectIn, _: Actor) -> Any:
        repo = parse_repo(body.repo)
        if repo is None:
            raise HTTPException(422, f"not a GitHub repo: {body.repo!r}")
        local_path = (body.local_path or "").strip() or None
        settings = dict(body.settings)
        branch = (body.default_branch or "").strip() or None
        info = None
        if branch is None or (local_path is None and body.clone):
            info = await lookup(repo, f.github_token, f.settings.github_api_url)
            branch = branch or info.default_branch
        if local_path is None and body.clone:
            assert info is not None
            try:
                st = await gh_cli.status()
                proto = st.active.git_protocol if st.active else None
                url = clone_url(info.repo, proto)
                clone = await ensure_clone(url, clone_path(f.settings.repos_dir, repo))
            except CloneError as e:
                raise HTTPException(422, f"clone failed: {e}") from e
            local_path = str(clone)
        if local_path:
            # factory.toml in the repo provides defaults; explicit settings win.
            settings = {**read_factory_toml(Path(local_path)), **settings}
        async with f.db.session() as s:
            if await s.scalar(select(Project.id).where(Project.name == body.name)):
                raise HTTPException(409, f"a project named {body.name!r} already exists")
            p = Project(
                name=body.name,
                repo=repo,
                default_branch=branch or "main",
                local_path=local_path,
                settings=settings,
            )
            s.add(p)
            await s.flush()
            return p

    # --- GitHub auth via the gh CLI ---

    async def auth_state() -> GitHubAuthOut:
        st = await gh_cli.status()
        active = st.active
        missing = [s for s in REQUIRED_SCOPES if active and s not in active.scopes]
        return GitHubAuthOut(
            connected=f.github_live,
            login=f.github_login,
            gh_installed=st.installed,
            accounts=[GhAccountOut(**vars(a)) for a in st.accounts],
            error=st.error,
            missing_scopes=missing,
            login_flow=GhLoginFlowOut(**f.gh_login.flow.public()),
        )

    @app.get("/github/auth", response_model=GitHubAuthOut)
    async def github_auth(_: Actor) -> Any:
        return await auth_state()

    @app.post("/github/auth/refresh", response_model=GitHubAuthOut)
    async def github_auth_refresh(_: Actor) -> Any:
        """Reconnect with whatever account `gh` has active now (e.g. after `gh auth login`)."""
        await f.refresh_github()
        return await auth_state()

    @app.post("/github/auth/login", response_model=GitHubAuthOut)
    async def github_auth_login(body: GhLoginIn, _: Actor) -> Any:
        """Start a `gh auth login --web` device flow; the UI shows the code and link."""
        try:
            await f.gh_login.start(git_protocol=body.git_protocol)
        except gh_cli.GhError as e:
            raise HTTPException(409, str(e)) from e
        return await auth_state()

    @app.post("/github/auth/login/cancel", response_model=GitHubAuthOut)
    async def github_auth_login_cancel(_: Actor) -> Any:
        await f.gh_login.cancel()
        return await auth_state()

    @app.post("/github/auth/switch", response_model=GitHubAuthOut)
    async def github_auth_switch(body: GhUserIn, _: Actor) -> Any:
        try:
            await gh_cli.switch(body.login)
        except gh_cli.GhError as e:
            raise HTTPException(409, str(e)) from e
        await f.refresh_github()
        return await auth_state()

    @app.post("/github/auth/logout", response_model=GitHubAuthOut)
    async def github_auth_logout(body: GhUserIn, _: Actor) -> Any:
        try:
            await gh_cli.logout(body.login)
        except gh_cli.GhError as e:
            raise HTTPException(409, str(e)) from e
        await f.refresh_github()
        return await auth_state()

    @app.get("/github/lookup", response_model=RepoLookupOut)
    async def github_lookup(url: str, _: Actor) -> Any:
        """Fill the 'add project' form from a pasted GitHub link."""
        repo = parse_repo(url)
        if repo is None:
            raise HTTPException(422, "paste a GitHub URL or owner/name")
        info = await lookup(repo, f.github_token, f.settings.github_api_url)
        suggested = clone_path(f.settings.repos_dir, info.repo)
        return RepoLookupOut(
            repo=info.repo,
            name=info.name,
            default_branch=info.default_branch,
            private=info.private,
            description=info.description,
            found=info.found,
            suggested_local_path=str(suggested),
            local_path_exists=(suggested / ".git").exists(),
        )

    @app.post("/projects/{project_id}/pause", response_model=ProjectOut)
    async def pause_project(project_id: int, body: KillSwitch, _: Actor) -> Any:
        async with f.db.session() as s:
            p = await s.get(Project, project_id)
            if p is None:
                raise HTTPException(404)
            p.paused = body.enabled
            return p

    # --- specs ---

    @app.get("/projects/{project_id}/specs", response_model=list[SpecOut])
    async def list_specs(project_id: int, _: Actor) -> Any:
        async with f.db.session() as s:
            return (
                await s.scalars(
                    select(Spec).where(Spec.project_id == project_id).order_by(Spec.id.desc())
                )
            ).all()

    @app.post("/projects/{project_id}/specs", response_model=SpecOut, status_code=201)
    async def create_spec(project_id: int, body: SpecIn, _: Actor) -> Any:
        await get_or_404(Project, project_id)
        async with f.db.session() as s:
            spec = Spec(project_id=project_id, title=body.title, body=body.body)
            s.add(spec)
            await s.flush()
            return spec

    @app.get("/specs/{spec_id}", response_model=SpecOut)
    async def get_spec(spec_id: int, _: Actor) -> Any:
        return await get_or_404(Spec, spec_id)

    @app.post("/specs/{spec_id}/plan", response_model=SpecOut)
    async def plan_spec(spec_id: int, _: Actor) -> Any:
        async with f.db.session() as s:
            spec = await s.get(Spec, spec_id)
            if spec is None:
                raise HTTPException(404)
            if spec.state not in (SpecState.DRAFT, SpecState.PLANNED):
                raise HTTPException(409, f"spec is {spec.state}")
            spec.state = SpecState.PLANNING
            spec.plan = None
            await queue.enqueue(
                s, "plan_spec", {"spec_id": spec.id}, dedupe_key=f"plan:{spec.id}", priority=2
            )
            return spec

    # --- tasks ---

    @app.get("/tasks", response_model=list[TaskOut])
    async def list_tasks(
        _: Actor,
        project_id: int | None = None,
        state: Annotated[list[TaskState] | None, Query()] = None,
    ) -> Any:
        stmt = select(Task).order_by(Task.id.desc())
        if project_id is not None:
            stmt = stmt.where(Task.project_id == project_id)
        if state:
            stmt = stmt.where(Task.state.in_(state))
        async with f.db.session() as s:
            return (await s.scalars(stmt)).all()

    @app.post("/projects/{project_id}/tasks", response_model=TaskOut, status_code=201)
    async def create_task(project_id: int, body: TaskIn, actor: Actor) -> Any:
        project = await get_or_404(Project, project_id)
        async with f.db.session() as s:
            task = Task(project_id=project_id, **body.model_dump())
            s.add(task)
            await s.flush()
            await transition(s, task, TaskState.READY, "created manually", actor)
            await mirror_labels(f, project, task)
            return task

    @app.get("/tasks/{task_id}", response_model=TaskOut)
    async def get_task(task_id: int, _: Actor) -> Any:
        return await get_or_404(Task, task_id)

    @app.get("/tasks/{task_id}/history", response_model=list[TransitionOut])
    async def task_history(task_id: int, _: Actor) -> Any:
        async with f.db.session() as s:
            return (
                await s.scalars(
                    select(TaskTransition)
                    .where(TaskTransition.task_id == task_id)
                    .order_by(TaskTransition.id)
                )
            ).all()

    @app.get("/tasks/{task_id}/prs", response_model=list[PrOut])
    async def task_prs(task_id: int, _: Actor) -> Any:
        async with f.db.session() as s:
            return (
                await s.scalars(select(PullRequest).where(PullRequest.task_id == task_id))
            ).all()

    @app.post("/tasks/{task_id}/retry", response_model=TaskOut)
    async def retry_task(task_id: int, actor: Actor) -> Any:
        async with f.db.session() as s:
            task = await s.get(Task, task_id)
            if task is None:
                raise HTTPException(404)
            project = await s.get(Project, task.project_id)
            assert project is not None
            try:
                if task.state == TaskState.NEEDS_HUMAN:
                    await resolve_human(s, task, resume=True, actor=actor)
                else:
                    await transition(s, task, TaskState.READY, "retry requested", actor)
                task.build_attempts = 0
            except InvalidTransition as e:
                raise HTTPException(409, str(e)) from e
            await mirror_labels(f, project, task)
            return task

    @app.post("/tasks/{task_id}/cancel", response_model=TaskOut)
    async def cancel_task(task_id: int, actor: Actor) -> Any:
        async with f.db.session() as s:
            task = await s.get(Task, task_id)
            if task is None:
                raise HTTPException(404)
            try:
                if task.state == TaskState.NEEDS_HUMAN:
                    await resolve_human(s, task, resume=False, actor=actor)
                else:
                    await transition(s, task, TaskState.CANCELLED, "cancelled", actor)
            except InvalidTransition as e:
                raise HTTPException(409, str(e)) from e
            return task

    # --- runs ---

    @app.get("/runs", response_model=list[RunOut])
    async def list_runs(
        _: Actor, task_id: int | None = None, limit: int = Query(50, le=500)
    ) -> Any:
        stmt = select(Run).order_by(Run.id.desc()).limit(limit)
        if task_id is not None:
            stmt = stmt.where(Run.task_id == task_id)
        async with f.db.session() as s:
            return (await s.scalars(stmt)).all()

    @app.get("/runs/{run_id}", response_model=RunOut)
    async def get_run(run_id: int, _: Actor) -> Any:
        return await get_or_404(Run, run_id)

    @app.get("/runs/{run_id}/events")
    async def run_events(run_id: int, _: Actor, follow: bool = False) -> Any:
        async def load(after: int) -> list[RunEvent]:
            async with f.db.session() as s:
                return list(
                    (
                        await s.scalars(
                            select(RunEvent)
                            .where(RunEvent.run_id == run_id, RunEvent.id > after)
                            .order_by(RunEvent.id)
                        )
                    ).all()
                )

        if not follow:
            return [RunEventOut.model_validate(e) for e in await load(0)]

        async def stream() -> AsyncIterator[str]:
            last = 0
            while True:
                for e in await load(last):
                    last = e.id
                    yield f"data: {RunEventOut.model_validate(e).model_dump_json()}\n\n"
                async with f.db.session() as s:
                    run = await s.get(Run, run_id)
                    done = run is None or run.finished_at is not None
                if done:
                    for e in await load(last):
                        yield f"data: {RunEventOut.model_validate(e).model_dump_json()}\n\n"
                    yield "event: end\ndata: {}\n\n"
                    return
                await asyncio.sleep(0.5)

        return StreamingResponse(stream(), media_type="text/event-stream")

    # --- approvals ---

    @app.get("/approvals", response_model=list[ApprovalOut])
    async def list_approvals(_: Actor, pending_only: bool = True) -> Any:
        stmt = select(Approval).order_by(Approval.id.desc())
        if pending_only:
            stmt = stmt.where(Approval.state == ApprovalState.PENDING)
        async with f.db.session() as s:
            return (await s.scalars(stmt)).all()

    @app.post("/approvals/{approval_id}/decide")
    async def decide(approval_id: int, body: Decision, actor: Actor) -> dict[str, str]:
        try:
            await decide_approval(f, approval_id, body.approve, actor)
        except (InvalidTransition, PlanError) as e:
            raise HTTPException(409, str(e)) from e
        return {"status": "ok"}

    # --- control + metrics ---

    @app.post("/control/kill-switch")
    async def kill_switch(body: KillSwitch, actor: Actor) -> dict[str, bool]:
        async with f.db.session() as s:
            await set_kill_switch(s, body.enabled, actor)
        return {"enabled": body.enabled}

    @app.get("/metrics/summary")
    async def metrics(_: Actor, project_id: int | None = None) -> dict[str, Any]:
        async with f.db.session() as s:

            def scoped(stmt: Any, model: Any) -> Any:
                return stmt.where(model.project_id == project_id) if project_id else stmt

            state_rows = await s.execute(
                scoped(select(Task.state, func.count()).group_by(Task.state), Task)
            )
            by_state = {str(k): int(v) for k, v in map(tuple, state_rows.all())}
            merged = (
                await s.scalars(scoped(select(PullRequest).where(PullRequest.merged), PullRequest))
            ).all()
            autonomous = sum(1 for p in merged if not p.human_commits)
            run_rows = await s.execute(
                scoped(select(Run.status, func.count()).group_by(Run.status), Run)
            )
            runs = {str(k): int(v) for k, v in map(tuple, run_rows.all())}
            cost = await s.scalar(scoped(select(func.coalesce(func.sum(Run.cost_usd), 0.0)), Run))
            return {
                "tasks_by_state": by_state,
                "prs_merged": len(merged),
                "autonomous_rate": (autonomous / len(merged)) if merged else None,
                "runs_by_status": runs,
                "cost_total_usd": float(cost or 0),
                "cost_today_usd": await spent_today(s, project_id),
                "kill_switch": await kill_switch_on(s),
            }

    # --- inbound ---

    @app.post("/projects/{project_id}/reports", status_code=202)
    async def report(project_id: int, body: ReportIn, _: Actor) -> dict[str, str]:
        await get_or_404(Project, project_id)
        await submit_report(f, project_id, body.source, body.report)
        return {"status": "queued"}

    @app.post("/projects/{project_id}/ci")
    async def ci(project_id: int, body: CiIn, _: Actor) -> dict[str, bool]:
        """Manual CI result (for repos without a webhook, and for local testing)."""
        from factory.engine.events import ci_result

        project = await get_or_404(Project, project_id)
        return {"matched": await ci_result(f, project.repo, body.sha, body.state)}

    @app.post("/webhooks/github", status_code=202)
    async def github_webhook(
        request: Request,
        x_github_event: Annotated[str, Header()],
        x_github_delivery: Annotated[str, Header()],
        x_hub_signature_256: Annotated[str | None, Header()] = None,
    ) -> dict[str, str]:
        body = await request.body()
        secret = f.settings.github_webhook_secret
        if secret is None:
            raise HTTPException(503, "webhook secret not configured")
        if not verify_signature(secret.get_secret_value(), body, x_hub_signature_256):
            raise HTTPException(401, "bad signature")
        payload = json.loads(body)
        if not await record_delivery(f, "github", x_github_delivery, x_github_event, payload):
            return {"status": "duplicate"}
        return {"status": await handle_github(f, x_github_event, payload)}

    return app
