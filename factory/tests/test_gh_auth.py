"""GitHub auth through the gh CLI, using a fake `gh` script on PATH."""

from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path

import httpx
import pytest

from factory.api.app import create_app
from factory.engine.context import Factory
from factory.integrations import gh_cli
from factory.integrations.github import FakeGitHub, HttpGitHub

STATUS = {
    "hosts": {
        "github.com": [
            {
                "state": "success",
                "active": True,
                "host": "github.com",
                "login": "octo",
                "tokenSource": "keyring",
                "scopes": "gist, read:org, repo",
                "gitProtocol": "ssh",
            }
        ]
    }
}


@pytest.fixture
def fake_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `gh` stand-in. Logged in iff $STATE/logged_in exists. Records calls in $STATE/calls."""
    bindir = tmp_path / "bin"
    state = tmp_path / "ghstate"
    bindir.mkdir()
    state.mkdir()
    (state / "status.json").write_text(json.dumps(STATUS))
    script = bindir / "gh"
    script.write_text(
        f"""#!/bin/sh
S={state}
echo "$@" >> "$S/calls"
case "$1 $2" in
  "auth status") [ -f "$S/logged_in" ] && cat "$S/status.json" \\
                 || {{ echo '{{"hosts":{{}}}}'; exit 1; }} ;;
  "auth token") [ -f "$S/logged_in" ] && echo gho_test || {{ echo "no token" >&2; exit 1; }} ;;
  "auth login") read _; echo "! One-time code (ABCD-1234) copied to clipboard";
                echo "Open this URL to continue in your web browser: https://github.com/login/device";
                sleep 0.3; touch "$S/logged_in"; echo "Logged in" ;;
  "auth logout") rm -f "$S/logged_in" ;;
  "auth switch") exit 0 ;;
esac
"""
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    return state


async def test_status_and_token(fake_gh: Path) -> None:
    st = await gh_cli.status()
    assert st.installed and st.active is None and await gh_cli.token() is None
    (fake_gh / "logged_in").touch()
    st = await gh_cli.status()
    assert st.active is not None and st.active.login == "octo" and "repo" in st.active.scopes
    assert await gh_cli.token() == "gho_test"


async def test_refresh_switches_between_fake_and_real(factory: Factory, fake_gh: Path) -> None:
    await factory.refresh_github()
    assert isinstance(factory.github, FakeGitHub) and not factory.github_live
    (fake_gh / "logged_in").touch()
    await factory.refresh_github()
    assert isinstance(factory.github, HttpGitHub) and factory.github_login == "octo"
    (fake_gh / "logged_in").unlink()
    await factory.refresh_github()
    assert not factory.github_live and factory.github_token is None


async def test_dry_run_never_connects(factory: Factory, fake_gh: Path) -> None:
    (fake_gh / "logged_in").touch()
    factory.allow_real_github = False
    await factory.refresh_github()
    assert not factory.github_live


async def test_login_flow_via_api(factory: Factory, fake_gh: Path) -> None:
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(factory)), base_url="http://t"
    )
    r = (await client.get("/github/auth")).json()
    assert r["gh_installed"] and not r["connected"] and r["accounts"] == []

    r = (await client.post("/github/auth/login", json={"git_protocol": "ssh"})).json()
    assert r["login_flow"]["code"] == "ABCD-1234"
    assert r["login_flow"]["url"] == "https://github.com/login/device"
    assert r["login_flow"]["status"] == "waiting"

    for _ in range(40):  # the fake finishes after ~0.3s; on success the factory reconnects
        r = (await client.get("/github/auth")).json()
        if r["login_flow"]["status"] == "done":
            break
        await asyncio.sleep(0.05)
    assert r["login_flow"]["status"] == "done"
    assert r["connected"] and r["login"] == "octo" and r["missing_scopes"] == []
    calls = (fake_gh / "calls").read_text()
    assert "--web" in calls and "--git-protocol ssh" in calls

    r = (await client.post("/github/auth/logout", json={"login": "octo"})).json()
    assert not r["connected"]
    bad = await client.post("/github/auth/logout", json={"login": "x; rm -rf /"})
    assert bad.status_code == 422


async def test_cancel_login(factory: Factory, fake_gh: Path) -> None:
    flow = await factory.gh_login.start()
    assert flow.status == "waiting"
    await factory.gh_login.cancel()
    assert factory.gh_login.flow.status == "cancelled"
    assert not (fake_gh / "logged_in").exists()
