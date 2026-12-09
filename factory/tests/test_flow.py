"""End-to-end: spec -> plan -> approve -> build -> CI -> review -> merge, with real git repos,
a scripted harness and a fake GitHub. No LLM calls."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import commit_all, sh

from factory.api.app import create_app
from factory.db.models import Project, PullRequest, Task, TaskState
from factory.engine.context import Factory
from factory.engine.scheduler import tick
from factory.harness import FakeHarness, HarnessRequest, HarnessResult
from factory.integrations.github import FakeGitHub
from factory.workers.worker import drain


def writes(path: str, content: str, out: dict[str, Any], message: str = "feat: change"):
    async def run(req: HarnessRequest) -> HarnessResult:
        target = req.cwd / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        commit_all(req.cwd, message)
        return HarnessResult(ok=True, structured=out, cost_usd=0.5)

    return run


BUILD_OUT = {"summary": "Did it", "pr_title": "feat: thing", "criteria": []}
PLAN = {
    "summary": "two tasks",
    "tasks": [
        {
            "key": "t1",
            "title": "Write docs",
            "body": "docs",
            "acceptance": ["docs exist"],
            "risk_hint": "low",
        },
        {
            "key": "t2",
            "title": "Change app",
            "body": "code",
            "acceptance": ["prints hello"],
            "risk_hint": "low",
            "depends_on": ["t1"],
        },
    ],
}


@pytest.fixture
async def client(factory: Factory) -> httpx.AsyncClient:
    app = create_app(factory)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def get_task(f: Factory, title: str) -> Task:
    from sqlalchemy import select

    async with f.db.session() as s:
        t = await s.scalar(select(Task).where(Task.title == title))
        assert t is not None
        return t


async def get_pr(f: Factory, task_id: int) -> PullRequest:
    from sqlalchemy import select

    async with f.db.session() as s:
        pr = await s.scalar(select(PullRequest).where(PullRequest.task_id == task_id))
        assert pr is not None
        return pr


async def test_full_flow(
    factory: Factory,
    project: Project,
    fake: FakeHarness,
    gh: FakeGitHub,
    client: httpx.AsyncClient,
    repo: Path,
) -> None:
    # 1. spec -> plan
    r = await client.post(f"/projects/{project.id}/specs", json={"title": "S", "body": "Do X"})
    spec_id = r.json()["id"]
    assert (await client.post(f"/specs/{spec_id}/plan")).json()["state"] == "planning"
    fake.ok("planner", PLAN)
    await drain(factory)
    assert (await client.get(f"/specs/{spec_id}")).json()["state"] == "planned"
    planner_call = fake.calls[-1]
    assert planner_call.read_only and "<untrusted_data>" in planner_call.prompt

    # 2. human approves plan -> 2 tasks + issues
    approvals = (await client.get("/approvals")).json()
    assert [a["kind"] for a in approvals] == ["plan"]
    await client.post(f"/approvals/{approvals[0]['id']}/decide", json={"approve": True})
    t1, t2 = await get_task(factory, "Write docs"), await get_task(factory, "Change app")
    assert t1.state == t2.state == TaskState.READY
    assert gh.issues[t1.issue_number or 0]["labels"][0] == "factory:ready"

    # 3. scheduler: only t1 (t2 depends on it)
    report = await tick(factory)
    assert report.scheduled == [t1.id]

    # 4. builder commits a docs change -> PR, pushed branch
    fake.script("builder", writes("docs/x.md", "# docs\n", BUILD_OUT))
    await drain(factory)
    t1 = await get_task(factory, "Write docs")
    assert t1.state == TaskState.IN_REVIEW and t1.risk == "low"
    pr = await get_pr(factory, t1.id)
    assert pr.changed_files == ["docs/x.md"]
    assert t1.branch and sh(repo, "git", "ls-remote", "origin", t1.branch)
    assert f"Closes #{t1.issue_number}" in gh.prs[pr.number].body

    # 5. CI green -> review -> approve -> low tier auto-merge
    fake.ok("reviewer", {"verdict": "approve", "summary": "LGTM"})
    r = await client.post(
        f"/projects/{project.id}/ci", json={"sha": pr.head_sha, "state": "success"}
    )
    assert r.json()["matched"]
    await drain(factory)
    assert (await get_task(factory, "Write docs")).state == TaskState.MERGED
    assert gh.prs[pr.number].merged

    # 6. t2 now unblocked; medium-tier code change needs a human merge decision
    assert (await tick(factory)).scheduled == [t2.id]
    fake.script("builder", writes("src/app.py", "print('hello')\n", BUILD_OUT))
    await drain(factory)
    t2 = await get_task(factory, "Change app")
    assert t2.risk == "medium"
    pr2 = await get_pr(factory, t2.id)
    fake.ok("reviewer", {"verdict": "approve", "summary": "ok"})
    await client.post(f"/projects/{project.id}/ci", json={"sha": pr2.head_sha, "state": "success"})
    await drain(factory)
    assert (await get_task(factory, "Change app")).state == TaskState.NEEDS_HUMAN
    pending = (await client.get("/approvals")).json()
    assert pending[0]["kind"] == "merge"
    await client.post(f"/approvals/{pending[0]['id']}/decide", json={"approve": True})
    await drain(factory)
    assert (await get_task(factory, "Change app")).state == TaskState.MERGED

    m = (await client.get("/metrics/summary")).json()
    assert m["prs_merged"] == 2 and m["autonomous_rate"] == 1.0
    assert m["cost_total_usd"] > 0


async def _task_in_review(
    factory: Factory, project: Project, fake: FakeHarness, client: httpx.AsyncClient
) -> tuple[Task, PullRequest]:
    r = await client.post(
        f"/projects/{project.id}/tasks", json={"title": "Fix bug", "type": "bug", "priority": 1}
    )
    assert r.status_code == 201
    await tick(factory)
    fake.script("builder", writes("src/app.py", "print(1)\n", BUILD_OUT))
    await drain(factory)
    task = await get_task(factory, "Fix bug")
    return task, await get_pr(factory, task.id)


async def test_ci_failure_runs_fixer_then_review(
    factory: Factory, project: Project, fake: FakeHarness, client: httpx.AsyncClient
) -> None:
    task, pr = await _task_in_review(factory, project, fake, client)
    fake.script("fixer", writes("src/app.py", "print(2)\n", {"summary": "fixed"}, "fix: ci"))
    await client.post(f"/projects/{project.id}/ci", json={"sha": pr.head_sha, "state": "failure"})
    await drain(factory)
    task = await get_task(factory, "Fix bug")
    pr2 = await get_pr(factory, task.id)
    assert task.state == TaskState.IN_REVIEW and task.fix_attempts == 1
    assert pr2.head_sha != pr.head_sha and pr2.ci_state == "pending"
    assert "CI checks failed" in fake.calls[-1].prompt


async def test_fixer_exhaustion_escalates(
    factory: Factory, project: Project, fake: FakeHarness, client: httpx.AsyncClient
) -> None:
    factory.settings.max_fixer_attempts = 1
    task, pr = await _task_in_review(factory, project, fake, client)
    fake.ok("fixer", {"summary": "nope", "blocked": "cannot reproduce"})
    await client.post(f"/projects/{project.id}/ci", json={"sha": pr.head_sha, "state": "failure"})
    await drain(factory)
    task = await get_task(factory, "Fix bug")
    assert task.state == TaskState.NEEDS_HUMAN
    approvals = (await client.get("/approvals")).json()
    assert "cannot reproduce" in approvals[0]["reason"]
    # human resumes -> ready again
    r = await client.post(f"/tasks/{task.id}/retry")
    assert r.json()["state"] == "ready"


async def test_builder_without_commits_retries_then_escalates(
    factory: Factory, project: Project, fake: FakeHarness, client: httpx.AsyncClient
) -> None:
    await client.post(f"/projects/{project.id}/tasks", json={"title": "Noop"})
    for _ in range(2):
        fake.ok("builder", BUILD_OUT)  # returns success but commits nothing
        await tick(factory)
        await drain(factory)
    task = await get_task(factory, "Noop")
    assert task.state == TaskState.NEEDS_HUMAN and task.build_attempts == 2


async def test_kill_switch_and_budget_block_work(
    factory: Factory, project: Project, fake: FakeHarness, client: httpx.AsyncClient
) -> None:
    await client.post(f"/projects/{project.id}/tasks", json={"title": "Blocked"})
    await client.post("/control/kill-switch", json={"enabled": True})
    assert (await tick(factory)).skipped == {"*": "kill switch"}
    await client.post("/control/kill-switch", json={"enabled": False})

    factory.settings.daily_budget_usd = 0
    report = await tick(factory)
    assert report.skipped == {"demo": "budget exhausted"}
    assert fake.calls == []


async def test_urgent_bug_preempts_features(
    factory: Factory, project: Project, client: httpx.AsyncClient
) -> None:
    await client.post(f"/projects/{project.id}/tasks", json={"title": "Feature A"})
    await client.post(
        f"/projects/{project.id}/tasks", json={"title": "Bug B", "type": "bug", "priority": 2}
    )
    report = await tick(factory)
    bug = await get_task(factory, "Bug B")
    assert report.scheduled == [bug.id]


async def test_webhook_requires_signature(factory: Factory, client: httpx.AsyncClient) -> None:
    from pydantic import SecretStr

    factory.settings.github_webhook_secret = SecretStr("s")
    r = await client.post(
        "/webhooks/github",
        content=b"{}",
        headers={
            "X-GitHub-Event": "ping",
            "X-GitHub-Delivery": "1",
            "X-Hub-Signature-256": "sha256=bad",
        },
    )
    assert r.status_code == 401


async def _requeue_now(f: Factory) -> None:
    from sqlalchemy import update

    from factory.db.models import Job, JobState

    async with f.db.session() as s:
        await s.execute(
            update(Job).where(Job.state == JobState.QUEUED).values(run_after=Job.created_at)
        )


async def test_failed_push_reuses_finished_build(
    factory: Factory,
    project: Project,
    fake: FakeHarness,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The builder finished but the push failed: the retry pushes those commits, no new build."""
    from factory.integrations.git import GitError, Workspaces

    real_push = Workspaces.push
    pushes = 0

    async def flaky_push(path: Path, branch: str) -> None:
        nonlocal pushes
        pushes += 1
        if pushes == 1:
            raise GitError("git push: could not read Username for 'https://github.com'")
        await real_push(path, branch)

    monkeypatch.setattr(Workspaces, "push", staticmethod(flaky_push))
    await client.post(f"/projects/{project.id}/tasks", json={"title": "Pushy"})
    fake.script("builder", writes("pushy.txt", "x\n", BUILD_OUT))
    await tick(factory)
    await drain(factory)
    task = await get_task(factory, "Pushy")
    assert task.state == TaskState.READY  # put back for the retried job

    await _requeue_now(factory)
    await drain(factory)  # no builder script left: a second build would fail
    task = await get_task(factory, "Pushy")
    assert task.state == TaskState.IN_REVIEW
    assert [c.agent for c in fake.calls] == ["builder"]  # one paid build only
    pr = await get_pr(factory, task.id)
    assert "pushy.txt" in pr.changed_files


