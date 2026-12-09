"""Task state machine. Every state change in the system goes through ``transition``."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.models import Task, TaskState, TaskTransition

S = TaskState

TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    S.DRAFT: frozenset({S.READY, S.CANCELLED}),
    S.READY: frozenset({S.BUILDING, S.CANCELLED}),
    S.BUILDING: frozenset({S.IN_REVIEW, S.FAILED, S.READY}),
    # -> CANCELLED: a human closed the PR on GitHub without merging it.
    S.IN_REVIEW: frozenset({S.MERGING, S.CHANGES_REQUESTED, S.MERGED, S.FAILED, S.CANCELLED}),
    S.CHANGES_REQUESTED: frozenset({S.IN_REVIEW, S.FAILED, S.MERGED, S.CANCELLED}),
    S.MERGING: frozenset({S.MERGED, S.IN_REVIEW, S.FAILED, S.CANCELLED}),
    S.MERGED: frozenset({S.VERIFIED, S.FAILED}),
    S.FAILED: frozenset({S.READY, S.CANCELLED}),
    S.VERIFIED: frozenset(),
    S.CANCELLED: frozenset(),
    S.NEEDS_HUMAN: frozenset(),  # leaving needs_human is handled by ``resolve_human``
}

TERMINAL = frozenset({S.VERIFIED, S.CANCELLED})
# States where a PR exists and is still open.
OPEN_PR_STATES = frozenset({S.IN_REVIEW, S.CHANGES_REQUESTED, S.MERGING})
# States that count as "dependency satisfied".
DONE_STATES = frozenset({S.MERGED, S.VERIFIED})


class InvalidTransition(Exception):
    pass


def can_transition(src: TaskState, dst: TaskState) -> bool:
    if dst is S.NEEDS_HUMAN:
        return src not in TERMINAL and src is not S.NEEDS_HUMAN
    return dst in TRANSITIONS[src]


async def transition(
    session: AsyncSession,
    task: Task,
    dst: TaskState,
    reason: str = "",
    actor: str = "engine",
) -> None:
    src = TaskState(task.state)
    if not can_transition(src, dst):
        raise InvalidTransition(f"task {task.id}: {src} -> {dst} not allowed")
    if dst is S.NEEDS_HUMAN:
        task.state_before_human = src.value
    task.state = dst
    session.add(
        TaskTransition(
            task_id=task.id, from_state=src.value, to_state=dst.value, reason=reason, actor=actor
        )
    )


async def resolve_human(
    session: AsyncSession, task: Task, *, resume: bool, actor: str, reason: str = ""
) -> None:
    """Leave ``needs_human``: back to ``ready`` (resume) or ``cancelled``."""
    if task.state != S.NEEDS_HUMAN:
        raise InvalidTransition(f"task {task.id} is not in needs_human")
    dst = S.READY if resume else S.CANCELLED
    session.add(
        TaskTransition(
            task_id=task.id,
            from_state=S.NEEDS_HUMAN.value,
            to_state=dst.value,
            reason=reason or ("resumed by human" if resume else "cancelled by human"),
            actor=actor,
        )
    )
    task.state = dst
    task.state_before_human = None
    if resume:
        task.fix_attempts = 0
