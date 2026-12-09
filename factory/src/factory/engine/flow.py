"""Engine flow: spec approval, the PR merge decision, and escalation. Deterministic code only."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.agents import PlanOutput
from factory.db.models import (
    Approval,
    ApprovalState,
    Project,
    PullRequest,
    RiskTier,
    Spec,
    SpecState,
    Task,
    TaskDep,
    TaskState,
    TaskType,
)
from factory.engine import queue
from factory.engine.context import Factory
from factory.engine.policy import Decision, PrFacts, auto_merge_settings, decide
from factory.engine.states import InvalidTransition, resolve_human, transition


class PlanError(ValueError):
    pass


def check_plan(plan: PlanOutput) -> None:
    keys = [t.key for t in plan.tasks]
    if len(set(keys)) != len(keys):
        raise PlanError("duplicate task keys in plan")
    seen: set[str] = set()
    for t in plan.tasks:
        for dep in t.depends_on:
            if dep not in seen:
                raise PlanError(f"task {t.key} depends on {dep}, which is not an earlier task")
        seen.add(t.key)


def task_labels(task: Task) -> list[str]:
    return [f"factory:{TaskState(task.state).value}", str(task.type), f"priority:{task.priority}"]


async def mirror_labels(f: Factory, project: Project, task: Task) -> None:
    if task.issue_number:
        await f.github.set_labels(project.repo, task.issue_number, task_labels(task))


async def move(
    f: Factory,
    s: AsyncSession,
    project: Project,
    task: Task,
    dst: TaskState,
    reason: str = "",
    actor: str = "engine",
) -> None:
    await transition(s, task, dst, reason, actor)
    await mirror_labels(f, project, task)


async def escalate(
    f: Factory,
    s: AsyncSession,
    project: Project,
    task: Task,
    reason: str,
    kind: str = "escalation",
) -> None:
    """Hand a task to a human. Idempotent."""
    if task.state == TaskState.NEEDS_HUMAN:
        return
    await move(f, s, project, task, TaskState.NEEDS_HUMAN, reason)
    s.add(Approval(project_id=project.id, task_id=task.id, kind=kind, reason=reason))


async def approve_plan(f: Factory, spec_id: int, actor: str) -> list[int]:
    """Turn an approved plan into tasks (state ``ready``) and mirror them as GitHub issues."""
    async with f.db.session() as s:
        spec = await s.get(Spec, spec_id)
        if spec is None or spec.state != SpecState.PLANNED or not spec.plan:
            raise PlanError("spec has no plan waiting for approval")
        project = await s.get(Project, spec.project_id)
        assert project is not None
        plan = PlanOutput.model_validate(spec.plan)
        check_plan(plan)
        by_key: dict[str, Task] = {}
        for p in plan.tasks:
            task = Task(
                project_id=project.id,
                spec_id=spec.id,
                title=p.title,
                body=p.body,
                acceptance=list(p.acceptance),
                type=TaskType(p.type),
                priority=p.priority,
                risk=RiskTier(p.risk_hint),
                state=TaskState.DRAFT,
            )
            s.add(task)
            await s.flush()
            for dep in p.depends_on:
                s.add(TaskDep(task_id=task.id, depends_on_id=by_key[dep].id))
            by_key[p.key] = task
        for task in by_key.values():
            await transition(s, task, TaskState.READY, f"plan for spec {spec.id} approved", actor)
            criteria = "\n".join(f"- [ ] {c}" for c in task.acceptance)
            task.issue_number = await f.github.create_issue(
                project.repo,
                task.title,
                f"{task.body}\n\n### Acceptance criteria\n{criteria}\n\n"
                f"_Managed by the software factory (task {task.id}, spec {spec.id})._",
                task_labels(task),
            )
        spec.state = SpecState.APPROVED
        for a in await s.scalars(
            select(Approval).where(
                Approval.spec_id == spec.id, Approval.state == ApprovalState.PENDING
            )
        ):
            a.state = ApprovalState.APPROVED
            a.decided_by = actor
            a.decided_at = datetime.now(UTC)
        return [t.id for t in by_key.values()]


async def decide_approval(f: Factory, approval_id: int, approve: bool, actor: str) -> None:
    async with f.db.session() as s:
        a = await s.get(Approval, approval_id)
        if a is None or a.state != ApprovalState.PENDING:
            raise InvalidTransition("approval is not pending")
        spec_id = a.spec_id
        kind = a.kind
        if kind == "plan" and spec_id is not None:
            if not approve:
                spec = await s.get(Spec, spec_id)
                assert spec is not None
                spec.state = SpecState.DRAFT
                spec.plan = None
                a.state = ApprovalState.REJECTED
                a.decided_by = actor
                a.decided_at = datetime.now(UTC)
            return_after = approve
        else:
            return_after = False
            task = await s.get(Task, a.task_id) if a.task_id else None
            project = await s.get(Project, a.project_id)
            assert project is not None
            a.state = ApprovalState.APPROVED if approve else ApprovalState.REJECTED
            a.decided_by = actor
            a.decided_at = datetime.now(UTC)
            if task is not None and task.state == TaskState.NEEDS_HUMAN:
                pr = await _open_pr(s, task.id)
                if approve and kind == "merge" and pr is not None:
                    # Human approved a merge the policy would not do on its own.
                    task.state = TaskState.MERGING
                    task.state_before_human = None
                    await queue.enqueue(
                        s, "merge_pr", {"pr_id": pr.id}, dedupe_key=f"merge:{pr.id}"
                    )
                else:
                    await resolve_human(s, task, resume=approve, actor=actor)
                await mirror_labels(f, project, task)
    if return_after and spec_id is not None:
        await approve_plan(f, spec_id, actor)


async def _open_pr(s: AsyncSession, task_id: int) -> PullRequest | None:
    return await s.scalar(
        select(PullRequest)
        .where(PullRequest.task_id == task_id, PullRequest.merged.is_(False))
        .order_by(PullRequest.id.desc())
    )


async def evaluate_pr(f: Factory, s: AsyncSession, pr: PullRequest) -> Decision | None:
    """Apply the merge policy to a PR and enqueue the next step."""
    task = await s.get(Task, pr.task_id) if pr.task_id else None
    project = await s.get(Project, pr.project_id)
    if task is None or project is None or task.state != TaskState.IN_REVIEW:
        return None
    facts = PrFacts(
        tier=RiskTier(task.risk),
        ci_state=pr.ci_state,
        review_verdict=pr.review_verdict,
        preview_verified=pr.preview_verified,
        fix_attempts=task.fix_attempts,
        max_fix_attempts=f.settings.max_fixer_attempts,
        auto_merge=auto_merge_settings(project.settings),
    )
    d = decide(facts)
    sha = pr.head_sha or "none"
    match d:
        case Decision.WAIT:
            pass
        case Decision.REVIEW:
            await queue.enqueue(
                s, "review_pr", {"pr_id": pr.id}, dedupe_key=f"review:{pr.id}:{sha}", priority=3
            )
        case Decision.FIX:
            problem = (
                "CI checks failed on the latest commit. Read the failing check logs "
                "(e.g. `gh pr checks` / `gh run view --log-failed`) and fix the cause."
                if pr.ci_state == "failure"
                else f"The reviewer requested changes:\n\n{pr.review_summary or ''}"
            )
            await move(f, s, project, task, TaskState.CHANGES_REQUESTED, problem[:500])
            await queue.enqueue(
                s,
                "fix_pr",
                {"pr_id": pr.id, "problem": problem},
                dedupe_key=f"fix:{pr.id}:{task.fix_attempts}",
                priority=2,
            )
        case Decision.VERIFY_PREVIEW:
            if project.settings.get("preview_url"):
                await queue.enqueue(
                    s, "verify_preview", {"pr_id": pr.id}, dedupe_key=f"preview:{pr.id}:{sha}"
                )
            else:
                await escalate(
                    f,
                    s,
                    project,
                    task,
                    "medium-risk PR approved; no preview_url to verify",
                    kind="merge",
                )
        case Decision.MERGE:
            await move(f, s, project, task, TaskState.MERGING, "policy: auto-merge")
            await queue.enqueue(s, "merge_pr", {"pr_id": pr.id}, dedupe_key=f"merge:{pr.id}")
        case Decision.NEEDS_HUMAN:
            maxed = task.fix_attempts >= f.settings.max_fixer_attempts
            reason = (
                f"fix attempts exhausted ({task.fix_attempts})"
                if maxed and (pr.ci_state == "failure" or pr.review_verdict == "changes")
                else f"{task.risk}-risk change needs a human merge decision"
            )
            await escalate(f, s, project, task, reason, kind="escalation" if maxed else "merge")
    return d
