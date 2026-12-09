"""Scheduler tick: decides what work starts. Agents never pick their own work."""

from __future__ import annotations

from dataclasses import dataclass, field

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.models import Job, JobState, Project, PullRequest, Task, TaskState, TaskType
from factory.engine import queue
from factory.engine.context import Factory, budget_left, kill_switch_on
from factory.engine.flow import evaluate_pr
from factory.engine.states import DONE_STATES, OPEN_PR_STATES

log = structlog.get_logger()


@dataclass
class TickReport:
    reclaimed: int = 0
    scheduled: list[int] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    pr_sync: dict[str, int] = field(default_factory=dict)


async def deps_satisfied(s: AsyncSession, task: Task) -> bool:
    ids = [d.depends_on_id for d in task.depends_on]
    if not ids:
        return True
    states = (await s.scalars(select(Task.state).where(Task.id.in_(ids)))).all()
    return len(states) == len(ids) and all(TaskState(x) in DONE_STATES for x in states)


def _sort_key(t: Task) -> tuple[int, int, int]:
    urgent_bug = t.type == TaskType.BUG and t.priority <= 2
    return (0 if urgent_bug else 1, t.priority, t.id)


async def pick_ready(s: AsyncSession, project: Project, capacity: int) -> list[Task]:
    """Ready tasks with satisfied deps, in order. Urgent bugs (p1/p2) preempt everything else."""
    if capacity <= 0:
        return []
    ready = (
        await s.scalars(
            select(Task).where(Task.project_id == project.id, Task.state == TaskState.READY)
        )
    ).all()
    candidates = [t for t in sorted(ready, key=_sort_key) if await deps_satisfied(s, t)]
    urgent = [t for t in candidates if t.type == TaskType.BUG and t.priority <= 2]
    return (urgent or candidates)[:capacity]


async def tick(f: Factory) -> TickReport:
    report = TickReport()
    # Pull merges / closes / CI from GitHub first (no-op in dry run). Outside the main
    # session: it makes network calls and commits its own changes.
    from factory.engine.events import sync_open_prs

    report.pr_sync = await sync_open_prs(f)
    async with f.db.session() as s:
        report.reclaimed = await queue.reclaim_expired(s)
        if await kill_switch_on(s):
            report.skipped["*"] = "kill switch"
            return report
        projects = (await s.scalars(select(Project).where(Project.paused.is_(False)))).all()
        for project in projects:
            # Re-run the merge policy on open PRs: catches missed webhooks.
            open_prs = (
                await s.scalars(
                    select(PullRequest)
                    .join(Task, Task.id == PullRequest.task_id)
                    .where(
                        PullRequest.project_id == project.id,
                        PullRequest.merged.is_(False),
                        Task.state == TaskState.IN_REVIEW,
                    )
                )
            ).all()
            for pr in open_prs:
                await evaluate_pr(f, s, pr)

            if await budget_left(s, f.settings, project) <= 0:
                report.skipped[project.name] = "budget exhausted"
                continue
            limit = int(project.settings.get("max_open_prs", f.settings.max_open_prs))
            active = (
                await s.scalar(
                    select(func.count(Task.id)).where(
                        Task.project_id == project.id,
                        Task.state.in_([TaskState.BUILDING, TaskState.MERGING, *OPEN_PR_STATES]),
                    )
                )
                or 0
            )
            # Build jobs already queued count against capacity too.
            queued = (
                await s.scalars(
                    select(Job.payload).where(
                        Job.kind == "build_task", Job.state == JobState.QUEUED
                    )
                )
            ).all()
            queued_ids = {int(p["task_id"]) for p in queued}
            project_queued = (
                await s.scalar(
                    select(func.count(Task.id)).where(
                        Task.project_id == project.id, Task.id.in_(queued_ids)
                    )
                )
                if queued_ids
                else 0
            )
            active += project_queued or 0
            for task in await pick_ready(s, project, limit - active):
                job = await queue.enqueue(
                    s,
                    "build_task",
                    {"task_id": task.id},
                    dedupe_key=f"build:{task.id}",
                    priority=1 if task.type == TaskType.BUG else 4,
                )
                if job:
                    report.scheduled.append(task.id)
    if report.scheduled:
        log.info("scheduler.tick", scheduled=report.scheduled)
    return report
