"""Job handlers. Each job kind maps to one function. Raising an exception = retry the job."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.agents import (
    BuildOutput,
    FixOutput,
    PlanOutput,
    ReviewOutput,
    TriageOutput,
    VerifyOutput,
    untrusted,
)
from factory.db.models import (
    Approval,
    Job,
    Project,
    PullRequest,
    RiskTier,
    Run,
    RunStatus,
    Spec,
    SpecState,
    Task,
    TaskState,
    TaskTransition,
    TaskType,
)
from factory.engine.context import Factory
from factory.engine.flow import (
    PlanError,
    check_plan,
    escalate,
    evaluate_pr,
    mirror_labels,
    move,
    task_labels,
)
from factory.engine.policy import change_tier, risk_globs
from factory.engine.runner import RunBlocked, run_agent
from factory.engine.states import OPEN_PR_STATES
from factory.integrations.git import Workspaces, branch_name, git

log = structlog.get_logger()

Handler = Callable[[Factory, Job], Awaitable[None]]
MAX_BUILD_ATTEMPTS = 2


def _clone(project: Project) -> Path:
    if not project.local_path:
        raise RuntimeError(f"project {project.name} has no local_path clone configured")
    return Path(project.local_path)


def _acceptance(task: Task) -> str:
    return "\n".join(f"- {c}" for c in task.acceptance) or "- (none given)"


async def _load(f: Factory, task_id: int) -> tuple[Task, Project]:
    async with f.db.session() as s:
        task = await s.get(Task, task_id)
        assert task is not None, f"task {task_id} missing"
        project = await s.get(Project, task.project_id)
        assert project is not None
        return task, project


async def _detached(f: Factory, project: Project, name: str) -> Path:
    clone = _clone(project)
    path = f.workspaces.path_for(project.id, name)
    await git(clone, "fetch", "origin", "--prune")
    if path.exists():
        await f.workspaces.remove(clone, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    await git(clone, "worktree", "add", "--detach", str(path), f"origin/{project.default_branch}")
    return path


# ---------- plan ----------


async def plan_spec(f: Factory, job: Job) -> None:
    async with f.db.session() as s:
        spec = await s.get(Spec, job.payload["spec_id"])
        assert spec is not None
        if spec.state != SpecState.PLANNING:
            return
        project = await s.get(Project, spec.project_id)
        assert project is not None
        title, body = spec.title, spec.body
    cwd = await _detached(f, project, f"plan-{spec.id}")
    try:
        run = await run_agent(
            f,
            "planner",
            project,
            cwd,
            job_id=job.id,
            values={"spec_title": title, "spec_body": untrusted(body)},
        )
    finally:
        await f.workspaces.remove(_clone(project), cwd)
    if not run.ok:
        raise RuntimeError(f"planner failed: {run.error}")
    plan = cast(PlanOutput, run.output)
    try:
        check_plan(plan)
    except PlanError as e:
        raise RuntimeError(f"planner produced an invalid plan: {e}") from e
    async with f.db.session() as s:
        spec = await s.get(Spec, spec.id)
        assert spec is not None
        spec.plan = plan.model_dump()
        spec.state = SpecState.PLANNED
        s.add(
            Approval(
                project_id=project.id,
                spec_id=spec.id,
                kind="plan",
                reason=f"Plan with {len(plan.tasks)} tasks: {plan.summary[:300]}",
            )
        )


# ---------- build ----------


async def build_task(f: Factory, job: Job) -> None:
    task, project = await _load(f, job.payload["task_id"])
    async with f.db.session() as s:
        t = await s.get(Task, task.id)
        assert t is not None
        # BUILDING by this same job means its worker died mid-build: pick it up again.
        resumed = t.state == TaskState.BUILDING and await _building_by(s, t.id) == job.id
        if t.state != TaskState.READY and not resumed:
            return
        if t.build_attempts >= 2 * MAX_BUILD_ATTEMPTS:
            await escalate(f, s, project, t, f"build attempted {t.build_attempts} times")
            return
        branch = t.branch or branch_name(t.id, t.title)
        t.branch = branch
        if not resumed:
            t.build_attempts += 1
            await move(f, s, project, t, TaskState.BUILDING, f"build job {job.id}")
        attempt = t.build_attempts

    try:
        await _build(f, job, task, project, branch, attempt)
    except BaseException as e:
        # Put the task back so the retried job (or the scheduler) can pick it up again.
        async with f.db.session() as s:
            t = await s.get(Task, task.id)
            assert t is not None
            if t.state == TaskState.BUILDING:
                if isinstance(e, RunBlocked):
                    t.build_attempts -= 1
                await move(f, s, project, t, TaskState.READY, f"build interrupted: {e!r}"[:500])
        raise


async def _building_by(s: AsyncSession, task_id: int) -> int | None:
    """Job id that last moved the task into BUILDING (from the audit log)."""
    reason = await s.scalar(
        select(TaskTransition.reason)
        .where(TaskTransition.task_id == task_id, TaskTransition.to_state == TaskState.BUILDING)
        .order_by(TaskTransition.id.desc())
        .limit(1)
    )
    m = re.fullmatch(r"build job (\d+)", reason or "")
    return int(m.group(1)) if m else None


async def _finished_build(f: Factory, task_id: int) -> BuildOutput | None:
    """Output of the task's latest builder run, if that run succeeded (its push may have failed)."""
    async with f.db.session() as s:
        run = await s.scalar(
            select(Run)
            .where(Run.task_id == task_id, Run.agent == "builder")
            .order_by(Run.id.desc())
            .limit(1)
        )
    if run is None or run.status != RunStatus.SUCCEEDED or not run.output:
        return None
    try:
        out = BuildOutput.model_validate(run.output)
    except ValueError:
        return None
    return None if out.blocked else out


