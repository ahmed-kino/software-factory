"""Worker: leases jobs from the queue and runs their handlers. Also drives scheduler ticks."""

from __future__ import annotations

import asyncio
import os
import socket
import traceback

import structlog

from factory.db.models import Job
from factory.engine import queue
from factory.engine.context import Factory, kill_switch_on
from factory.engine.handlers import HANDLERS, on_job_dead
from factory.engine.runner import RunBlocked
from factory.engine.scheduler import tick

log = structlog.get_logger()


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


async def run_one(f: Factory, wid: str | None = None) -> Job | None:
    """Lease and run one job. Returns the job, or None if the queue was empty."""
    wid = wid or worker_id()
    async with f.db.session() as s:
        if await kill_switch_on(s):
            return None
        job = await queue.lease(s, wid, f.settings.job_lease_s, postgres=f.db.is_postgres)
        if job is None:
            return None
        s.expunge(job)
    handler = HANDLERS.get(job.kind)
    try:
        if handler is None:
            raise RuntimeError(f"no handler for job kind {job.kind!r}")
        await handler(f, job)
    except RunBlocked as e:
        # Not the job's fault: put it back without using an attempt.
        log.warning("job.blocked", job=job.id, reason=str(e))
        async with f.db.session() as s:
            j = await s.get(Job, job.id)
            assert j is not None
            j.attempts -= 1
            await queue.fail(s, job.id, str(e))
        return job
    except Exception:
        err = traceback.format_exc()
        log.error("job.failed", job=job.id, kind=job.kind, error=err[-2000:])
        async with f.db.session() as s:
            retry = await queue.fail(s, job.id, err)
            j = await s.get(Job, job.id)
            assert j is not None
            await s.flush()  # write the failure before detaching, or expunge discards it
            s.expunge(j)
        if not retry:
            await on_job_dead(f, j)
        return job
    async with f.db.session() as s:
        await queue.complete(s, job.id)
    log.info("job.done", job=job.id, kind=job.kind)
    return job


async def drain(f: Factory, max_jobs: int = 1000) -> int:
    """Run jobs until the queue is empty (tests and one-shot CLI use)."""
    n = 0
    while n < max_jobs and await run_one(f):
        n += 1
    return n


async def serve(f: Factory, *, concurrency: int = 1, tick_s: float = 30, idle_s: float = 2) -> None:
    """Long-running loop: scheduler ticks plus ``concurrency`` job runners."""
    stop = asyncio.Event()
    async with f.db.session() as s:
        n = await queue.reclaim_orphaned(s, socket.gethostname(), os.getpid())
    if n:
        log.warning("jobs.reclaimed", count=n, reason="previous worker process died")

    async def ticker() -> None:
        while not stop.is_set():
            try:
                await tick(f)
            except Exception:
                log.error("tick.failed", error=traceback.format_exc()[-2000:])
            await asyncio.sleep(tick_s)

    async def runner(i: int) -> None:
        wid = f"{worker_id()}:{i}"
        while not stop.is_set():
            job = await run_one(f, wid)
            if job is None:
                await asyncio.sleep(idle_s)

    await asyncio.gather(ticker(), *(runner(i) for i in range(concurrency)))
