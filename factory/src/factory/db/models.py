"""ORM models. Postgres in production, SQLite for local dev and tests."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, ClassVar

from sqlalchemy import JSON, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSON, list[Any]: JSON}


# ---------- enums ----------


class TaskState(StrEnum):
    DRAFT = "draft"
    READY = "ready"
    BUILDING = "building"
    IN_REVIEW = "in_review"
    CHANGES_REQUESTED = "changes_requested"
    MERGING = "merging"
    MERGED = "merged"
    VERIFIED = "verified"
    FAILED = "failed"
    NEEDS_HUMAN = "needs_human"
    CANCELLED = "cancelled"


class TaskType(StrEnum):
    FEATURE = "feature"
    BUG = "bug"
    CHORE = "chore"


class RiskTier(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SpecState(StrEnum):
    DRAFT = "draft"
    PLANNING = "planning"
    PLANNED = "planned"  # plan produced, waiting for human approval
    APPROVED = "approved"
    DONE = "done"


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ApprovalState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


# ---------- tables ----------


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    repo: Mapped[str] = mapped_column(String(200))  # "owner/name"
    default_branch: Mapped[str] = mapped_column(String(100), default="main")
    local_path: Mapped[str | None] = mapped_column(String(500))  # clone used to create worktrees
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)  # parsed factory.toml
    paused: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Spec(Base):
    __tablename__ = "specs"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    state: Mapped[SpecState] = mapped_column(String(20), default=SpecState.DRAFT)
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # Planner output awaiting approval
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    spec_id: Mapped[int | None] = mapped_column(ForeignKey("specs.id"))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    acceptance: Mapped[list[Any]] = mapped_column(default=list)
    type: Mapped[TaskType] = mapped_column(String(20), default=TaskType.FEATURE)
    priority: Mapped[int] = mapped_column(default=2)  # 1 = highest
    risk: Mapped[RiskTier] = mapped_column(String(10), default=RiskTier.MEDIUM)
    state: Mapped[TaskState] = mapped_column(String(30), default=TaskState.DRAFT)
    state_before_human: Mapped[str | None] = mapped_column(String(30))
    issue_number: Mapped[int | None]
    branch: Mapped[str | None] = mapped_column(String(200))
    fix_attempts: Mapped[int] = mapped_column(default=0)
    build_attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    depends_on: Mapped[list[TaskDep]] = relationship(
        foreign_keys="TaskDep.task_id", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (Index("ix_tasks_project_state", "project_id", "state"),)


class TaskDep(Base):
    __tablename__ = "task_deps"

    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    depends_on_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), primary_key=True)


class TaskTransition(Base):
    """Audit log of every task state change."""

    __tablename__ = "task_transitions"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    from_state: Mapped[str] = mapped_column(String(30))
    to_state: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str] = mapped_column(Text, default="")
    actor: Mapped[str] = mapped_column(String(100), default="engine")
    at: Mapped[datetime] = mapped_column(default=utcnow)


class PullRequest(Base):
    __tablename__ = "pull_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), index=True)
    number: Mapped[int]
    head_sha: Mapped[str | None] = mapped_column(String(64))
    ci_state: Mapped[str] = mapped_column(String(20), default="pending")  # pending|success|failure
    review_verdict: Mapped[str | None] = mapped_column(String(20))  # approve|changes
    review_summary: Mapped[str | None] = mapped_column(Text)
    preview_verified: Mapped[bool | None]
    changed_files: Mapped[list[Any]] = mapped_column(default=list)
    merged: Mapped[bool] = mapped_column(default=False)
    human_commits: Mapped[bool] = mapped_column(default=False)

    __table_args__ = (UniqueConstraint("project_id", "number"),)


class Job(Base):
    """Work queue. Workers lease rows with SELECT ... FOR UPDATE SKIP LOCKED on Postgres."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    priority: Mapped[int] = mapped_column(default=5)  # lower runs first
    state: Mapped[JobState] = mapped_column(String(20), default=JobState.QUEUED)
    run_after: Mapped[datetime] = mapped_column(default=utcnow)
    attempts: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int] = mapped_column(default=3)
    lease_owner: Mapped[str | None] = mapped_column(String(100))
    lease_expires_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    __table_args__ = (Index("ix_jobs_pick", "state", "priority", "run_after"),)


class Run(Base):
    """One harness invocation by one agent."""

    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    agent: Mapped[str] = mapped_column(String(50))
    harness: Mapped[str] = mapped_column(String(50))
    model: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(64))
    status: Mapped[RunStatus] = mapped_column(String(20), default=RunStatus.RUNNING)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]


class RunEvent(Base):
    __tablename__ = "run_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # log|tool|result|error
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    at: Mapped[datetime] = mapped_column(default=utcnow)


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    spec_id: Mapped[int | None] = mapped_column(ForeignKey("specs.id"))
    kind: Mapped[str] = mapped_column(String(30))  # plan|merge|escalation
    reason: Mapped[str] = mapped_column(Text)
    state: Mapped[ApprovalState] = mapped_column(String(20), default=ApprovalState.PENDING)
    decided_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    decided_at: Mapped[datetime | None]


class WebhookEvent(Base):
    __tablename__ = "webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(20))
    delivery_id: Mapped[str] = mapped_column(String(100))
    event: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    received_at: Mapped[datetime] = mapped_column(default=utcnow)

    __table_args__ = (UniqueConstraint("source", "delivery_id"),)


class Control(Base):
    """Singleton-style key/value flags: kill switch, etc."""

    __tablename__ = "control"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(default=dict)