async def _build(
    f: Factory, job: Job, task: Task, project: Project, branch: str, attempt: int
) -> None:
    clone = _clone(project)
    ws: Workspaces = f.workspaces
    base = project.default_branch
    await git(clone, "fetch", "origin", "--prune")
    # A builder that already finished but whose push / PR step failed (network, auth, worker
    # restart): reuse its commits instead of paying for the same build again.
    done = await _finished_build(f, task.id)
    if done is not None and await ws.local_branch_ahead(clone, branch, base) > 0:
        cwd = await ws.checkout(clone, project.id, branch, base, existing=False, local=True)
        log.info("build.resume", task=task.id, branch=branch)
    else:
        done = None
        cwd = await ws.checkout(clone, project.id, branch, base, existing=False)
    try:
        if done is not None:
            run = None
            out: BuildOutput | None = done
        else:
            run = await run_agent(
                f,
                "builder",
                project,
                cwd,
                task_id=task.id,
                job_id=job.id,
                values={
                    "task_id": task.id,
                    "task_title": task.title,
                    "task_body": untrusted(task.body),
                    "acceptance": untrusted(_acceptance(task)),
                    "branch": branch,
                    "base_branch": base,
                },
            )
            out = cast(BuildOutput | None, run.output)
        problem: str | None = None
        if run is not None and not run.ok:
            problem = f"builder run failed: {run.error}"
        elif out and out.blocked:
            async with f.db.session() as s:
                t = await s.get(Task, task.id)
                assert t is not None
                await escalate(f, s, project, t, f"builder blocked: {out.blocked}")
            return
        elif await ws.commits_ahead(cwd, base) == 0:
            problem = "builder made no commits"
        elif not await ws.is_clean(cwd):
            problem = "builder left uncommitted changes"
        if problem:
            await _build_failed(f, project, task.id, attempt, problem)
            return

        assert out is not None
        changed = await ws.changed_files(cwd, base)
        tier = change_tier(changed, risk_globs(project.settings), RiskTier(task.risk))
        await ws.push(cwd, branch)
        sha = await ws.head_sha(cwd)
        criteria = "\n".join(f"- **{c.criterion}**: {c.how}" for c in out.criteria)
        closes = f"\n\nCloses #{task.issue_number}" if task.issue_number else ""
        number = await f.github.open_pr(
            project.repo,
            branch,
            base,
            out.pr_title,
            f"{out.summary}\n\n### Acceptance criteria\n{criteria}\n\n"
            f"Risk tier: `{tier}` · Task {task.id}{closes}",
        )
        async with f.db.session() as s:
            t = await s.get(Task, task.id)
            assert t is not None
            t.risk = tier
            s.add(
                PullRequest(
                    project_id=project.id,
                    task_id=t.id,
                    number=number,
                    head_sha=sha,
                    changed_files=changed,
                )
            )
            await move(f, s, project, t, TaskState.IN_REVIEW, f"PR #{number} opened")
    finally:
        await ws.remove(clone, cwd)


