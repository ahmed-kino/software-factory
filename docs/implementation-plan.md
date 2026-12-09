# Implementation Plan: Software Factory

Status: v3 (2026-12-07). Phase 0–1 and the engine side of Phase 2 are implemented in `factory/`; see section 11.
Background: [research/software-factory-dev.md](research/software-factory-dev.md)

## 1. Goal

Build a self-hosted **software factory**: a system where humans write intent and specs,
and AI agents plan, build, review, ship and operate a target codebase.

- **Factory core:** Python 3.13, managed with `uv`.
- **Control-plane UI:** Next.js (App Router) + TypeScript + Tailwind + shadcn/ui + Supabase (Postgres + Auth).
- **Platform:** GitHub (repos, issues, PRs, Actions), Sentry, Vercel (UI deploy).

The factory is generic. It can drive any GitHub repo that contains a `factory.toml`
and an `AGENTS.md`. The first target repo is a small sample app used to dogfood the system.

## 2. What we learned from `gitpod-io/memo` (reference only)

The repo has **no licence**, so we copy no code, prompts or config. We only reuse ideas.

How their factory works:
- 17 agent jobs, one YAML file each in `.ona/automations/`. Each holds a trigger (cron, PR webhook or manual), limits (`maxParallel`, `maxTotal`) and one long prompt.
- The jobs run on Ona's hosted agent platform. There is no orchestrator code in the repo.
- **GitHub labels are the only state machine**: `status:backlog|in-progress|in-review|done`, `priority:1-3`, type labels, and a `needs-human` hard stop.
- Prompts do the scheduling themselves: they call `gh` + `jq` to count open PRs, check priority bugs and resolve `Depends on #N` dependencies.
- One "PR Reviewer" agent fixes CI (max 3 `[ci-fix]` attempts), reviews the diff and also merges it.
- Knowledge base for agents: `AGENTS.md`, `.agents/architecture.md`, `conventions.md`, `design.md`, `quality.md` (quality grades per domain, kept up to date by agents).
- A weekly Automation Auditor reviews agent output and updates the knowledge base.
- Metrics are JSON files committed daily to `metrics/daily/`.

## 3. How our design differs

| Area | Memo (reference) | Our factory |
|---|---|---|
| Runtime | Hosted platform (Ona) | Own Python orchestrator, self-hosted |
| State | GitHub labels only | Postgres is the source of truth; labels are a mirror for visibility |
| Scheduling | Written in prompts (`gh` + `jq`) | Deterministic Python code; agents only get work that is ready |
| Merge decision | The reviewer agent merges | A policy engine in code merges, based on risk tier, CI and review result |
| Review vs fix | Same agent fixes CI, reviews and merges | Separate agents: Reviewer never edits code; Fixer never approves |
| Concurrency | Limits per automation | Global queue with leases, per-agent limits and per-repo locks |
| Cost | Not tracked | Tokens and cost recorded per run; daily budget; kill switch |
| Visibility | GitHub + static dashboard | Live control-plane UI: board, runs, logs, approvals, metrics |
| Agent config | YAML + prompt in target repo | Agent definitions versioned in the factory; target repo only holds project context |
| Isolation | Platform devcontainer | One container + git worktree per run, scoped tokens |

Principle: **code decides, agents create.** Routing, priority, dependency checks, retries,
limits and merges are plain Python with tests. LLM agents only plan, write, review and triage.

## 4. Architecture

```
               ┌──────────────────────── Next.js control plane (web/) ───────────────────────┐
               │ Specs · Board · Runs (live logs) · Approvals · Agents · Budgets · Metrics    │
               └───────────────────────────────┬──────────────────────────────────────────────┘
                                               │ REST + SSE (JWT from Supabase Auth)
┌──────────────────────────────── Python factory (factory/, uv) ───────────────────────────────┐
│  api (FastAPI)   ── webhooks: GitHub, Sentry · REST for UI · SSE streams                     │
│  scheduler       ── cron jobs + reconciler (repairs drift between DB and GitHub)              │
│  engine          ── state machine · policy engine · queue (Postgres SKIP LOCKED)             │
│  workers         ── take jobs, prepare sandbox, run agent, record result                     │
│  agents          ── Planner · Builder · Reviewer · Fixer · Verifier · Triage · Auditor · Reporter │
│  integrations    ── GitHub App · Sentry · Vercel · LLM provider                              │
└───────────────┬───────────────────────────────┬──────────────────────────────────────────────┘
                │                               │
        Postgres (Supabase)              Sandbox: Docker container + git worktree per run
```

### 4.1 Repo layout (monorepo)

