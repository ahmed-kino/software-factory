"""GitHub CLI (`gh`) account management, driven from the control-plane UI.

The factory never stores a GitHub credential: `gh` keeps it in the OS keyring. The factory
reads the active account's token with `gh auth token` when it needs one.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from typing import Any

HOST = "github.com"
_CODE = re.compile(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b")
_URL = re.compile(r"https://\S+/login/device\S*")


@dataclass
class GhAccount:
    login: str
    active: bool
    state: str  # "success" | "error" | ...
    scopes: list[str]
    git_protocol: str | None
    token_source: str | None


@dataclass
class GhStatus:
    installed: bool
    accounts: list[GhAccount] = field(default_factory=list)
    error: str | None = None

    @property
    def active(self) -> GhAccount | None:
        return next((a for a in self.accounts if a.active and a.state == "success"), None)


async def _run(*args: str, stdin: bytes | None = None, limit_s: float = 20) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "gh",
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=limit_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", f"gh {' '.join(args)} timed out"
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


def installed() -> bool:
    return shutil.which("gh") is not None


async def status() -> GhStatus:
    if not installed():
        return GhStatus(installed=False, error="gh is not installed on the factory machine")
    code, out, err = await _run("auth", "status", "--hostname", HOST, "--json", "hosts")
    try:
        data = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        data = {}
    hosts = (data.get("hosts") or {}).get(HOST) or []
    accounts = [
        GhAccount(
            login=str(h.get("login", "")),
            active=bool(h.get("active")),
            state=str(h.get("state", "")),
            scopes=[s.strip() for s in str(h.get("scopes") or "").split(",") if s.strip()],
            git_protocol=h.get("gitProtocol"),
            token_source=h.get("tokenSource"),
        )
        for h in hosts
    ]
    error = None if accounts or code == 0 else (err.strip() or "not logged in")
    return GhStatus(installed=True, accounts=accounts, error=error)


async def token() -> str | None:
    if not installed():
        return None
    code, out, _ = await _run("auth", "token", "--hostname", HOST)
    tok = out.strip()
    return tok if code == 0 and tok else None


async def switch(login: str) -> None:
    code, _, err = await _run("auth", "switch", "--hostname", HOST, "--user", login)
    if code != 0:
        raise GhError(err.strip() or f"could not switch to {login}")


async def logout(login: str) -> None:
    code, _, err = await _run("auth", "logout", "--hostname", HOST, "--user", login)
    if code != 0:
        raise GhError(err.strip() or f"could not log out {login}")


class GhError(Exception):
    pass


@dataclass
class LoginFlow:
    """One `gh auth login --web` device flow, run in the background."""

    status: str = "idle"  # idle | starting | waiting | done | failed | cancelled
    code: str | None = None
    url: str | None = None
    error: str | None = None
    _proc: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _task: asyncio.Task[None] | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        # Not asdict(): it would deep-copy the process and task handles.
        return {"status": self.status, "code": self.code, "url": self.url, "error": self.error}

    @property
    def running(self) -> bool:
        return self.status in ("starting", "waiting")


class LoginManager:
    """At most one device-flow login at a time."""

    def __init__(self) -> None:
        self.flow = LoginFlow()
        self.on_done: list[Any] = []  # async callbacks run after a successful login

    async def start(self, git_protocol: str = "ssh", scopes: list[str] | None = None) -> LoginFlow:
        if not installed():
            raise GhError("gh is not installed on the factory machine")
        if self.flow.running:
            return self.flow
        args = [
            "auth", "login", "--hostname", HOST, "--web", "--skip-ssh-key",
            "--git-protocol", git_protocol,
        ]  # fmt: skip
        if scopes:
            args += ["--scopes", ",".join(scopes)]
        proc = await asyncio.create_subprocess_exec(
            "gh",
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            # GH_BROWSER=true: never open a browser on the server; the UI shows the link.
            env={**os.environ, "GH_BROWSER": "true", "NO_COLOR": "1"},
        )
        self.flow = LoginFlow(status="starting", _proc=proc)
        self.flow._task = asyncio.create_task(self._drive(self.flow))
        # Wait briefly for the one-time code so the first response can show it.
        for _ in range(50):
            if self.flow.code or not self.flow.running:
                break
            await asyncio.sleep(0.1)
        return self.flow

    async def _drive(self, flow: LoginFlow) -> None:
        proc = flow._proc
        assert proc is not None and proc.stdout is not None and proc.stdin is not None
        output: list[str] = []
        try:
            # Older gh versions wait for Enter before continuing; harmless otherwise.
            proc.stdin.write(b"\n")
            await proc.stdin.drain()
            async with asyncio.timeout(900):  # device codes expire after 15 minutes
                while line_b := await proc.stdout.readline():
                    line = line_b.decode(errors="replace").strip()
                    output.append(line)
                    if not flow.code and (m := _CODE.search(line)):
                        flow.code = m.group(1)
                    if not flow.url and (m := _URL.search(line)):
                        flow.url = m.group(0)
                    if flow.code and flow.url and flow.status == "starting":
                        flow.status = "waiting"
                await proc.wait()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            flow.status, flow.error = "failed", "login timed out (device code expired)"
            return
        except asyncio.CancelledError:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            flow.status = "cancelled"
            raise
        if flow.status == "cancelled":
            return
        if proc.returncode == 0:
            flow.status = "done"
            for cb in self.on_done:
                await cb()
        else:
            flow.status = "failed"
            flow.error = "\n".join(output[-5:]) or f"gh exited with {proc.returncode}"

    async def cancel(self) -> None:
        if self.flow.running and self.flow._task:
            self.flow.status = "cancelled"
            self.flow._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.flow._task
