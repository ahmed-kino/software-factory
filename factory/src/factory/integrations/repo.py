"""Resolve a GitHub repo from whatever the user pasted, look it up, and clone it locally."""

from __future__ import annotations

import asyncio
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from factory.integrations.git import NO_PROMPT_ENV, credential_args

_NAME = r"[A-Za-z0-9_.-]+"
_PATTERNS = [
    # https://github.com/owner/name(.git)(/tree/branch/...)(?query)(#frag)
    re.compile(
        rf"^(?:https?://)?(?:www\.)?github\.com/(?P<owner>{_NAME})/(?P<name>{_NAME})(?:[/?#].*)?$"
    ),
    # git@github.com:owner/name.git  /  ssh://git@github.com/owner/name.git
    re.compile(rf"^(?:ssh://)?git@github\.com[:/](?P<owner>{_NAME})/(?P<name>{_NAME})/?$"),
    # owner/name
    re.compile(rf"^(?P<owner>{_NAME})/(?P<name>{_NAME})$"),
]


def parse_repo(text: str) -> str | None:
    """'owner/name' from a GitHub URL, SSH remote or 'owner/name'. None if not recognised."""
    s = text.strip()
    for pattern in _PATTERNS:
        m = pattern.match(s)
        if m:
            name = m.group("name").removesuffix(".git")
            if name in ("", ".", ".."):
                return None
            return f"{m.group('owner')}/{name}"
    return None


@dataclass
class RepoInfo:
    repo: str
    name: str
    default_branch: str
    private: bool | None
    description: str | None
    clone_url: str
    found: bool  # False when GitHub could not be reached or the repo is not visible


async def lookup(repo: str, token: str | None, api_url: str = "https://api.github.com") -> RepoInfo:
    """Fetch repo metadata. Falls back to sensible defaults if GitHub is unreachable."""
    owner, name = repo.split("/", 1)
    fallback = RepoInfo(
        repo=repo,
        name=name,
        default_branch="main",
        private=None,
        description=None,
        clone_url=f"https://github.com/{repo}.git",
        found=False,
    )
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(base_url=api_url, headers=headers, timeout=10) as client:
            r = await client.get(f"/repos/{owner}/{name}")
    except httpx.HTTPError:
        return fallback
    if r.status_code != 200:
        return fallback
    data: dict[str, Any] = r.json()
    return RepoInfo(
        repo=str(data.get("full_name") or repo),
        name=str(data.get("name") or name),
        default_branch=str(data.get("default_branch") or "main"),
        private=bool(data.get("private")),
        description=data.get("description"),
        clone_url=str(data.get("clone_url") or fallback.clone_url),
        found=True,
    )


def clone_url(repo: str, protocol: str | None) -> str:
    """SSH or HTTPS remote URL, following `gh`'s git protocol setting (default https)."""
    if protocol == "ssh":
        return f"git@github.com:{repo}.git"
    return f"https://github.com/{repo}.git"


def clone_path(repos_dir: Path, repo: str) -> Path:
    return (repos_dir / repo.replace("/", "__")).resolve()


class CloneError(Exception):
    pass


async def ensure_clone(url: str, dest: Path, timeout_s: int = 600) -> Path:
    """Clone ``url`` into ``dest`` unless a git checkout already exists there.

    Uses the machine's normal git credentials (credential helper / SSH agent / `gh auth`),
    so no token is written into the clone's config.
    """
    if _prepare_dest(dest):
        return dest
    proc = await asyncio.create_subprocess_exec(
        "git",
        *credential_args(),
        "clone",
        "--quiet",
        url,
        str(dest),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**_base_env(), **NO_PROMPT_ENV},
        start_new_session=True,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise CloneError(f"git clone timed out after {timeout_s}s") from None
    if proc.returncode != 0:
        raise CloneError(err.decode(errors="replace").strip() or "git clone failed")
    return dest


def _prepare_dest(dest: Path) -> bool:
    """True if ``dest`` is already a checkout. Raises if it is a non-empty non-checkout."""
    if (dest / ".git").exists():
        return True
    if dest.exists() and any(dest.iterdir()):
        raise CloneError(f"{dest} exists and is not a git checkout")
    dest.parent.mkdir(parents=True, exist_ok=True)
    return False


def _base_env() -> dict[str, str]:
    import os

    return dict(os.environ)


def read_factory_toml(clone: Path) -> dict[str, Any]:
    path = clone / "factory.toml"
    if not path.exists():
        return {}
    return tomllib.loads(path.read_text())