async def _build_failed(f: Factory, project: Project, task_id: int, attempt: int, why: str) -> None:
    async with f.db.session() as s:
        t = await s.get(Task, task_id)
        assert t is not None
        if attempt >= MAX_BUILD_ATTEMPTS:
            await escalate(f, s, project, t, f"build failed {attempt}x; last: {why[:1000]}")
        else:
            await move(f, s, project, t, TaskState.READY, f"retrying build: {why[:500]}")


# ---------- review ----------


async def _pr_ctx(f: Factory, pr_id: int) -> tuple[PullRequest, Task, Project]:
    async with f.db.session() as s:
        pr = await s.get(PullRequest, pr_id)
        assert pr is not None and pr.task_id is not None
        task = await s.get(Task, pr.task_id)
        project = await s.get(Project, pr.project_id)
        assert task is not None and project is not None
        return pr, task, project


async def review_pr(f: Factory, job: Job) -> None:
    pr, task, project = await _pr_ctx(f, job.payload["pr_id"])
    if task.state != TaskState.IN_REVIEW or pr.review_verdict is not None:
        return
    assert task.branch
    clone = _clone(project)
    cwd = await f.workspaces.checkout(
        clone, project.id, task.branch, project.default_branch, existing=True
    )
    try:
        run = await run_agent(
            f,
            "reviewer",
            project,
            cwd,
            task_id=task.id,
            job_id=job.id,
            values={
                "pr_number": pr.number,
                "task_id": task.id,
                "task_title": task.title,
                "task_body": untrusted(task.body),
                "acceptance": untrusted(_acceptance(task)),
                "changed_files": "\n".join(f"- {p}" for p in pr.changed_files),
                "base_branch": f"origin/{project.default_branch}",
            },
        )
    finally:
        await f.workspaces.remove(clone, cwd)
    if not run.ok:
        raise RuntimeError(f"reviewer failed: {run.error}")
    out = cast(ReviewOutput, run.output)
    await f.github.post_review(
        project.repo,
        pr.number,
        "APPROVE" if out.verdict == "approve" else "REQUEST_CHANGES",
        out.summary,
        [c.model_dump() for c in out.comments],
    )
    async with f.db.session() as s:
        p = await s.get(PullRequest, pr.id)
        assert p is not None
        if p.head_sha != pr.head_sha:
            return  # new commits arrived during review; a new review will be scheduled
        p.review_verdict = out.verdict
        comments = "\n".join(f"- `{c.path}:{c.line or ''}` {c.body}" for c in out.comments)
        p.review_summary = f"{out.summary}\n\n{comments}".strip()
        await evaluate_pr(f, s, p)


# ---------- fix ----------


async def fix_pr(f: Factory, job: Job) -> None:
    pr, task, project = await _pr_ctx(f, job.payload["pr_id"])
    if task.state != TaskState.CHANGES_REQUESTED:
        return
    assert task.branch
    async with f.db.session() as s:
        t = await s.get(Task, task.id)
        assert t is not None
        t.fix_attempts += 1
        attempt = t.fix_attempts
    clone = _clone(project)
    ws = f.workspaces
    cwd = await ws.checkout(clone, project.id, task.branch, project.default_branch, existing=True)
    try:
        before = await ws.head_sha(cwd)
        try:
            run = await _run_fixer(f, job, project, task, pr, attempt, cwd)
        except RunBlocked:
            async with f.db.session() as s:
                t = await s.get(Task, task.id)
                assert t is not None
                t.fix_attempts -= 1
            raise
        out = cast(FixOutput | None, run.output)
        after = await ws.head_sha(cwd)
        reason = await _fix_problem(ws, run, out, before, after, cwd)
        if reason:
            async with f.db.session() as s:
                t = await s.get(Task, task.id)
                assert t is not None
                if attempt >= f.settings.max_fixer_attempts:
                    await escalate(f, s, project, t, reason[:1000])
                else:
                    await move(
                        f, s, project, t, TaskState.IN_REVIEW, f"fix attempt failed: {reason[:300]}"
                    )
                    p = await s.get(PullRequest, pr.id)
                    assert p is not None
                    await evaluate_pr(f, s, p)
            return
        changed = await ws.changed_files(cwd, project.default_branch)
        await ws.push(cwd, task.branch)
        async with f.db.session() as s:
            t = await s.get(Task, task.id)
            p = await s.get(PullRequest, pr.id)
            assert t is not None and p is not None
            p.head_sha = after
            p.ci_state = "pending"
            p.review_verdict = None
            p.review_summary = None
            p.preview_verified = None
            p.changed_files = changed
            t.risk = change_tier(changed, risk_globs(project.settings), RiskTier(t.risk))
            await move(f, s, project, t, TaskState.IN_REVIEW, f"fix attempt {attempt} pushed")
    finally:
        await ws.remove(clone, cwd)


