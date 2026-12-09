# Software Factory

A self-hosted system where humans write specs and AI coding agents plan, build, review, fix,
merge and verify the work on a GitHub repository. The Python engine decides *what* runs and
*when*; existing agent harnesses (Claude Code by default) do the coding.

- Plan: [docs/implementation-plan.md](docs/implementation-plan.md)
- Background research: [docs/research/software-factory-dev.md](docs/research/software-factory-dev.md)

## Layout

```
factory/   Python core (uv): engine, harness adapters, API, CLI, tests
web/       Next.js control-plane UI
docs/      plan and research
```

## Quick start

```sh
cd factory
uv sync
cp .env.example .env            # optional settings; GitHub login is via `gh`
uv run factory doctor           # check tools, DB, config
uv run factory add-project demo owner/repo --clone /path/to/local/clone
uv run factory serve --worker   # API on :8000 plus scheduler and workers
```

Then start the UI in a second terminal:

```sh
cd web
cp .env.example .env.local      # set FACTORY_API_TOKEN if the API has one
npm install
npm run dev                     # http://localhost:3000
```

In the UI (or the raw API at `http://127.0.0.1:8000/docs`):

1. `POST /projects/{id}/specs` with a spec, then `POST /specs/{id}/plan`.
2. Review the plan in `GET /approvals` and approve it: tasks and GitHub issues are created.
3. The scheduler starts Builders for ready tasks. PRs flow through CI, review, fixes and the merge policy.
4. Anything risky or stuck lands in `GET /approvals` for a human.

GitHub API access uses the GitHub CLI login (`gh auth login`, or Settings → GitHub in the UI).
With no `gh` login the factory uses an in-memory fake GitHub (dry run). Git push/clone use your SSH key.
Stop everything with `uv run factory kill-switch true`.

## Development

```sh
cd factory
uv run ruff format src tests && uv run ruff check src tests
uv run pyright
uv run pytest -q
```

claude --resume ad86f42f-c6ba-489c-b6a3-f8fb8e8c6f06