async def test_restarted_worker_resumes_building_task(
    factory: Factory, project: Project, fake: FakeHarness, client: httpx.AsyncClient
) -> None:
    """A worker died mid-build: its job is reclaimed and the BUILDING task is picked up again."""
    import socket

    from factory.db.models import Job, JobState
    from factory.engine import queue

    await client.post(f"/projects/{project.id}/tasks", json={"title": "Orphan"})
    await tick(factory)
    # Simulate the dead worker: lease the job and move the task to BUILDING, then "crash".
    async with factory.db.session() as s:
        job = await queue.lease(s, f"{socket.gethostname()}:999999:0", 3600, postgres=False)
        assert job is not None
        t = await s.get(Task, job.payload["task_id"])
        assert t is not None
        from factory.engine.flow import move

        t.build_attempts += 1
        t.branch = "factory/orphan"
        p = await s.get(Project, project.id)
        assert p is not None
        await move(factory, s, p, t, TaskState.BUILDING, f"build job {job.id}")

    async with factory.db.session() as s:
        assert await queue.reclaim_orphaned(s, socket.gethostname(), 1) == 1
        j = await s.get(Job, job.id)
        assert j is not None and j.state == JobState.QUEUED and j.attempts == 0

    fake.script("builder", writes("orphan.txt", "x\n", BUILD_OUT))
    await drain(factory)
    task = await get_task(factory, "Orphan")
    assert task.state == TaskState.IN_REVIEW and task.build_attempts == 1