async def _run_fixer(
    f: Factory, job: Job, project: Project, task: Task, pr: PullRequest, attempt: int, cwd: Path
):  # -> AgentRun
    return await run_agent(
        f,
        "fixer",
        project,
        cwd,
        task_id=task.id,
        job_id=job.id,
        values={
            "pr_number": pr.number,
            "branch": task.branch,
            "attempt": attempt,
            "max_attempts": f.settings.max_fixer_attempts,
            "task_title": task.title,
            "acceptance": untrusted(_acceptance(task)),
            "problem": untrusted(job.payload.get("problem", "")),
        },
    )


async def _fix_problem(
    ws: Workspaces, run: Any, out: FixOutput | None, before: str, after: str, cwd: Path
) -> str | None:
    if not run.ok:
        return f"fixer run failed: {run.error}"
    if out and out.blocked:
        return f"fixer blocked: {out.blocked}"
    if after == before:
        return "fixer made no commits"
    if not await ws.is_clean(cwd):
        return "fixer left uncommitted changes"
    return None


# ---------- merge ----------


async def merge_pr(f: Factory, job: Job) -> None:
    pr, task, project = await _pr_ctx(f, job.payload["pr_id"])
    if task.state != TaskState.MERGING:
        return
    ok = await f.github.merge_pr(project.repo, pr.number, pr.head_sha)
    async with f.db.session() as s:
        t = await s.get(Task, task.id)
        p = await s.get(PullRequest, pr.id)
        assert t is not None and p is not None
        if not ok:
            await escalate(f, s, project, t, f"merge of PR #{p.number} failed (conflict or checks)")
            return
        p.merged = True
        await move(f, s, project, t, TaskState.MERGED, f"PR #{p.number} merged")
        if project.settings.get("production_url"):
            from factory.engine import queue

            await queue.enqueue(s, "verify_task", {"task_id": t.id}, dedupe_key=f"verify:{t.id}")


# ---------- verify ----------


async def _verify(
    f: Factory, job: Job, project: Project, task: Task, url: str, cwd: Path
) -> VerifyOutput:
    run = await run_agent(
        f,
        "verifier",
        project,
        cwd,
        task_id=task.id,
        job_id=job.id,
        values={
            "task_id": task.id,
            "task_title": task.title,
            "acceptance": untrusted(_acceptance(task)),
            "url": url,
        },
    )
    if not run.ok:
        raise RuntimeError(f"verifier failed: {run.error}")
    return cast(VerifyOutput, run.output)


async def verify_preview(f: Factory, job: Job) -> None:
    pr, task, project = await _pr_ctx(f, job.payload["pr_id"])
    if task.state != TaskState.IN_REVIEW:
        return
    url = str(project.settings["preview_url"]).format(branch=task.branch, pr=pr.number)
    assert task.branch
    clone = _clone(project)
    cwd = await f.workspaces.checkout(
        clone, project.id, task.branch, project.default_branch, existing=True
    )
    try:
        out = await _verify(f, job, project, task, url, cwd)
    finally:
        await f.workspaces.remove(clone, cwd)
    async with f.db.session() as s:
        p = await s.get(PullRequest, pr.id)
        t = await s.get(Task, task.id)
        assert p is not None and t is not None
        if p.head_sha != pr.head_sha:
            return
        if out.passed:
            p.preview_verified = True
        else:
            p.review_verdict = "changes"
            p.review_summary = "Preview verification failed:\n" + "\n".join(
                f"- {x}" for x in out.findings
            )
        await evaluate_pr(f, s, p)