```
software-factory/
├── factory/                  # Python, uv project
│   ├── pyproject.toml
│   ├── src/factory/
│   │   ├── api/              # FastAPI app, routers, webhook handlers
│   │   ├── engine/           # state machine, policy, queue, scheduler
│   │   ├── workers/          # worker loop, sandbox manager
│   │   ├── agents/           # one module per agent + prompts/*.md
│   │   ├── integrations/     # github, sentry, vercel, llm
│   │   ├── db/               # models, repositories
│   │   └── cli.py            # `factory` CLI (typer)
│   └── tests/
├── web/                      # Next.js control plane
├── factory/migrations/       # Alembic migrations (TODO; dev uses create_all)
├── docs/
├── docker/                   # sandbox image(s)
└── .github/workflows/        # CI for factory + web
```

### 4.2 Python stack

| Concern | Choice |
|---|---|
| Package/env | `uv` (workspace, `uv.lock`, `uv run`) |
| API | FastAPI + Uvicorn |
| Models/config | Pydantic v2, `pydantic-settings` |
| DB access | SQLAlchemy 2 (async) + `asyncpg` (Postgres) / `aiosqlite` (dev, tests); Alembic migrations to add |
| Queue | Postgres table + `SELECT … FOR UPDATE SKIP LOCKED` (no Redis at first) |
| Cron | APScheduler (or a simple tick loop) |
| GitHub | GitHub App + `githubkit` (async) |
| Agent runtime | Existing coding-agent CLIs ("harnesses") behind a `Harness` interface: Claude Code by default; see section 6.2 |
| Sandbox | Docker SDK for Python; one container per run with a git worktree |
| CLI | Typer |
| Logging/errors | `structlog`, `sentry-sdk` |
| Quality | `ruff` (lint + format), `pyright` (strict), `pytest` + `pytest-asyncio`, `respx` for HTTP mocks |

### 4.3 Web stack

Next.js (App Router, server components by default), TypeScript strict, Tailwind, shadcn/ui,
Supabase Auth (GitHub OAuth), TanStack Query for client data, Recharts or Chart.js for metrics,
Storybook for components, Vitest + Playwright for tests.
The UI calls only the FastAPI API. The TS client is generated from FastAPI's OpenAPI schema
(`openapi-typescript`), so types stay in sync.

## 5. Core domain model

Tables (SQLAlchemy models in `factory/src/factory/db/models.py`):

| Table | Purpose |
|---|---|
| `projects` | Target repos: GitHub installation, default branch, settings from `factory.toml` |
| `specs` | Human-written specs: markdown, status (`draft`, `planning`, `approved`, `done`) |
| `tasks` | Work items: type, priority, risk tier, state, spec link, GitHub issue number |
| `task_deps` | Task dependency edges (a DAG, checked for cycles) |
| `runs` | One agent run: agent, task, trigger, status, start/end, tokens, cost, exit reason |
| `run_events` | Streamed log lines and tool calls for a run (feeds the live UI) |
| `pull_requests` | PR mirror: number, task, head SHA, CI state, review verdict, merge state |
| `jobs` | The queue: kind, payload, priority, `run_after`, lease owner, lease expiry, attempts |
| `approvals` | Items waiting for a human: reason, context, decision, decided_by |
| `policies` | Risk rules: path globs to risk tier, auto-merge allowed per tier |
| `budgets` | Daily and monthly limits per project and per agent; kill switch flag |
| `metrics_daily` | Daily rollups for the dashboard |
| `webhook_events` | Raw inbound webhooks, deduplicated by delivery ID |

### 5.1 Task state machine

```
draft ─► ready ─► building ─► in_review ─► merging ─► merged ─► verified
            ▲         │            │                     │
            │         ▼            ▼                     ▼
            └──── failed ◄── changes_requested      regression ─► (new bug task)

Any state ─► needs_human ─► (human decision) ─► ready | cancelled
```

- Transitions live in one module, with guards, and every transition is written to an audit log.
- `ready` means every dependency is `merged` or `verified`. The engine computes this, not an agent.
- GitHub labels are updated after each transition (`factory:<state>`), as a read-only mirror.
- The reconciler runs every 5 minutes and repairs drift (for example a PR merged by hand).

### 5.2 Risk tiers and merge policy

| Tier | Example paths | Merge rule |
|---|---|---|
| `low` | docs, tests, copy, styles | Auto-merge after green CI + Reviewer approval |
| `medium` | app features, API routes | Auto-merge after green CI + Reviewer approval + Verifier preview pass |
| `high` | auth, DB migrations, billing, CI config, infra, secrets | Always `needs_human` |

The tier is the highest tier of any changed file. Path globs live in `factory.toml` per project.

## 6. Agents

Each agent has: a prompt file, an allowed tool list, a sandbox profile, limits
(max turns, max tokens, timeout) and a typed output schema (Pydantic).
The engine validates the output. Invalid output counts as a failed run.