async def test_polling_picks_up_ci_and_manual_merge(
    factory: Factory, project: Project, fake: FakeHarness, gh: FakeGitHub, client: httpx.AsyncClient
) -> None:
    """No webhooks: CI results and a merge done by hand on GitHub arrive via the tick."""
    factory.github_live_override = True
    await client.post(f"/projects/{project.id}/tasks", json={"title": "Polled"})
    fake.script("builder", writes("polled.txt", "x\n", BUILD_OUT))
    await tick(factory)
    await drain(factory)
    task = await get_task(factory, "Polled")
    pr = await get_pr(factory, task.id)
    assert task.state == TaskState.IN_REVIEW and pr.ci_state == "pending"

    fake_pr = gh.prs[pr.number]
    fake_pr.sha = pr.head_sha or ""
    fake_pr.ci = "success"
    report = await tick(factory)
    assert report.pr_sync["checked"] == 1
    assert (await get_pr(factory, task.id)).ci_state == "success"

    fake_pr.merged = True  # a human pressed "Merge" on GitHub
    await tick(factory)
    task = await get_task(factory, "Polled")
    assert task.state == TaskState.MERGED
    assert (await get_pr(factory, task.id)).merged


async def test_polling_cancels_task_when_pr_closed(
    factory: Factory, project: Project, fake: FakeHarness, gh: FakeGitHub, client: httpx.AsyncClient
) -> None:
    factory.github_live_override = True
    await client.post(f"/projects/{project.id}/tasks", json={"title": "Closed"})
    fake.script("builder", writes("closed.txt", "x\n", BUILD_OUT))
    await tick(factory)
    await drain(factory)
    task = await get_task(factory, "Closed")
    pr = await get_pr(factory, task.id)
    gh.prs[pr.number].sha = pr.head_sha or ""
    gh.prs[pr.number].closed = True
    await tick(factory)
    assert (await get_task(factory, "Closed")).state == TaskState.CANCELLED