async def verify_task(f: Factory, job: Job) -> None:
    task, project = await _load(f, job.payload["task_id"])
    if task.state != TaskState.MERGED:
        return
    cwd = await _detached(f, project, f"verify-{task.id}")
    try:
        out = await _verify(f, job, project, task, str(project.settings["production_url"]), cwd)
    finally:
        await f.workspaces.remove(_clone(project), cwd)
    async with f.db.session() as s:
        t = await s.get(Task, task.id)
        assert t is not None
        if out.passed:
            await move(f, s, project, t, TaskState.VERIFIED, "production verification passed")
            return
        findings = "\n".join(f"- {x}" for x in out.findings)
        await move(f, s, project, t, TaskState.FAILED, "production verification failed")
        await create_task(
            f,
            s,
            project,
            title=f"Regression after task {t.id}: {t.title}"[:300],
            body=f"Production verification failed after merging task {t.id}.\n\n{findings}",
            type_=TaskType.BUG,
            priority=1,
        )


# ---------- triage ----------


async def triage(f: Factory, job: Job) -> None:
    async with f.db.session() as s:
        project = await s.get(Project, job.payload["project_id"])
        assert project is not None
        open_tasks = (
            await s.scalars(
                select(Task).where(
                    Task.project_id == project.id,
                    Task.state.notin_([TaskState.VERIFIED, TaskState.CANCELLED]),
                )
            )
        ).all()
        listing = "\n".join(f"- {t.id}: [{t.type}] {t.title}" for t in open_tasks) or "(none)"
    cwd = await _detached(f, project, f"triage-{job.id}")
    try:
        run = await run_agent(
            f,
            "triage",
            project,
            cwd,
            job_id=job.id,
            values={
                "source": job.payload.get("source", "unknown"),
                "report": untrusted(str(job.payload.get("report", ""))),
                "open_tasks": untrusted(listing),
            },
        )
    finally:
        await f.workspaces.remove(_clone(project), cwd)
    if not run.ok:
        raise RuntimeError(f"triage failed: {run.error}")
    out = cast(TriageOutput, run.output)
    if out.duplicate_of_task:
        log.info("triage.duplicate", task=out.duplicate_of_task)
        return
    async with f.db.session() as s:
        await create_task(
            f,
            s,
            project,
            title=out.title,
            body=out.body,
            type_=TaskType(out.type),
            priority=out.priority,
        )


async def create_task(
    f: Factory,
    s: Any,
    project: Project,
    *,
    title: str,
    body: str,
    type_: TaskType,
    priority: int,
    acceptance: list[str] | None = None,
) -> Task:
    task = Task(
        project_id=project.id,
        title=title,
        body=body,
        type=type_,
        priority=priority,
        acceptance=acceptance or [],
        state=TaskState.READY,
    )
    s.add(task)
    await s.flush()
    task.issue_number = await f.github.create_issue(project.repo, title, body, task_labels(task))
    return task


# ---------- dead jobs ----------


async def on_job_dead(f: Factory, job: Job) -> None:
    """A job used up its retries: hand the related task (if any) to a human."""
    async with f.db.session() as s:
        task: Task | None = None
        if "task_id" in job.payload:
            task = await s.get(Task, job.payload["task_id"])
        elif "pr_id" in job.payload:
            pr = await s.get(PullRequest, job.payload["pr_id"])
            task = await s.get(Task, pr.task_id) if pr and pr.task_id else None
        elif "spec_id" in job.payload:
            spec = await s.get(Spec, job.payload["spec_id"])
            if spec and spec.state == SpecState.PLANNING:
                spec.state = SpecState.DRAFT
            return
        if task is None:
            return
        project = await s.get(Project, task.project_id)
        assert project is not None
        if task.state in (TaskState.BUILDING, TaskState.MERGING, *OPEN_PR_STATES, TaskState.MERGED):
            await escalate(
                f, s, project, task, f"job {job.kind} failed: {job.last_error or ''}"[:1000]
            )
        else:
            await mirror_labels(f, project, task)


HANDLERS: dict[str, Handler] = {
    "plan_spec": plan_spec,
    "build_task": build_task,
    "review_pr": review_pr,
    "fix_pr": fix_pr,
    "merge_pr": merge_pr,
    "verify_preview": verify_preview,
    "verify_task": verify_task,
    "triage": triage,
}
