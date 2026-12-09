"""Git worktrees: each agent run works in its own checkout of the project's local clone."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path


class GitError(Exception):
    pass


# Commands that talk to the remote and may need credentials.
_NETWORK = {"clone", "fetch", "push", "pull", "ls-remote"}

# Never prompt: a prompt from a background worker waits forever with nobody to answer it.
NO_PROMPT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",  # no username/password prompt for HTTPS
    "GCM_INTERACTIVE": "never",  # Git Credential Manager
    "SSH_ASKPASS_REQUIRE": "never",
    # ssh: fail instead of asking for a passphrase or to trust an unknown host key
    "GIT_SSH_COMMAND": os.environ.get("GIT_SSH_COMMAND", "ssh") + " -o BatchMode=yes",
}


def credential_args() -> list[str]:
    """Let HTTPS GitHub remotes authenticate with the `gh` login (nothing is written to disk)."""
    if shutil.which("gh") is None:
        return []
    return [
        "-c",
        "credential.https://github.com.helper=",
        "-c",
        "credential.https://github.com.helper=!gh auth git-credential",
    ]


async def git(cwd: Path, *args: str, timeout_s: float | None = None) -> str:
    network = bool(args) and args[0] in _NETWORK
    pre = credential_args() if network else []
    limit = timeout_s if timeout_s is not None else (600 if network else 120)
    proc = await asyncio.create_subprocess_exec(
        "git",
        *pre,
        *args,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, **NO_PROMPT_ENV},
        start_new_session=True,  # no controlling terminal, so nothing can prompt on it
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=limit)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise GitError(f"git {' '.join(args)}: timed out after {limit:.0f}s") from None
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {err.decode(errors='replace').strip()}")
    return out.decode(errors="replace").strip()


def branch_name(task_id: int, title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].rstrip("-")
    return f"factory/{task_id}-{slug or 'task'}"


class Workspaces:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def path_for(self, project_id: int, branch: str) -> Path:
        return self.root / str(project_id) / branch.replace("/", "__")

    async def checkout(
        self,
        clone: Path,
        project_id: int,
        branch: str,
        base: str,
        *,
        existing: bool,
        local: bool = False,
    ) -> Path:
        """Create (or refresh) a worktree for ``branch``.

        ``existing=False``: new branch from ``origin/<base>``.
        ``existing=True``: check out the already-pushed branch (for fix runs).
        ``local=True``: check out the local branch as is (resume a build whose push failed).
        """
        path = self.path_for(project_id, branch)
        await git(clone, "fetch", "origin", "--prune")
        if path.exists():
            await self.remove(clone, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if local:
            await git(clone, "worktree", "add", str(path), branch)
        elif existing:
            await git(clone, "worktree", "add", "-B", branch, str(path), f"origin/{branch}")
        else:
            await git(clone, "worktree", "add", "-B", branch, str(path), f"origin/{base}")
        return path

    async def remove(self, clone: Path, path: Path) -> None:
        try:
            await git(clone, "worktree", "remove", "--force", str(path))
        except GitError:
            shutil.rmtree(path, ignore_errors=True)
            await git(clone, "worktree", "prune")

    @staticmethod
    async def local_branch_ahead(clone: Path, branch: str, base: str) -> int:
        """Commits on local ``branch`` not on ``origin/<base>``; 0 if the branch does not exist."""
        try:
            await git(clone, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
        except GitError:
            return 0
        return int(await git(clone, "rev-list", "--count", f"origin/{base}..refs/heads/{branch}"))

    @staticmethod
    async def commits_ahead(path: Path, base: str) -> int:
        return int(await git(path, "rev-list", "--count", f"origin/{base}..HEAD"))

    @staticmethod
    async def head_sha(path: Path) -> str:
        return await git(path, "rev-parse", "HEAD")

    @staticmethod
    async def changed_files(path: Path, base: str) -> list[str]:
        out = await git(path, "diff", "--name-only", f"origin/{base}...HEAD")
        return [line for line in out.splitlines() if line]

    @staticmethod
    async def is_clean(path: Path) -> bool:
        return not await git(path, "status", "--porcelain")

    @staticmethod
    async def push(path: Path, branch: str) -> None:
        await git(path, "push", "--force-with-lease", "origin", f"HEAD:refs/heads/{branch}")
