# Research: software-factory.dev

Source: https://www.software-factory.dev/ (fetched 2026-12-07)
Pages read: `/` (home), `/sdlc` (SDLC Automation Map), `/dashboard` (Metrics Dashboard).
Not read: https://memo.software-factory.dev (the app), https://github.com/gitpod-io/memo (source repo, has a `/metrics` folder), https://background-agents.com, https://ona.com.

## Concept

Software Factory is a public experiment run by Ona (ona.com, formerly Gitpod). It is a
"self-driving codebase that ships continuously — built in the open, entirely by AI agents."

- Tagline: "Humans steer intent. Agents execute."
- The product built by the factory is **Memo**, a Notion-style note-taking app (Next.js + Supabase).
- Core idea: "You don't build Memo, you build a factory to build Memo."
- There is no pricing, docs or architecture page. It is a showcase, not a packaged product.

## Terminology

| Term | Meaning |
|---|---|
| Automation | A named AI agent job that runs on a trigger (16–17 in total). |
| Autonomous rate | Share of work done by agents without humans (85–88%). |
| Two-loop automation pattern | Build loop plus operate/feedback loop. |
| Progressive risk escalation | Agents act alone on low-risk work and escalate higher risk to humans. |
| In the loop → on the loop | Humans move from approving each step to supervising the system. |
| `AGENTS.md` | Repo-level instructions file for agents. |
| `quality.md` loop | Self-improvement loop where agents update a quality rules file. |
| Harness engineering | Designing the environment, tools and rules agents work in. |
| Plan mode | Turns a human brief into a product spec. |
| Verifiers | Agents that check work after merge (post-merge and UI). |
| Needs-Human | Label/state for work that agents escalate to a person. |

## SDLC pipeline (from `/sdlc`)

Stages: **Planning → Build → Review → Deploy → Operate**, plus a feedback loop where
"incidents & improvements flow back to planning."
Map legend: Ona Automation, Human Input, Platform Service, Feedback Loop.
Each node on the site is clickable to show its agent prompt. The prompts and the edges
between nodes were not in the fetched text.

| Stage | Nodes |
|---|---|
| Planning | Feature Planner, Feedback Digest, Product Improver, Human Input |
| Build | Feature Builder, Bug Fixer, Ona Sessions |
| Review | PR Reviewer, PR Shepherd, GitHub Actions |
| Deploy | Vercel, GitHub Actions, Post-Merge Verifier, UI Verifier |
| Operate | Incident Responder, Performance Monitor, Automation Auditor, Daily Metrics, Weekly Recap, Tweet Drafter |
| Cross-cutting | Needs-Human Requeue, Stale Issue Reviewer |

Known role behaviour:
- **Feature Planner** breaks a spec "into sequential GitHub issues."
- **Feature Builder / PR flow**: agents "wrote, reviewed, and resolved comments without human input."
- **PR Reviewer** runs on every PR from day 2.
- **Bug Fixer + Sentry**: Sentry catches runtime errors autonomously. Visual and interaction bugs still need a human to report them.
- **Incident Responder, Verifiers, Automation Auditor** form the operate stack.

## Human role

Humans supply intent, spec quality, feedback loops and taste.

- "Spec quality determines output quality, and the operations side of the factory needed more automations than the build side."
- "It's never been easier to feature bloat, and it's never been harder to differentiate." (Chris Weichel)
- "The question isn't what you can build. It's what you choose not to."
- Experiment rule: ship fast, demo internally, two weeks to production or roll back.

## Tech stack (stated)

- App: Next.js 16, Supabase (DB + auth), Lexical (rich-text editor), Storybook (design system).
- Platform: GitHub (issues, PRs, Actions), Vercel (deploy), Sentry (monitoring), Ona (agent sessions, auto-approvals).
- Dashboard: TypeScript + SQL + CSS + Chart.js. Data from `gitpod-io/memo/metrics`, refreshed twice daily.
- Memo features built by agents: auth, workspaces, pages, Lexical editor, full-text search, markdown import/export, member invites.
- Alternative architecture shown on one stream (another company): Rust state machine, adversarial agent review, dependency-graph orchestration, nightly overseer that "spots inefficiencies across all agent conversations."

## Metrics (snapshots, not live)

| Source | PRs merged | Lines | Tests | Autonomous | Other |
|---|---|---|---|---|---|
| Home page | 688 | 77,424 | — | 88% | 100% CI green |
| Dashboard (Day 18, 2026-05-01) | 489 (~23/day) | 66K | 2,046 (1,730 unit + 316 E2E) | 85% | 512 commits, 351 issues closed, 99.7% CI pass |
| Stream 10 (Apr 24) | 375 | 50K+ | 1,067 | 87% | 16 automations, median PR-to-merge 4.9 min |

## Stream timeline (Apr 13–24, 2026)

1. Kickoff, harness engineering
2. First scaffold, `AGENTS.md`, PR Reviewer live
3. First 50 PRs in a day; plan mode, two-loop pattern, progressive risk escalation
4. Automation roadmap; in the loop → on the loop
5. 14–16 automations; `quality.md` loop; 12 bugs filed by a human
6. Design week; Storybook for taste
7. Feedback tool built live; spec quality, feedback loops, taste
8. Product management; choosing what not to build
9. Alternative architecture (Rust orchestrator)
10. Finale

## Inputs and outputs

- Inputs: human brief/intent, spec from plan mode, user feedback, bug reports, design rules, Storybook.
- Outputs: GitHub issues, merged PRs, Vercel deploys, daily metrics, weekly recap, tweet drafts, metrics dashboard.