| Agent | Trigger (decided by engine) | Input | Output |
|---|---|---|---|
| **Planner** | Spec approved in UI | Spec + repo context | Task list with deps, acceptance criteria, risk hints. A human approves the plan before tasks become `ready`. |
| **Builder** | Task becomes `ready` and capacity is free | Task + `AGENTS.md` + repo | Branch + PR + summary of how each acceptance criterion is met |
| **Reviewer** | PR CI finished | Diff + task + conventions | Verdict (`approve` / `changes`) + inline comments. Read-only. |
| **Fixer** | CI failed or review asked for changes | PR + failure logs or comments | New commits on the PR. Max 3 attempts, then `needs_human`. |
| **Verifier** | Preview deploy ready (pre-merge) and production deploy (post-merge) | URL + task + acceptance criteria | Pass/fail with Playwright evidence (screenshots, traces) |
| **Triage** | Sentry alert, feedback item, failed verification | Event data | Deduplicated bug task with priority, or a link to an existing task |
| **Auditor** | Weekly cron | Run history from DB, failures, costs | Report + PR with prompt and knowledge-base improvements (always `needs_human`) |
| **Reporter** | Daily and weekly cron | Metrics | Summary in the UI (and optionally Slack) |

Not in scope at first: tweet drafting, a separate "product improver". Triage + Planner cover that.

### 6.1 Project knowledge in the target repo

The target repo holds only project context, which agents read:
- `AGENTS.md`: commands (install, lint, test, build), structure, rules.
- `docs/agents/architecture.md`, `conventions.md`, `design.md`.
- `docs/agents/lessons.md`: short rules added by the Auditor after repeated failures.
- `factory.toml`: commands, risk globs, limits, preview URL pattern.

### 6.2 Harness adapters

The factory never implements its own agent loop. Each agent run calls an existing coding-agent
CLI non-interactively inside the task's git worktree, through one interface
(`factory/src/factory/harness/base.py`):

```python
class Harness(Protocol):
    name: str
    async def run(self, req: HarnessRequest, on_event: EventSink) -> HarnessResult: ...
```

