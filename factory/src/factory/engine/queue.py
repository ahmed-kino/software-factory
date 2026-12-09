"""Postgres-backed job queue with leases. Works on SQLite for tests (no SKIP LOCKED there)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.models import Job, JobState


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    # SQLite returns naive datetimes.
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


async def enqueue(
    session: AsyncSession,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    dedupe_key: str | None = None,
    priority: int = 5,
    delay_s: float = 0,
    max_attempts: int = 3,
) -> Job | None:
    """Add a job. Returns None if a job with the same dedupe key is already queued or running."""
    if dedupe_key:
        existing = await session.scalar(
            select(Job.id).where(
                Job.dedupe_key == dedupe_key,
                Job.state.in_([JobState.QUEUED, JobState.RUNNING]),
            )
        )
        if existing:
            return None
    job = Job(
        kind=kind,
        payload=payload or {},
        dedupe_key=dedupe_key,
        priority=priority,
        run_after=_now() + timedelta(seconds=delay_s),
        max_attempts=max_attempts,
    )
    session.add(job)
    await session.flush()
    return job


async def lease(
    session: AsyncSession, worker_id: str, lease_s: int, *, postgres: bool
) -> Job | None:
    stmt = (
        select(Job)
        .where(Job.state == JobState.QUEUED, Job.run_after <= _now())
        .order_by(Job.priority, Job.run_after, Job.id)
        .limit(1)
    )
    if postgres:
        stmt = stmt.with_for_update(skip_locked=True)
    job = await session.scalar(stmt)
    if job is None:
        return None
    job.state = JobState.RUNNING
    job.attempts += 1
    job.lease_owner = worker_id
    job.lease_expires_at = _now() + timedelta(seconds=lease_s)
    await session.flush()
    return job


async def complete(session: AsyncSession, job_id: int) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(state=JobState.DONE, lease_owner=None, lease_expires_at=None)
    )


async def fail(session: AsyncSession, job_id: int, error: str) -> bool:
    """Record a failure. Returns True if the job will be retried."""
    job = await session.get(Job, job_id)
    if job is None:
        return False
    job.last_error = error[-4000:]
    job.lease_owner = None
    job.lease_expires_at = None
    if job.attempts < job.max_attempts:
        job.state = JobState.QUEUED
        job.run_after = _now() + timedelta(seconds=30 * 2 ** (job.attempts - 1))
        return True
    job.state = JobState.FAILED
    return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def reclaim_orphaned(session: AsyncSession, hostname: str, own_pid: int) -> int:
    """Requeue jobs leased by a worker process on this host that no longer exists.

    Without this, a restarted worker waits for the old lease (default 65 min) to expire.
    Lease owners look like ``host:pid:runner``.
    """
    rows = (await session.scalars(select(Job).where(Job.state == JobState.RUNNING))).all()
    n = 0
    for job in rows:
        parts = (job.lease_owner or "").split(":")
        if len(parts) < 2 or parts[0] != hostname or not parts[1].isdigit():
            continue
        pid = int(parts[1])
        if pid == own_pid or _pid_alive(pid):
            continue
        job.state = JobState.QUEUED
        job.attempts -= 1  # the worker died; the job itself did not fail
        job.last_error = f"worker {job.lease_owner} died"
        job.lease_owner = None
        job.lease_expires_at = None
        job.run_after = _now()
        n += 1
    return n


async def reclaim_expired(session: AsyncSession) -> int:
    """Put jobs whose worker died back in the queue."""
    rows = (await session.scalars(select(Job).where(Job.state == JobState.RUNNING))).all()
    n = 0
    now = _now()
    for job in rows:
        if job.lease_expires_at and _aware(job.lease_expires_at) < now:
            job.state = JobState.QUEUED if job.attempts < job.max_attempts else JobState.FAILED
            job.last_error = "lease expired"
            job.lease_owner = None
            job.lease_expires_at = None
            n += 1
    return n
