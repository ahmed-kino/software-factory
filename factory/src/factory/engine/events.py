"""Inbound events (GitHub webhooks, Sentry, feedback) turned into state changes and jobs."""

from __future__ import annotations

from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from factory.db.models import Project, PullRequest, Task, TaskState, WebhookEvent
from factory.engine import queue
from factory.engine.context import Factory
from factory.engine.flow import evaluate_pr, move
from factory.engine.states import OPEN_PR_STATES

log = structlog.get_logger()

FAILED_CONCLUSIONS = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}


async def record_delivery(
    f: Factory, source: str, delivery_id: str, event: str, payload: dict[str, Any]
) -> bool:
    """Store a webhook delivery. Returns False if it was already processed."""
    try:
        async with f.db.session() as s:
            s.add(
                WebhookEvent(source=source, delivery_id=delivery_id, event=event, payload=payload)
            )
    except IntegrityError:
        return False
    return True


async def ci_result(f: Factory, repo: str, sha: str, state: str) -> bool:
    """Set CI state for the open PR whose head is ``sha``. ``state``: success|failure|pending."""
    async with f.db.session() as s:
        pr = await s.scalar(
            select(PullRequest)
            .join(Project, Project.id == PullRequest.project_id)
            .where(Project.repo == repo, PullRequest.head_sha == sha, PullRequest.merged.is_(False))
        )
        if pr is None:
            return False
        pr.ci_state = state
        await evaluate_pr(f, s, pr)
        return True


async def handle_github(f: Factory, event: str, payload: dict[str, Any]) -> str:
    repo = (payload.get("repository") or {}).get("full_name", "")
    match event:
        case "check_suite" if payload.get("action") == "completed":
            suite = payload["check_suite"]
            state = "failure" if suite.get("conclusion") in FAILED_CONCLUSIONS else "success"
            found = await ci_result(f, repo, suite["head_sha"], state)
            return f"ci {state}" if found else "ci: no matching PR"
        case "pull_request":
            return await _pull_request(f, repo, payload)
        case "ping":
            return "pong"
    return "ignored"


async def _pull_request(f: Factory, repo: str, payload: dict[str, Any]) -> str:
    gh_pr = payload["pull_request"]
    action = str(payload.get("action"))
    if action not in ("closed", "synchronize"):
        return f"pr {action}"
    return await apply_pr_state(
        f,
        repo,
        int(gh_pr["number"]),
        closed=action == "closed",
        merged=bool(gh_pr.get("merged")),
        head_sha=gh_pr["head"]["sha"],
    )


async def apply_pr_state(
    f: Factory, repo: str, number: int, *, closed: bool, merged: bool, head_sha: str
) -> str:
    """Bring a managed PR (and its task) in line with what GitHub says about it.

    Shared by webhooks and by polling (``sync_open_prs``), so a missed webhook changes nothing.
    """
    async with f.db.session() as s:
        pr = await s.scalar(
            select(PullRequest)
            .join(Project, Project.id == PullRequest.project_id)
            .where(Project.repo == repo, PullRequest.number == number)
        )
        if pr is None:
            return "pr: not managed"
        task = await s.get(Task, pr.task_id) if pr.task_id else None
        project = await s.get(Project, pr.project_id)
        assert project is not None
        if merged and not pr.merged:
            pr.merged = True
            if task and task.state in OPEN_PR_STATES:
                await move(f, s, project, task, TaskState.MERGED, "merged on GitHub", actor="human")
            return "merged externally"
        if closed and not merged:
            if task and task.state in OPEN_PR_STATES:
                await move(
                    f, s, project, task, TaskState.CANCELLED, "PR closed on GitHub", actor="human"
                )
                return "closed externally"
            return "closed"
        if head_sha != pr.head_sha and not pr.merged:
            # Someone other than the factory pushed: re-run CI + review on the new head.
            pr.head_sha = head_sha
            pr.ci_state = "pending"
            pr.review_verdict = None
            pr.preview_verified = None
            pr.human_commits = True
            return "external push"
        return "unchanged"


async def sync_open_prs(f: Factory) -> dict[str, int]:
    """Poll GitHub for every open managed PR: merges, closes, new commits and CI results.

    Webhooks need a public URL; polling makes a local install work without one.
    """
    counts = {"checked": 0, "changed": 0, "errors": 0}
    if not f.github_live:
        return counts
    async with f.db.session() as s:
        rows = (
            await s.execute(
                select(Project.repo, PullRequest.number, PullRequest.head_sha, PullRequest.ci_state)
                .join(Project, Project.id == PullRequest.project_id)
                .join(Task, Task.id == PullRequest.task_id)
                .where(
                    PullRequest.merged.is_(False),
                    Task.state.in_(OPEN_PR_STATES),
                    Project.paused.is_(False),
                )
            )
        ).all()
    for repo, number, sha, ci in rows:
        counts["checked"] += 1
        try:
            st = await f.github.pr_status(repo, number)
            outcome = await apply_pr_state(
                f, repo, number, closed=st.state == "closed", merged=st.merged, head_sha=st.head_sha
            )
            if outcome != "unchanged":
                counts["changed"] += 1
                log.info("pr.sync", repo=repo, pr=number, outcome=outcome)
            if st.state != "open":
                continue
            if outcome == "external push" or ci == "pending" or st.head_sha != sha:
                state = await f.github.ci_status(repo, st.head_sha)
                if state == "none":
                    continue  # no CI has reported yet; keep waiting
                if state != "pending" and await ci_result(f, repo, st.head_sha, state):
                    counts["changed"] += 1
                    log.info("pr.ci", repo=repo, pr=number, ci=state)
        except Exception as e:  # one bad PR must not stop the others
            counts["errors"] += 1
            log.warning("pr.sync_failed", repo=repo, pr=number, error=repr(e))
    return counts


async def submit_report(f: Factory, project_id: int, source: str, report: str) -> None:
    """Sentry alerts, user feedback, failed checks: Triage turns them into tasks."""
    async with f.db.session() as s:
        await queue.enqueue(
            s,
            "triage",
            {"project_id": project_id, "source": source, "report": report[:20000]},
            priority=3,
        )