| Harness | Adapter | How it is driven | Status |
|---|---|---|---|
| `claude-code` (default) | `ClaudeCodeHarness` | `claude -p --output-format json --json-schema … --max-budget-usd …`; read-only agents get only Read/Glob/Grep/`git diff/log/show` | Command build + output parsing unit-tested; not yet run against the live CLI |
| `codex` | `CommandHarness` template | `codex exec --full-auto -C {cwd} {prompt}`; answer from last ```json block | Template only; verify flags first |
| `gemini` | `CommandHarness` template | `gemini -p {prompt} --yolo` | Template only; verify flags first |
| `fake` | `FakeHarness` | Scripted results, used by tests | Used by all flow tests |

Choosing a harness, highest priority first: project `factory.toml` `[harness].<agent>` →
code override → agent default → `[harness].default` → `FACTORY_DEFAULT_HARNESS`.
A new harness is one class with a `run` method, registered in `harness/__init__.py`.
Every run records harness, model, prompt version, cost and tokens, so harnesses can be compared.

## 7. Phases

Each phase ends with an exit check. Do not start the next phase until it passes.

### Phase 0: Foundations
- `uv init` the `factory/` project; add ruff, pyright, pytest; `uv run` tasks.
- Next.js app in `web/` with Supabase Auth (GitHub OAuth) and an empty shell layout.
- Supabase project + first migrations (`projects`, `jobs`, `runs`, `run_events`, `webhook_events`).
- CI: lint, typecheck and test for both `factory/` and `web/`.
- Docker sandbox image (git, Node, Python, `uv`, `gh`, Playwright).
- GitHub App with minimal permissions (contents, issues, pull requests, checks).
- **Exit:** `uv run factory doctor` checks DB, GitHub App and Docker, and all pass.

### Phase 1: Engine without LLMs
- State machine, queue with leases and retries, scheduler, reconciler.
- Webhook ingestion with signature check and dedupe.
- `FakeHarness` that returns scripted outputs, so the whole flow is testable without an LLM.
- **Exit:** a full spec → tasks → PR → merge flow passes in tests with fake agents.

### Phase 2: Build loop with real agents
- Claude Code harness adapter; sandbox manager (worktree + container per run).
- Planner, Builder, Reviewer, Fixer.
- Policy engine and auto-merge for `low` tier only.
- Token and cost tracking per run; daily budget and kill switch.
- **Exit:** on the sample target repo, 5 approved tasks become merged PRs with no human code edits.

### Phase 3: Control-plane UI
- Pages: Overview, Specs (editor + plan review), Board (tasks by state), Run detail (live log via SSE), PRs, Approvals inbox, Agents (enable/disable, limits, prompt version), Budgets, Settings.
- Role checks: `owner`, `operator`, `viewer`.
- **Exit:** a user can write a spec, approve the plan, watch runs live and clear a `needs_human` item, all from the UI.

### Phase 4: Verify and operate
- Verifier with Playwright on preview and production URLs.
- Enable `medium` tier auto-merge (needs a Verifier pass).
- Triage from Sentry webhooks and a feedback endpoint.
- Revert flow: a failed production verification opens a revert PR and a bug task.
- **Exit:** a seeded production bug becomes a merged fix PR without a human starting it.

### Phase 5: Metrics and self-improvement
- Daily rollups: PRs merged, autonomous rate, PR-to-merge time, CI pass rate, cost per merged PR, `needs_human` rate per agent.
- Metrics dashboard in the UI; Reporter summaries.
- Auditor: reads failed runs, proposes prompt and `lessons.md` changes as PRs.
- Prompt versions stored per run, so we can compare success rate across versions.
- **Exit:** the dashboard shows 7 days of real data; the Auditor has opened at least one useful PR.

### Phase 6: Hardening
- Multi-project support; per-project budgets.
- Parallel builders with file-overlap checks to reduce merge conflicts.
- Verify and harden the Codex/Gemini harness adapters; per-agent harness A/B comparison.
- Backups, rate-limit handling, load tests for the queue.

## 8. Guardrails

- Agents never get production secrets. Deploys only go through CI.
- Each run gets a short-lived GitHub App token scoped to one repo.
- The sandbox has no access to the host Docker socket or the factory DB.
- Outbound network in the sandbox is limited to package registries, GitHub and the LLM API.
- Global kill switch: in the UI and as an env flag. It stops new jobs and cancels running ones.
- Hard limits: max open PRs per project, max runs per hour, max Fixer attempts (3).
- Every agent action is logged and linked to its task, run and prompt version.
- Text from issues, PRs, comments and webhooks is untrusted input. Prompts mark it as data, and agents cannot change policies, budgets or their own config.

## 9. Metrics definitions

| Metric | Definition |
|---|---|
| Autonomous rate | Merged PRs with no human-authored commits ÷ all merged PRs |
| PR-to-merge time | Median time from PR opened to merged |
| First-pass rate | PRs merged without any Fixer run ÷ merged PRs |
| Escalation rate | Tasks that reached `needs_human` ÷ tasks started |
| Cost per merged PR | LLM cost of all runs on a task ÷ merged PRs |
| Regression rate | Merged PRs followed by a revert or a linked bug within 7 days |

## 10. Open decisions

1. **First target app**: what will the factory build first?
2. **Hosting** for the Python factory: one VM with Docker, or a container platform (Fly.io, Railway, Kubernetes)?
3. **LLM provider and models**: which models per agent, for example a stronger model for Planner/Reviewer and a faster one for Fixer.
4. **Budget**: daily spend limit for the first month.
5. **Notifications**: UI only, or also Slack/Discord/email?

## 11. Implementation status

Code lives in `factory/` (Python 3.13, `uv`). Checks: `ruff`, `pyright`, `pytest` (36 tests).

| Area | Status |
|---|---|
| Config, DB models, async session | Done (SQLite + Postgres via SQLAlchemy) |
| Task state machine + audit log | Done (`engine/states.py`) |
| Risk tiers + merge policy | Done (`engine/policy.py`) |
| Job queue (leases, retries, dedupe, `SKIP LOCKED` on Postgres) | Done (`engine/queue.py`) |
| Scheduler (capacity, deps, urgent-bug preemption, budget, kill switch) | Done (`engine/scheduler.py`) |
| Handlers: plan, build, review, fix, merge, verify (preview + prod), triage | Done (`engine/handlers.py`) |
| Harness adapters | Done; see 6.2 |
| GitHub port (REST) + webhook signature + dedupe | Done; REST client not yet run against GitHub |
| Git worktrees per run | Done, tested against real local git repos |
| Control-plane API (FastAPI, SSE run logs) | Done (`api/app.py`) |
| CLI (`factory doctor/serve/worker/add-project/kill-switch/show-agents`) | Done |
| CI workflow | Done (`.github/workflows/ci.yml`) |
| Docker sandbox per run | Not started (worktrees run on the host) |
| Alembic migrations | Not started (`create_all` for now) |
| Next.js control-plane UI (`web/`) | Done: overview, board, specs + plan approval, approvals, runs with live log, projects, kill switch. Auth is the API bearer token via a server-side proxy; Supabase Auth not added |
| Metrics rollups, Reporter, Auditor agents | Not started |
